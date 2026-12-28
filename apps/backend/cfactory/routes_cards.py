"""Planning-card CRUD — the read/write half of the control plane (RFC-0019 §3.1).

Reuses the cockpit's existing machinery rather than inventing a parallel one:
``require_scope("read"/"write")`` for authorization, ``cards_store_dep`` for the
tenant-scoped store, ``identity_dep`` for the actor, and ``audit_dep`` for the
tamper-evident HMAC chain — EVERY mutation here appends an audit entry, same as
``/api/actions/execute``.

There is no separate move/reprioritise endpoint: a move is
``PATCH {"status": ...}`` and a reprioritise is ``PATCH {"priority": ...}``.

The operations themselves live in :mod:`cfactory.card_ops`, shared with the MCP
board tools (RFC-0019 §3.3 — programmatic equivalence has to be a property of
one implementation, not a coincidence between two). That includes the §3.2
intake dispatch, so there is no separate hook to call here: a write that leaves
a card ``ready`` with a tier enters it into the factory whichever surface made
the write. What is left in this module is purely HTTP — dependency wiring and
mapping the domain errors onto status codes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr

from . import card_ops
from .access import CardAccess, authorized_cards_store, card_access_dep
from .api_deps import action_transport_dep, audit_dep
from .audit import AuditStore
from .auth import require_scope
from .card_intake import InvestigationCardError
from .card_ops import (
    AuditContext,
    CardNotFoundError,
    DescriptionNotSavedError,
    StageRefusedError,
    UnknownStageError,
)
from .cards import (
    Card,
    CardCreate,
    CardStatus as CardStatusT,
    CardStore,
    CardTier,
    CardUpdate,
    DuplicateCardKeyError,
    DuplicateIssueRefError,
    IssueState,
)
from .enterprise import identity_dep
from .routes_git_config import tenant_dep

router = APIRouter(tags=["cards"])


def _not_found(card_key: str) -> HTTPException:
    return HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=f"no card {card_key!r}")


def _run_identity_call(card_key: str, call: Callable[[], dict[str, object]]) -> dict[str, object]:
    """The error mapping of :func:`_stage_action`, for the run-identity routes."""
    try:
        return call()
    except CardNotFoundError:
        raise _not_found(card_key) from None
    except InvestigationCardError:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail={"reason": "investigation_card"}
        ) from None
    except StageRefusedError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail={"reason": exc.code, "message": exc.message},
        ) from None
    except UnknownStageError as exc:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY, detail=f"unknown stage {exc.args[0]!r}"
        ) from None


def _stage_action(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    transport: httpx.BaseTransport | None,
    stage: str | None,
    access: CardAccess,
    agent: object = None,
) -> dict[str, object]:
    """Run one stage action (or the whole sequence when ``stage`` is None).

    The four routes below differ only in which stage they name, so the error
    mapping lives here once: 404 for an unknown card, and 409 for a REFUSED
    transition carrying both a machine-readable ``reason`` and a human
    ``message`` — never a dispatch into nothing reported as success.
    """
    try:
        if stage is None:
            return card_ops.run_card_sequence(
                store, ctx, card_key, transport=transport, access=access, agent=agent
            )
        return card_ops.run_card_stage(
            store, ctx, card_key, stage, transport=transport, access=access, agent=agent
        )
    except CardNotFoundError:
        raise _not_found(card_key) from None
    except InvestigationCardError:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail={"reason": "investigation_card"}
        ) from None
    except card_ops.InvalidAgentError:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail={"reason": "invalid_agent", "message": card_ops.INVALID_AGENT_MESSAGE},
        ) from None
    except StageRefusedError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail={
                "reason": exc.code,
                "message": exc.message,
                **(
                    {"dispatch_receipt": exc.dispatch_receipt}
                    if exc.dispatch_receipt is not None
                    else {}
                ),
            },
        ) from None
    except UnknownStageError as exc:  # pragma: no cover — the paths are literals
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY, detail=f"unknown stage {exc.args[0]!r}"
        ) from None


@router.get("/api/cards")
def list_cards(  # noqa: PLR0913 — independent authorization and operation inputs
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    status: CardStatusT | None = None,
    milestone: str | None = None,
    assignee: str | None = None,
    tier: CardTier | None = None,
) -> dict[str, object]:
    """The backlog: this tenant's cards, highest priority first.

    Optional filters narrow to a board column (``status``), a release
    (``milestone``), an owner (``assignee``, human or factory runtime), or a
    difficulty tier.
    """
    return card_ops.list_cards(
        store, status=status, milestone=milestone, assignee=assignee, tier=tier, access=access
    )


@router.get("/api/tenants/{tenant}/cards/issue-state-pending")
def pending_issue_states(
    tenant: Annotated[str, Depends(tenant_dep)],
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> card_ops.PendingIssueStates:
    return card_ops.list_pending_issue_states(store.scoped(tenant), access)


@router.post("/api/cards", status_code=HTTPStatus.CREATED)
def create_card(  # noqa: PLR0913 — FastAPI dependencies
    req: CardCreate,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
) -> Card:
    """Create a card. Omit ``card_key`` to have the next ``FCT-<n>`` assigned.

    A card created straight into ``ready`` with a tier is dispatched into the
    factory exactly as a promotion would be (RFC-0019 §3.2) — the intake trigger
    is the card's state, not which verb produced it.

    409 if the tenant already holds that key."""
    try:
        return card_ops.create_card(
            store,
            AuditContext(audit, actor),
            req,
            project_id=store.project_id_for_card_create(req),
            access=access,
            transport=transport,
        )
    except CardNotFoundError as exc:
        raise _not_found(str(exc.args[0])) from None
    except DescriptionNotSavedError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail={"reason": exc.code, "message": exc.message}
        ) from None
    except DuplicateCardKeyError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail=f"card already exists: {exc.args[0]!r}"
        ) from None
    except DuplicateIssueRefError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail=f"another card already tracks issue {exc.args[0]!r}",
        ) from None


@router.post("/api/cards/import")
def import_cards(  # noqa: PLR0913 — a FastAPI signature IS the DI surface; see
    # update_card below. The injected seams are wiring, not a call-site argument
    # list, so splitting them would only hide it.
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    project: str | None = None,
    repository_id: int | None = None,
    full: bool = False,
) -> dict[str, object]:
    """Import ONE repository's EXISTING issues into the backlog (RFC-0020 §3.6).

    Connecting a repo should bring the work with it. This lists one project's
    issues through the provider protocol (so it works on GitLab and Azure DevOps
    too) and upserts each one as a card.

    Which repository: `repository_id`, else the repository whose project path
    matches `project`, else the tenant's default — and the host and credential come
    from THAT repository's connection, so a tenant with repos on two providers
    imports from each by naming it (RFC-0020 §3.3 phase 8).

    Imported cards land in `backlog` — a closed issue in `done` — and **never**
    in `ready`: `ready` + a tier is the dispatch trigger, and a repo full of
    `factory:low` issues would otherwise fire a build per issue.

    Idempotent: re-running updates the same cards rather than duplicating them.
    Incremental after the first run (`full=true` re-reads everything). Pull
    requests are never imported.

    **Not live.** There is no webhook receiver, so this is a poll: an issue filed
    since the last run appears on the next one. The result carries
    `last_synced_at`, and `truncated` when `CFACTORY_IMPORT_MAX` capped the run.

    A provider outage returns 200 with `ok == false` and the reason, rather than
    failing the board.
    """
    return card_ops.import_cards(
        store,
        AuditContext(audit, actor),
        project=project,
        repository_id=repository_id,
        full=full,
        access=access,
        transport=transport,
    )


@router.get("/api/cards/sync-state")
def card_sync_state(
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, object]:
    """How current this board is, per configured repository (#374).

    Declared BEFORE `/api/cards/{card_key}` so the literal path wins the match —
    FastAPI resolves in declaration order, and a card called `sync-state` is not a
    thing anybody has.

    One entry per repository: when its issues were last read successfully
    (`last_polled_at`), how far that read has got (`watermark_at` — the incremental
    cursor, which does NOT move on a repository nobody has touched), and whether the
    board is `stale`, meaning no successful read for more than two poll cadences.
    `poll.enabled` says whether anything is reconciling at all, and `poll.live` is
    always false: this is a poll, not a webhook.

    Reconciliation is automatic (`CFACTORY_IMPORT_POLL`, on by default) — this is
    what makes a stale board visible rather than silently wrong.
    """
    return card_ops.sync_state(store, access=access)


@router.get("/api/cards/{card_key}")
def get_card(
    card_key: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> Card:
    try:
        return card_ops.visible_card(store, card_key, access, "viewer")
    except CardNotFoundError:
        raise _not_found(card_key) from None


@router.get("/api/cards/{card_key}/comments")
def get_card_comments(
    card_key: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, object]:
    """This card's imported issue discussion, oldest first (Factory#375).

    The body is half an issue; for planning the decision usually lives in the
    thread. Comments are STORED, imported and refreshed on the same incremental
    pass as the issue itself, so this read never calls the git host.

    `synced_at` is when the thread was last read in full. **Null means unknown**
    — never imported, or the last read failed — which is a different answer from
    an empty `comments` list beside a timestamp, that being an issue with no
    discussion. The two must not be confused, so they are not.
    """
    try:
        return card_ops.card_comments(store, card_key, access=access)
    except CardNotFoundError:
        raise _not_found(card_key) from None


class CardPatch(CardUpdate):
    project_id: str | None = Field(default=None, min_length=1, max_length=128)


@router.patch("/api/cards/{card_key}", responses={409: {"description": "Card update conflict"}})
def update_card(  # noqa: PLR0913 — a FastAPI signature IS the DI surface; the
    # params are injected seams (store/audit/transport/scope/actor), not a
    # call-site argument list, so splitting them would only hide the wiring.
    card_key: str,
    req: CardPatch,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
) -> Card:
    """Update any mutable field. This is also how a card MOVES between board
    columns (``status``) and how it is REPRIORITISED (``priority``).

    Promoting a card to ``ready`` with a tier is the RFC-0019 §3.2 intake
    trigger: it dispatches into the factory and comes back joined to a work item
    (``correlation_key`` set, status ``in_progress``). Re-promoting an
    already-joined card does NOT dispatch again.

    Only fields present in the body are applied; an explicit ``null`` clears a
    nullable field."""
    try:
        return card_ops.update_card(
            store,
            AuditContext(audit, actor),
            card_key,
            req,
            transport=transport,
            access=access,
            allow_issue_adoption=True,
        )
    except CardNotFoundError:
        raise _not_found(card_key) from None
    except InvestigationCardError:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail={"reason": "investigation_card"}
        ) from None
    except card_ops.TargetLockedError:
        raise HTTPException(status_code=HTTPStatus.CONFLICT, detail="target_locked") from None
    except DescriptionNotSavedError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail={"reason": exc.code, "message": exc.message}
        ) from None
    except DuplicateIssueRefError as exc:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail=f"another card already tracks issue {exc.args[0]!r}",
        ) from None


class IssueStateConfirmation(BaseModel):
    wanted: IssueState


class IssueStateResult(BaseModel):
    ok: bool
    error: str | None


@router.post(
    "/api/cards/{card_key}/actions/issue-state",
    responses={409: {"description": "No pending intent or the requested state changed"}},
)
def confirm_issue_state(  # noqa: PLR0913 — FastAPI dependencies
    card_key: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    confirmation: IssueStateConfirmation,
) -> IssueStateResult:
    """Confirm the pending issue state change and record its delivery in the audit trail."""
    try:
        error = card_ops.confirm_issue_state(
            store,
            AuditContext(audit, actor),
            card_key,
            expected=confirmation.wanted,
            transport=transport,
            access=access,
        )
    except CardNotFoundError:
        raise _not_found(card_key) from None
    except card_ops.NoPendingIssueStateError:
        raise HTTPException(HTTPStatus.CONFLICT, "no_pending_issue_state") from None
    except card_ops.IssueStateChangedError:
        raise HTTPException(HTTPStatus.CONFLICT, "issue_state_changed") from None
    return IssueStateResult(ok=error is None, error=error)


class CardCommentRequest(BaseModel):
    repository_id: StrictInt
    issue_ref: StrictStr
    body: StrictStr


@router.post(
    "/api/cards/{card_key}/comments",
    responses={
        404: {"description": "No such card"},
        409: {"description": "Investigation card"},
        422: {"description": "Refused; nothing was posted"},
        502: {"description": "The comment may have been posted"},
    },
)
def add_card_comment(  # noqa: PLR0913 — FastAPI dependencies
    card_key: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    comment: CardCommentRequest,
) -> dict[str, object]:
    """Post one comment to the card's linked issue, at most once (#722)."""
    try:
        return card_ops.add_card_comment(
            store,
            AuditContext(audit, actor),
            card_key,
            repository_id=comment.repository_id,
            issue_ref=comment.issue_ref,
            body=comment.body,
            transport=transport,
            access=access,
        )
    except CardNotFoundError:
        raise _not_found(card_key) from None
    except InvestigationCardError:
        raise HTTPException(HTTPStatus.CONFLICT, detail={"reason": "investigation_card"}) from None
    except card_ops.CommentRefusedError as exc:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, exc.message) from None


@router.post("/api/cards/{card_key}/sync-github")
def sync_card_github(  # noqa: PLR0913 — FastAPI dependencies
    card_key: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
) -> dict[str, object]:
    """Sync this card with its GitHub issue (RFC-0019 §3.5).

    Opens an issue in `CFACTORY_GITHUB_REPO` if the card has none; otherwise
    adopts the issue named by `issue_ref` and mirrors it down. **GitHub is the
    record of truth: on conflict its title / labels / open-closed state
    overwrite the card's.** The card's planning fields (priority, tier,
    milestone, acceptance criteria) are never touched.

    Idempotent — syncing twice adopts, it does not open a second issue. A GitHub
    outage returns 200 with `sync.ok == false` and the reason recorded on the
    card, rather than failing the board.
    """
    try:
        return card_ops.sync_card_github(
            store, AuditContext(audit, actor), card_key, transport=transport, access=access
        )
    except CardNotFoundError:
        raise _not_found(card_key) from None
    except InvestigationCardError:
        raise HTTPException(
            status_code=HTTPStatus.CONFLICT, detail={"reason": "investigation_card"}
        ) from None


@dataclass
class StageActionDeps:
    """The injected seams every stage action needs, bundled as one dependency.

    The four routes below are identical apart from which stage they name, so the
    wiring is declared once here instead of as four copies of the same five-param
    FastAPI signature. Requires the WRITE scope, exactly as the other mutations do.
    """

    store: Annotated[CardStore, Depends(authorized_cards_store)]
    audit: Annotated[AuditStore, Depends(audit_dep)]
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)]
    _scope: Annotated[str | None, Depends(require_scope("write"))]
    actor: Annotated[str, Depends(identity_dep)]
    access: Annotated[CardAccess, Depends(card_access_dep)]

    def run(self, card_key: str, stage: str | None, agent: object = None) -> dict[str, object]:
        return _stage_action(
            self.store,
            AuditContext(self.audit, self.actor),
            card_key,
            self.transport,
            stage,
            self.access,
            agent,
        )


class StageAgentBody(BaseModel):
    """Which coding agent builds the code stage (#676). ``agent`` is checked in
    ``card_ops``, so REST and MCP refuse the same values the same way."""

    agent: object = None  # claude | codex | antigravity; omit for the tier's model


class StopStageBody(BaseModel):
    """The full identity of the attempt to stop (#584). Strict types on purpose:
    ``true`` and ``1.0`` must not pass for revision 1."""

    repository_id: StrictInt | None  # required; null for a tenant with no repositories
    stage: str
    run_id: StrictStr
    expected_revision: StrictInt
    mark_ended: StrictBool = False  # #696: a person says the run is over


class RevisePlanBody(BaseModel):
    """The attempt and the version that were read, and the whole new text (#723)."""

    repository_id: StrictInt | None  # required; null for a tenant with no repositories
    run_id: StrictStr
    expected_revision: StrictInt
    expected_version: StrictStr
    description: StrictStr


@router.post("/api/cards/{card_key}/actions/plan")
def plan_card(card_key: str, deps: Annotated[StageActionDeps, Depends()]) -> dict[str, object]:
    """Send this card to PFactory for planning (RFC-0020 §3.7).

    Explicit, so it OVERRIDES tier routing for the destination — a `low` card can
    be planned even though its tier would skip planning — while the tier still
    supplies the payload. 409 with a `reason` code when the transition is
    impossible; a stage already complete is skipped with a reason, not re-run.
    """
    return deps.run(card_key, "plan")


@router.post("/api/cards/{card_key}/actions/code")
def code_card(
    card_key: str,
    deps: Annotated[StageActionDeps, Depends()],
    body: StageAgentBody | None = None,
) -> dict[str, object]:
    """Send this card to AIFactory to be built (RFC-0020 §3.7).

    Allowed on a `hard` card that was never planned — the response warns that a
    stage was skipped rather than refusing, because building without a plan is a
    lossy choice a human is entitled to make. 409 when there is no tier to build
    from or no configured intake project.
    """
    return deps.run(card_key, "code", body.agent if body else None)


@router.post("/api/cards/{card_key}/actions/test")
def test_card(card_key: str, deps: Annotated[StageActionDeps, Depends()]) -> dict[str, object]:
    """Send this card to TFactory to be verified (RFC-0020 §3.7).

    Refuses with `no_build_to_verify` unless the card is joined to a work item AND
    its code stage completed: asking to verify something that was never built would
    generate verification lanes against nothing.
    """
    return deps.run(card_key, "test")


@router.post("/api/cards/{card_key}/actions/run")
def run_card(
    card_key: str,
    deps: Annotated[StageActionDeps, Depends()],
    body: StageAgentBody | None = None,
) -> dict[str, object]:
    """Run this card through plan -> code -> test (RFC-0020 §3.7).

    Only the first stage still owed is dispatched now; each later one goes out when
    the previous reaches terminal success on the work-item timeline. Stages already
    complete are skipped, so this RESUMES a part-finished or failed card rather than
    restarting it, and a failed stage stops the sequence with the card blocked.
    """
    return deps.run(card_key, None, body.agent if body else None)


@router.post("/api/cards/{card_key}/actions/stop")
def stop_card_stage(
    card_key: str, body: StopStageBody, deps: Annotated[StageActionDeps, Depends()]
) -> dict[str, object]:
    """Stop exactly one attempt of one stage, named by its full identity (#584).

    `repository_id`, `stage`, `run_id` and `expected_revision` must all match the
    attempt as stored, so a caller holding an old run stops nothing. A refusal is a
    200 with `outcome: "refused"` and a `reason` code (`run_not_found`,
    `revision_mismatch`, `already_terminal`, `stop_in_progress`, `not_stoppable`);
    it writes nothing and sends nothing. The one refusal that did send is
    `upstream_refused` (the factory answered 409, or PFactory is too old for #706):
    the stage is left as it was and `detail` says why. Otherwise `outcome` is `stopped`, or
    `stop_accepted` when the upstream has not confirmed the stop (see `reason`).

    `mark_ended: true` (#696) is a person saying the run is over. The stop is sent
    first; a test run is then marked `stopped` after a 404, or when it got no answer
    15 minutes after the first stop (also when there is no task id to send one for,
    #702). A stopped run whose end the factory reported
    takes that result (`outcome: "ended"`).
    """
    return _run_identity_call(
        card_key,
        lambda: card_ops.stop_card_stage(
            deps.store,
            AuditContext(deps.audit, deps.actor),
            card_key,
            repository_id=body.repository_id,
            stage=body.stage,
            run_id=body.run_id,
            expected_revision=body.expected_revision,
            mark_ended=body.mark_ended,
            transport=deps.transport,
            access=deps.access,
        ),
    )


@router.get("/api/cards/{card_key}/plan")
def get_card_plan(  # noqa: PLR0913 — FastAPI dependencies
    card_key: str,
    run_id: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    repository_id: int | None = None,
) -> dict[str, object]:
    """Read the plan PFactory made in one plan attempt, and the card text (#723).

    `version` names both texts as read here; `actions/revise-plan` takes it back.
    `revisable` is false with a `reason` when that call would be refused. 409
    `run_not_found` when no plan attempt has that identity."""
    return _run_identity_call(
        card_key,
        lambda: card_ops.get_card_plan(
            store,
            card_key,
            repository_id=repository_id,
            run_id=run_id,
            transport=transport,
            access=access,
        ),
    )


@router.post("/api/cards/{card_key}/actions/revise-plan")
def revise_card_plan(
    card_key: str, body: RevisePlanBody, deps: Annotated[StageActionDeps, Depends()]
) -> dict[str, object]:
    """Change a card's description and its plan that waits for approval (#723).

    `description` is the whole new text. It is saved on the card, and on the linked
    issue when there is one, and then planned again; the plan still needs an approval.
    `run_id`, `expected_revision` and `expected_version` are the ones read from
    `GET .../plan`. `outcome` is `revised`; `refused` with a `reason` (nothing was
    written); `card_only` when the plan was approved or changed during the call and was
    left as it is; or `unconfirmed`: read the plan again. `card_updated` is null when it
    is not known whether the text was saved.
    """
    return _run_identity_call(
        card_key,
        lambda: card_ops.revise_card_plan(
            deps.store,
            AuditContext(deps.audit, deps.actor),
            card_key,
            repository_id=body.repository_id,
            run_id=body.run_id,
            expected_revision=body.expected_revision,
            expected_version=body.expected_version,
            description=body.description,
            transport=deps.transport,
            access=deps.access,
        ),
    )


@router.get("/api/cards/{card_key}/stages/{stage}/runs/{run_id}")
def get_card_stage_run(  # noqa: PLR0913 — FastAPI dependencies
    card_key: str,
    stage: str,
    run_id: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    _scope: Annotated[str | None, Depends(require_scope("read"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    repository_id: int | None = None,
) -> dict[str, object]:
    """Read one attempt of one stage by its identity (#584): the current attempt
    or one kept in the stage's history (`current` says which). 409
    `run_not_found` when no attempt has that identity."""
    return _run_identity_call(
        card_key,
        lambda: card_ops.get_card_stage_run(
            store, card_key, repository_id=repository_id, stage=stage, run_id=run_id, access=access
        ),
    )


@router.delete("/api/cards/{card_key}")
def delete_card(
    card_key: str,
    store: Annotated[CardStore, Depends(authorized_cards_store)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    actor: Annotated[str, Depends(identity_dep)],
) -> dict[str, object]:
    try:
        return card_ops.delete_card(store, AuditContext(audit, actor), card_key, access=access)
    except CardNotFoundError:
        raise _not_found(card_key) from None
