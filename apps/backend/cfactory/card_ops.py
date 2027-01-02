"""Board operations — ONE implementation per card mutation (RFC-0019 §3.3).

REST and MCP share the core board operations. Confirming an issue state change
is a cockpit action. The shared operations are single-sourced: if the audit
stamp or the not-found rule lived in
``routes_cards`` and again in ``mcp``, parity would be a coincidence rather than
a property.

So both transports call these functions. Each takes the tenant-scoped
:class:`~cfactory.cards.CardStore`, an :class:`AuditContext` saying who is
calling and over which surface, and raises transport-neutral errors that the
caller renders: ``routes_cards`` turns them into 404/409, ``mcp`` into a JSON
``{"error": ...}`` payload (matching how its read tools already report a missing
key).

That single-sourcing covers the RFC-0019 §3.2 **intake hook** too, not just the
CRUD: a write that leaves a card ``ready`` with a tier dispatches it into the
factory. Leaving the dispatch in the REST route would mean an agent moving a
card to ``ready`` over MCP silently never entered it into the factory — the
board would agree between the two surfaces while the *pipeline* did not, which
is precisely the failure §3.3 exists to prevent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from http import HTTPStatus
from threading import Lock
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from . import card_intake
from .access import TENANT_ACCESS, CardAccess
from .adapters.base import AdapterItem
from .audit import AuditStore
from .card_intake import (
    AGENTS,
    STOPPED,
    InvestigationCardError,
    card_plan_version,
    dispatch_stage,
    find_run,
    holds_revise,
    maybe_dispatch,
    parse_stage,
    read_plan,
    release_revise,
    reserve_revise,
    revise_blocker,
    send_revision,
    start_sequence,
    stop_stage,
)
from .card_scope import effective_repository_id
from .cards import Card, CardCreate, CardList, CardStore, CardUpdate, IssueCreateTarget, IssueState
from .config import Settings, get_settings
from .error_ref import error_reference
from .git_config import GitTarget
from .git_connections import GitResourceNotFoundError
from .github_sync import (
    CommentRefusedError as CommentRefusedError,  # noqa: PLC0414 — explicit re-export
    CommentUncertainError,
    DescriptionNotSavedError as DescriptionNotSavedError,  # noqa: PLC0414 — explicit re-export
    IssueRef,
    apply_issue_state,
    issue_create_recoverable,
    issue_sync_on,
    maybe_push_description,
    maybe_sync,
    post_issue_comment,
    sync_card,
)
from .grants import Role
from .issue_import import import_issues
from .models import Service

logger = logging.getLogger(__name__)

# shortcut: the cockpit runs one process; use shared delivery locks before scaling it.
_ISSUE_DELIVERY_LOCKS = tuple(Lock() for _ in range(64))

# Audit rows carry a ``target_service``; a card mutation never leaves CFactory,
# so it is attributed to CFactory itself rather than to an upstream factory.
_SELF = "cfactory"

# Audit ``endpoint`` prefix for a mutation that arrived over REST. The MCP
# transport passes its own so the trail says which surface it came in through.
REST_ENDPOINT = "/api/cards"

# Audit actor for a dispatch nobody typed: a sequenced card advancing to its next
# stage on the completion event that finished the previous one (RFC-0020 §3.7).
SEQUENCE_ACTOR = "cfactory-sequence"

# How many poll cadences a repository may go without a successful read before the
# cockpit calls it stale (#374). One late cycle is jitter — a slow host, a replica
# restarting — and crying stale at every jitter trains people to ignore the signal.
STALE_CYCLES = 2


class CardNotFoundError(Exception):
    """No card with that key exists *in the caller's tenant scope*."""


class TargetLockedError(Exception):
    """A card with a tracked issue cannot be retargeted by an ordinary patch."""


class NoPendingIssueStateError(Exception):
    """The card has no issue state intent to deliver."""


class IssueStateChangedError(Exception):
    """The requested confirmation no longer matches the current intent."""


class StageRefusedError(Exception):
    """A stage action that must not be dispatched (RFC-0020 §3.7).

    Carries the machine-readable ``code`` and the human ``message``: the REST
    route renders it as a 409, MCP as an ``{"error": ..., "reason": ...}``
    payload. Transport-neutral like :class:`CardNotFoundError`, so the refusal
    rules live in one place and both surfaces are refused identically.
    """

    def __init__(
        self, code: str, message: str, dispatch_receipt: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.dispatch_receipt = dispatch_receipt


INVALID_AGENT_MESSAGE = f"agent must be one of {', '.join(AGENTS)}"


class InvalidAgentError(Exception):
    """``agent`` is not one of the coding agents a caller may name (#676)."""


def _checked_agent(agent: object) -> str | None:
    if agent is None or (isinstance(agent, str) and agent in AGENTS):
        return agent
    raise InvalidAgentError(INVALID_AGENT_MESSAGE)


class InvalidMarkEndedError(Exception):
    """``mark_ended`` was given and is not a boolean (#696)."""


class UnknownStageError(Exception):
    """The caller named something that is not a plan/code/test stage."""


@dataclass(frozen=True)
class AuditContext:
    """Provenance for a mutation: the chain to append to, who did it, from where.

    These three always travel together — an audit entry is meaningless without
    all of them — so they are passed as one value rather than threaded through
    every operation as three separate arguments.
    """

    audit: AuditStore
    actor: str
    endpoint: str = REST_ENDPOINT


def _record(ctx: AuditContext, *, kind: str, card_key: str, status_code: int) -> None:
    """Append a card mutation to the shared HITL audit chain.

    The chain's ``correlation_key`` column is the entity key of the thing that
    was mutated; for a card that is its ``card_key`` (which is *not* yet an
    RFC-0001 correlation key — a planned card has none until it enters the
    factory).
    """
    ctx.audit.record(
        actor=ctx.actor,
        kind=kind,
        correlation_key=card_key,
        target_service=_SELF,
        endpoint=f"{ctx.endpoint}/{card_key}",
        status_code=status_code,
        ok=True,
    )


def _intake(
    store: CardStore,
    ctx: AuditContext,
    card: Card,
    transport: httpx.BaseTransport | None,
) -> Card:
    """Run the RFC-0019 §3.2 intake hook and return the card as it now stands.

    A no-op unless this write left the card ``ready`` with a tier and not yet
    joined to a work item. The dispatch itself never raises (see
    ``card_intake.dispatch_card``), so a failing upstream turns into a blocked
    card plus an ``ok=False`` audit entry — surfaced, never swallowed, and never
    a 500 on the caller's PATCH (nor a JSON-RPC internal error on an MCP call).

    Writes the audit entry directly rather than through :func:`_record`: unlike
    a CRUD entry this one is attributed to the UPSTREAM factory and may carry
    ``ok=False``, which are the two things ``_record`` fixes.
    """
    result = maybe_dispatch(store, card, transport=transport)
    if result is None:
        return card
    record_dispatch(ctx, card.card_key, result)
    current = store.get(card.card_key)
    return current.with_dispatch_receipt(result.get("receipt")) if current else card


def record_dispatch(ctx: AuditContext, card_key: str, result: dict[str, Any]) -> None:
    """Audit one dispatch into the factory — implicit promotion, explicit stage
    action, or a sequence advancing itself on a completion event.

    Attributed to the UPSTREAM factory and may carry ``ok=False``, which are the
    two things :func:`_record` fixes, so it is a separate writer. One
    implementation for all three sources: an auto-advanced stage leaves exactly
    the entry a human's button press would.
    A nobody-typed dispatch names the card's tenant (#679): the unbound upstream
    socket and the progress poll have none of their own.
    """
    audit = ctx.audit.scoped(result["tenant_id"]) if "tenant_id" in result else ctx.audit
    # A send no card record points at is keyed by the upstream's own id (#669).
    orphan = str(result.get("orphaned_upstream_id") or "")
    audit.record(
        actor=ctx.actor,
        kind="orphaned_dispatch" if orphan else "dispatch_card",
        correlation_key=orphan[:128] or str(result.get("correlation_key") or card_key),
        target_service=str(result.get("target_service", _SELF)),
        # The audit row has no column of its own for the agent asked for (#676).
        endpoint=f"{ctx.endpoint}/{card_key}"
        + (f"?agent={result['agent']}" if result.get("agent") else ""),
        status_code=int(result.get("status_code", 0)),
        ok=bool(result.get("ok", False)),
    )


def dispatch_recorder(ctx: AuditContext) -> Callable[[str, dict[str, Any]], None]:
    """The audit sink for a dispatch nobody typed: the event ingress hands this to
    ``card_intake.apply_status`` so a sequence's own advance is audit-chained too."""

    def sink(card_key: str, result: dict[str, Any]) -> None:
        record_dispatch(ctx, card_key, result)

    return sink


def settle_polled(  # noqa: PLR0913 — the poll's collaborators
    cards: CardStore,
    audit: AuditStore,
    items: list[AdapterItem],
    *,
    endpoint: str,
    transport: httpx.BaseTransport | None = None,
    rejected: Callable[[Card, str, str], str | None] | None = None,
) -> None:
    """Finish card stages from an upstream listing, audit-chained like an event (#673)."""
    ctx = AuditContext(audit, SEQUENCE_ACTOR, endpoint=endpoint)
    try:
        card_intake.apply_polled(
            cards,
            items,
            transport=transport,
            on_dispatch=dispatch_recorder(ctx),
            rejected=rejected,
        )
    except Exception:  # noqa: BLE001 — settling must not stop the poll
        logger.warning("polled settle failed", exc_info=True)


def _github(
    store: CardStore,
    ctx: AuditContext,
    card: Card,
    transport: httpx.BaseTransport | None,
) -> Card:
    """Run the RFC-0019 §3.5 GitHub hook and return the card as it now stands.

    A no-op unless sync is configured AND this write left the card ``ready`` (or
    already carrying an issue). Like the intake hook it never raises: a GitHub
    outage marks the card and writes an ``ok=False`` audit entry rather than
    500ing the board.

    Runs BEFORE the intake dispatch, so a card that enters the factory does so
    with GitHub's title rather than a local one the sync is about to overwrite.
    """
    result = maybe_sync(store, card, transport=transport, actor=ctx.actor, audit=ctx.audit)
    if result is None:
        return card
    _record_sync(ctx, card.card_key, result)
    return store.get(card.card_key) or card


def _record_sync(ctx: AuditContext, card_key: str, result: dict[str, object]) -> None:
    """Audit one GitHub sync. Carries ``ok`` from the result — a failed sync is a
    visible ``ok=False`` entry on the chain, not a gap in it."""
    ctx.audit.record(
        actor=ctx.actor,
        kind="sync_card_github",
        correlation_key=card_key,
        target_service="github",
        endpoint=f"{ctx.endpoint}/{card_key}",
        status_code=int(HTTPStatus.OK) if result.get("ok") else 0,
        ok=bool(result.get("ok", False)),
    )


def _record_push(ctx: AuditContext, card_key: str, ok: bool) -> None:
    """Audit one issue-body write (CFactory#585): ``ok=True`` only when the body
    was written, ``ok=False`` when the push was refused or failed."""
    ctx.audit.record(
        actor=ctx.actor,
        kind="push_card_description",
        correlation_key=card_key,
        target_service="git_provider",
        endpoint=f"{ctx.endpoint}/{card_key}",
        status_code=int(HTTPStatus.OK) if ok else 0,
        ok=ok,
    )


def list_cards(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    *,
    status: str | None = None,
    milestone: str | None = None,
    assignee: str | None = None,
    tier: str | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """The backlog: this tenant's cards, highest priority first, optionally
    narrowed to a board column / release / owner / difficulty tier."""
    cards = [
        card
        for card in store.list(status=status, milestone=milestone, assignee=assignee, tier=tier)
        if access.can(card, "viewer")
    ]
    # Built through CardList rather than as a literal dict so the envelope has a
    # model the hub's conformance gate can compare `$defs.card_list` against
    # (Factory#554). `model_dump(mode="json")` renders byte-identically to the
    # per-card dump this replaced, so the wire format is unchanged.
    envelope: dict[str, object] = CardList(count=len(cards), cards=cards).model_dump(mode="json")
    return envelope


class PendingIssueState(BaseModel):
    card_key: str
    wanted: IssueState
    issue_ref: str


class PendingIssueStates(BaseModel):
    pending: list[PendingIssueState]


def list_pending_issue_states(store: CardStore, access: CardAccess) -> PendingIssueStates:
    return PendingIssueStates(
        pending=[
            PendingIssueState(card_key=card.card_key, wanted=wanted, issue_ref=card.issue_ref)
            for card in store.scoped(store.tenant).pending_issue_states()
            if (wanted := card.issue_intent[0]) is not None
            and card.issue_ref is not None
            and access.project_visible(card.project_id)
        ]
    )


def sync_state(
    store: CardStore, settings: Settings | None = None, *, access: CardAccess = TENANT_ACCESS
) -> dict[str, object]:
    """How current this board is, per repository (#374).

    The answer to "is what I am looking at up to date?", which before this existed
    only inside an import response nobody kept. One entry per configured repository
    — including the ones that have never been imported, which is the state most
    worth showing — plus whether the background poll is even switched on, because
    "never synced" means something different on a deployment that polls than on one
    where someone must click.

    ``stale`` is computed HERE rather than in the cockpit so both surfaces and every
    future client agree on the rule: no successful read at all, or the last one
    older than :data:`STALE_CYCLES` poll cadences. Two missed cycles is the
    threshold — one late cycle is normal jitter, two is a signal.

    A read, so it is not audited and needs no write scope: it exposes timestamps and
    project paths the board already shows, and no credential material.
    """
    settings = settings or get_settings()
    states = store.import_states()
    now = datetime.now(UTC)
    interval = max(1.0, settings.import_poll_seconds)
    stale_after = timedelta(seconds=interval * STALE_CYCLES)

    repositories = store.repositories()
    # A tenant with no stored repositories still has one poll target: the project
    # the deployment's environment names (RFC-0020 §3.3's one-release bridge).
    targets: list[tuple[int | None, str, bool]] = [
        (repo.id, (repo.intake_project or repo.project), repo.is_default)
        for repo in repositories
        if access.project_visible(repo.aifactory_project_id)
    ]
    if not repositories and access.project_visible(None):
        targets.append((None, (settings.github_repo or "").strip(), True))

    entries = []
    for repository_id, project, is_default in targets:
        state = states.get(project)
        last_polled_at = state.last_polled_at if state else None
        entries.append(
            {
                "repository_id": repository_id,
                "project": project,
                "is_default": is_default,
                "last_polled_at": last_polled_at.isoformat() if last_polled_at else None,
                "watermark_at": (
                    state.watermark_at.isoformat() if state and state.watermark_at else None
                ),
                "stale": last_polled_at is None or (now - last_polled_at) > stale_after,
            }
        )
    return {
        "now": now.isoformat(),
        "poll": {
            "enabled": settings.import_poll,
            "interval_seconds": interval,
            # Poll-based, never live — there is no webhook receiver. Stated in the
            # payload so a client renders "as of" rather than "live".
            "live": False,
        },
        "repositories": entries,
    }


def get_card(store: CardStore, card_key: str) -> Card:
    card = store.get(card_key)
    if card is None:
        raise CardNotFoundError(card_key)
    return card


def visible_card(store: CardStore, card_key: str, access: CardAccess, min_role: Role) -> Card:
    card = get_card(store, card_key)
    _require_card_role(card, access, min_role)
    return card


def _require_card_role(card: Card, access: CardAccess, min_role: Role) -> None:
    if not access.can(card, "viewer"):
        raise CardNotFoundError(card.card_key)
    access.require_project(card.project_id, min_role)


def _authorized_target(card: Card, target: GitTarget | None, access: CardAccess) -> None:
    if target is None:
        raise HTTPException(422, "Unknown repository")
    access.require_project(card.project_id, "member")
    if card.project_id != target.aifactory_project_id:
        raise HTTPException(403, "Repository project does not match the card")
    ref = IssueRef.parse(card.issue_ref)
    side = target.work_item_side
    if ref is not None and ref.project not in (side.project, side.import_project):
        raise HTTPException(422, "Issue project does not match the authorized repository")


def _checked_git(store: CardStore, access: CardAccess) -> CardStore:
    if access.mode == "tenant":
        return store
    return store.with_git_target_check(
        lambda card, target: _authorized_target(card, target, access),
        lambda card: _require_card_role(card, access, "member"),
    )


def card_comments(
    store: CardStore, card_key: str, *, access: CardAccess = TENANT_ACCESS
) -> dict[str, object]:
    """One card's imported issue discussion, oldest first (Factory#375).

    Separate from ``get_card`` on purpose: a backlog of 46 cards each carrying a
    full comment thread is a payload nobody asked for, and the cockpit renders
    the thread collapsed anyway — so the card itself carries only
    ``comment_count`` and ``comments_synced_at``, and the bodies come from here
    when somebody actually opens one.

    ``synced_at`` is the honesty field, and it is why an empty ``comments`` list
    is not the whole answer. NULL means this card's thread has never been read
    successfully — never imported, or the last attempt failed — which is a
    different statement from "this issue has no discussion", and a board that
    conflated them would silently present a download failure as a quiet issue.

    A read: not audited, no write scope. It exposes text the git host already
    shows anyone who can see the issue, and no credential material.
    """
    card = visible_card(store, card_key, access, "viewer")
    comments = store.comments(card_key)
    return {
        "card_key": card.card_key,
        "issue_ref": card.issue_ref,
        "count": len(comments),
        "synced_at": card.comments_synced_at.isoformat() if card.comments_synced_at else None,
        "comments": [c.model_dump(mode="json") for c in comments],
    }


COMMENT_BODY_MAX = 2000


def add_card_comment(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    *,
    repository_id: int,
    issue_ref: str,
    body: str,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """Post one comment to the card's own linked issue, at most once (#722).

    Raises :class:`CommentRefusedError` when nothing was posted, and a 502
    ``HTTPException`` when the comment may have been.
    """
    if not isinstance(body, str) or not body.strip() or len(body) > COMMENT_BODY_MAX:
        raise CommentRefusedError(f"body must be 1 to {COMMENT_BODY_MAX} characters, not blank")
    card = visible_card(store, card_key, access, "member")
    if card.is_investigation:
        raise InvestigationCardError(InvestigationCardError.reason)
    if not card.issue_ref or card.issue_ref != issue_ref:
        raise CommentRefusedError("issue_ref is not the card's linked issue")
    if effective_repository_id(store, card) != repository_id:
        raise CommentRefusedError("The card does not belong to this repository")
    ref = IssueRef.parse(card.issue_ref)
    try:
        scoped = store.scoped(card.tenant_id)  # the card's tenant, not the caller's
        target = _checked_git(scoped, access).git_target_for_card(
            card, actor=ctx.actor, audit=ctx.audit
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — nothing was sent; the text stays in the log.
        error_id = error_reference(logger, f"comment target failed for {card_key}", exc)
        raise CommentRefusedError(
            f"The repository could not be resolved (reference {error_id})"
        ) from None
    side = target.work_item_side
    if ref is None or ref.project not in (side.project, side.import_project):
        raise CommentRefusedError("The issue is outside the repository's projects")

    def audited(status_code: int) -> None:
        # After the POST: a failing write must not read as "not sent".
        try:
            ctx.audit.record(
                actor=ctx.actor,
                kind="add_card_comment",
                correlation_key=card_key,
                target_service=_SELF,
                endpoint=f"{ctx.endpoint}/{card_key}",
                status_code=status_code,
                ok=status_code == HTTPStatus.CREATED,
            )
        except Exception as exc:  # noqa: BLE001
            error_reference(logger, f"comment audit write failed for {card_key}", exc)

    try:
        comment_id = post_issue_comment(ref, body, target, transport)
    except CommentRefusedError as refused:
        if refused.status_code is not None:
            audited(refused.status_code)
        raise
    except CommentUncertainError as exc:
        audited(HTTPStatus.BAD_GATEWAY)
        error_id = error_reference(
            logger, f"comment outcome unclear for {card_key}", exc.__cause__ or exc
        )
        raise HTTPException(
            HTTPStatus.BAD_GATEWAY,
            "The comment may have been posted. Check the issue before trying again. "
            f"(reference {error_id})",
        ) from None
    audited(HTTPStatus.CREATED)
    return {
        "outcome": "posted",
        "card_key": card.card_key,
        "issue_ref": card.issue_ref,
        "comment_id": comment_id,
    }


def create_card(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    data: CardCreate,
    *,
    project_id: str | None = None,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> Card:
    """Create a card, audit it, and run the intake hook.

    A card created straight into ``ready`` with a tier is dispatched into the
    factory exactly as a promotion would be (RFC-0019 §3.2) — the intake trigger
    is the card's state, not which verb (or which transport) produced it.

    Propagates :class:`~cfactory.cards.DuplicateCardKeyError` when the key is
    taken.
    """
    access.require_project(project_id, "member")
    store = _checked_git(store, access)
    if data.issue_ref or data.status == "ready":
        # Only the fields used by target resolution are needed before insertion.
        target_fields: dict[str, Any] = {
            "repository_id": data.repository_id,
            "issue_ref": data.issue_ref,
            "project_id": project_id,
        }
        preview = Card.model_construct(**target_fields)
        if access.mode == "grants":
            store.git_target_for_card(preview)
        if data.description and issue_sync_on(store, preview, actor=ctx.actor, audit=ctx.audit):
            raise DescriptionNotSavedError(
                "description_conflict",
                "adopting an existing issue takes its body as the description; create the "
                "card without a description, then update it",
            )
    card = store.create(data, project_id=project_id)
    _record(ctx, kind="create_card", card_key=card.card_key, status_code=int(HTTPStatus.CREATED))
    if access.mode == "grants" and not (card.issue_ref or card.status == "ready"):
        return card
    result = _intake(store, ctx, _github(store, ctx, card, transport), transport)
    _require_card_role(result, access, "viewer")
    return result


def update_card(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    changes: CardUpdate,
    *,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
    allow_issue_adoption: bool = False,
) -> Card:
    """Apply a partial update, audit it, and run the intake hook.

    This is also how a card MOVES between board columns (``status``) and how it
    is REPRIORITISED (``priority``) — there is deliberately no separate store
    path for either. Only fields actually set on ``changes`` are applied.

    Promoting a card to ``ready`` with a tier is the RFC-0019 §3.2 intake
    trigger: it dispatches into the factory and comes back joined to a work item
    (``correlation_key`` set, status ``in_progress``). Re-promoting an
    already-joined card does NOT dispatch again.
    """
    fields = changes.model_dump(exclude_unset=True)
    store = _checked_git(store, access)
    current = store.get(card_key)
    if current is None:
        raise CardNotFoundError(card_key)
    # #627: target lookups open their own connections; run them before the card lock,
    # fall back to the locked path if the card moved.
    attempt = dict(fields)
    sync = _prepare_card_patch(store, ctx, current, attempt, access, allow_issue_adoption)
    push = None
    if "description" in attempt:
        push = _push_description(store, ctx, current, attempt, transport)
        if push is not None:
            attempt["description"] = push["description"]

    def accept(card: Card, patch: dict[str, Any]) -> None:
        # #779: the column and the accepted verdict change in the same write.
        done = patch.get("status") == "done"
        if done and (runs := card_intake.accepted_runs(current, card, ctx.actor)):
            patch["stage_runs"] = runs

    first = partial(accept, patch=attempt) if attempt.get("status") == "done" else None
    updated = store.update(card_key, attempt, expected=current, prepare=first)
    written = attempt
    if updated is None:

        def prepare(card: Card) -> None:
            nonlocal sync
            if push is not None:
                message = (
                    "the issue body was already written; reload the card and retry"
                    if push["written"]
                    else "the card changed; reload and retry"
                )
                raise DescriptionNotSavedError("description_conflict", message)
            sync = _prepare_card_patch(store, ctx, card, fields, access, allow_issue_adoption)
            if "description" in fields:
                _refuse_description_during_issue_create(store, ctx, card, fields)
                preview = card.model_copy(update=fields)
                if issue_sync_on(store, preview, actor=ctx.actor, audit=ctx.audit):
                    raise DescriptionNotSavedError(
                        "description_conflict",
                        "the card now tracks a synced issue; reload and retry",
                    )
            accept(card, fields)

        updated = store.update(card_key, fields, prepare=prepare)
        written = fields
    if updated is None:
        raise CardNotFoundError(card_key)
    _record(ctx, kind="update_card", card_key=card_key, status_code=int(HTTPStatus.OK))
    if (
        "issue_create_attempt" in written
        or "issue_state_wanted" in written
        or (access.mode == "grants" and not sync)
    ):
        return updated
    result = _intake(store, ctx, _github(store, ctx, updated, transport), transport)
    _require_card_role(result, access, "viewer")
    return result


def _prepare_card_patch(  # noqa: PLR0913 — patch authorization and audit context
    store: CardStore,
    ctx: AuditContext,
    card: Card,
    fields: dict[str, Any],
    access: CardAccess,
    allow_issue_adoption: bool,
) -> bool:
    _require_card_role(card, access, "member")
    if card.is_investigation:
        raise InvestigationCardError(InvestigationCardError.reason)
    retargeting = any(
        name in fields and fields[name] != getattr(card, name)
        for name in ("repository_id", "issue_ref")
    )
    if card.issue_ref and retargeting:
        if "description" in fields:
            _check_description_retarget(store, ctx, card, fields)
        raise TargetLockedError("target_locked")
    assigning = "project_id" in fields
    if assigning:
        access.require_org_admin()
    preview = card.model_copy(update=fields)
    # #646: over REST, a move to another repository frees a card whose pinned
    # target was deleted. `card` is the stored card, so it keeps showing the attempt.
    moved = bool(
        card.issue_create_attempt
        and allow_issue_adoption
        and fields.get("repository_id") not in (None, card.repository_id)
        and _pinned_target_gone(store, card)
    )
    pending = bool(card.issue_create_attempt) and not moved
    if pending and retargeting:
        if not allow_issue_adoption or preview.repository_id != card.repository_id:
            raise TargetLockedError("target_locked")
        _adopt_pending_issue(store, preview, fields)
        retargeting = False
    elif retargeting:
        destination = store.project_id_for_card_create(preview)
        access.require_project(destination, "member")
        fields.setdefault("project_id", destination)
        preview = preview.model_copy(update={"project_id": fields["project_id"]})
        if moved:
            _release_or_repin(store, card, preview, fields)
    if preview.issue_ref and (card.status == "done") != (preview.status == "done"):
        if access.mode == "grants" and retargeting:
            store.git_target_for_card(preview)
        fields["issue_state_wanted"] = "closed" if preview.status == "done" else "open"
        fields["issue_state_rev"] = card.issue_intent[1] + 1
        return False
    # An org-admin assignment changes access without retargeting the issue.
    assignment_only = assigning and not retargeting and not fields.keys() & {"status", "tier"}
    sync = not assignment_only and bool(preview.issue_ref or preview.status == "ready")
    if access.mode == "grants" and (retargeting or sync) and not pending:
        store.git_target_for_card(preview)
    return sync


class _UnreadablePinError(ValueError):
    """The card's stored issue-create target does not parse."""


def _pinned_issue_target(store: CardStore, card: Card) -> tuple[IssueCreateTarget, GitTarget]:
    """The card's pinned issue-create target and what it resolves to now.

    Raises ``_UnreadablePinError`` for a pin that does not parse; the lookup's
    own errors pass through (deleted row, changed target, a grants refusal).
    """
    try:
        pinned = IssueCreateTarget.model_validate_json(card.issue_create_target or "")
    except ValueError:
        raise _UnreadablePinError("unreadable issue create target") from None
    return pinned, store.scoped(card.tenant_id).git_target_for_issue_create(card, pinned)


def _pinned_target_gone(store: CardStore, card: Card) -> bool:
    """Whether the pinned repository or connection was deleted, so recovery can never run."""
    try:
        _pinned_issue_target(store, card)
    except (_UnreadablePinError, GitResourceNotFoundError):
        return True
    except ValueError:  # the target exists but changed: it can be changed back
        return False
    return False


def _same_tracker_pin(pinned: IssueCreateTarget, target: GitTarget) -> IssueCreateTarget | None:
    """The pin for ``target`` when it is the pinned work-item project on the same host."""
    project = target.work_item_side.project
    if project is None:
        return None
    new_pin = IssueCreateTarget.from_target(target, project)
    same = (new_pin.project.casefold(), new_pin.host_fingerprint) == (
        pinned.project.casefold(),
        pinned.host_fingerprint,
    )
    return new_pin if same else None


def _release_or_repin(store: CardStore, card: Card, preview: Card, fields: dict[str, Any]) -> None:
    """Free a card whose pinned target is gone, as part of its move to ``preview``.

    Same work-item project on the same host: keep the attempt and pin it to the
    new row, so the next recovery still finds the first issue instead of posting
    a second one. Anything else, or a write that names the issue: the attempt is
    cleared. A destination that cannot be resolved refuses the write: clearing
    the attempt then could let the next sync post a duplicate.
    """
    try:
        target = store.git_target_for_card(preview)
    except (ValueError, LookupError):
        raise TargetLockedError("target_locked") from None
    new_pin = None
    if preview.issue_ref is None:
        try:
            pinned = IssueCreateTarget.model_validate_json(card.issue_create_target or "")
        except ValueError:
            pinned = None
        new_pin = _same_tracker_pin(pinned, target) if pinned else None
    if new_pin is None:
        fields.update(
            issue_create_attempt=None,
            issue_create_target=None,
            issue_create_started_at=None,
            github_sync_error=None,
        )
        return
    if "description" in fields and fields["description"] != card.description:
        # The coming recovery mirrors the issue body over the card (#644).
        raise DescriptionNotSavedError(
            "description_conflict",
            "an issue is being created for this card; sync the card and retry",
        )
    fields["issue_create_target"] = new_pin.model_dump_json()


def _adopt_pending_issue(store: CardStore, card: Card, fields: dict[str, Any]) -> None:
    ref = IssueRef.parse(card.issue_ref)
    try:
        pinned, _target = _pinned_issue_target(store, card)
        if ref is None or ref.project != pinned.project:
            raise TargetLockedError("target_locked")
    except (ValueError, GitResourceNotFoundError):
        raise TargetLockedError("target_locked") from None
    if pinned.repository_id is not None:
        fields["repository_id"] = pinned.repository_id
    fields.update(
        issue_ref=str(ref),
        issue_create_attempt=None,
        issue_create_target=None,
        issue_create_started_at=None,
        github_sync_error=None,
    )


def confirm_issue_state(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    *,
    expected: IssueState | None = None,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> str | None:
    store = _checked_git(store, access)
    lock = _ISSUE_DELIVERY_LOCKS[hash((store.tenant, card_key)) % len(_ISSUE_DELIVERY_LOCKS)]
    with lock:
        card = store.issue_state_snapshot(card_key)
        if card is None:
            raise CardNotFoundError(card_key)
        wanted = card.issue_intent[0]
        if wanted is None:
            raise NoPendingIssueStateError
        if expected is not None and expected != wanted:
            raise IssueStateChangedError
        error, provider = _deliver_issue_state(store, ctx, card, wanted, transport)
        endpoint = f"{ctx.endpoint}/{card_key}/actions/issue-state"
        ctx.audit.record(
            actor=ctx.actor,
            kind="close_issue" if wanted == "closed" else "reopen_issue",
            correlation_key=card_key,
            target_service=provider,
            endpoint=f"{endpoint}?issue_ref={quote(card.issue_ref or '')}"[:512],
            status_code=int(HTTPStatus.OK if error is None else HTTPStatus.BAD_GATEWAY),
            ok=error is None,
        )
        store.finish_issue_state(card, error)
        return error


def _deliver_issue_state(
    store: CardStore,
    ctx: AuditContext,
    card: Card,
    wanted: IssueState,
    transport: httpx.BaseTransport | None,
) -> tuple[str | None, str]:
    provider = _SELF
    try:
        ref = IssueRef.parse(card.issue_ref)
        if ref is None:
            raise ValueError("Invalid issue reference")
        target = store.scoped(card.tenant_id).git_target_for_card(
            card, actor=ctx.actor, audit=ctx.audit
        )
        provider = target.work_item_side.provider
        apply_issue_state(ref, wanted, target, transport)
    except HTTPException:
        raise
    except NotImplementedError:
        return "Issue state write-back is unsupported for this provider", provider
    except Exception as exc:  # noqa: BLE001 — provider/configuration failures stay on the card
        reference = error_reference(
            logger, f"issue state write-back failed for {card.card_key}", exc
        )
        return f"the provider call failed (reference {reference})", provider
    return None, provider


def _check_description_retarget(
    store: CardStore, ctx: AuditContext, card: Card, fields: dict[str, Any]
) -> None:
    preview = card.model_copy(update=fields)
    if any(issue_sync_on(store, c, actor=ctx.actor, audit=ctx.audit) for c in (card, preview)):
        raise DescriptionNotSavedError(
            "description_conflict",
            "change the issue link and the description in separate calls",
        )


def _refuse_description_during_issue_create(
    store: CardStore, ctx: AuditContext, card: Card, fields: dict[str, Any]
) -> None:
    """A sync that recovers the pending issue mirrors its body over the card (CFactory#644)."""
    if fields["description"] != card.description and issue_create_recoverable(
        store, card, actor=ctx.actor, audit=ctx.audit
    ):
        raise DescriptionNotSavedError(
            "description_conflict",
            "an issue is being created for this card; sync the card and retry",
        )


def _push_description(
    store: CardStore,
    ctx: AuditContext,
    card: Card,
    fields: dict[str, Any],
    transport: httpx.BaseTransport | None,
) -> dict[str, Any] | None:
    """Return the provider result, or None for a local description (CFactory#585).

    On a card that tracks an issue the description IS the issue body, so it is
    written to the issue first and what the host saved is what gets stored.
    Raises :class:`DescriptionNotSavedError` before anything is stored when the
    write is refused or fails, or when the same call also changes the link.
    """
    _refuse_description_during_issue_create(store, ctx, card, fields)
    description: str | None = fields["description"]
    if any(
        name in fields and fields[name] != getattr(card, name)
        for name in ("issue_ref", "repository_id")
    ):
        _check_description_retarget(store, ctx, card, fields)
        return None
    try:
        result = maybe_push_description(
            store,
            card,
            description,
            transport=transport,
            actor=ctx.actor,
            audit=ctx.audit,
        )
    except DescriptionNotSavedError:
        _record_push(ctx, card.card_key, ok=False)
        raise
    if result is not None and result["written"]:
        _record_push(ctx, card.card_key, ok=True)
    return result


def sync_card_github(
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    *,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """Sync one card with its GitHub issue on demand (RFC-0019 §3.5).

    Opens the issue if the card has none, adopts and mirrors it if it has —
    which is also how a card picks up an issue that was closed, renamed or
    relabelled on github.com since the last sync. **GitHub wins** on every
    mirrored field; the card's planning fields are untouched. See
    :mod:`cfactory.github_sync` for the full rule.

    Returns the sync result AND the resulting card, because the two answer
    different questions: whether the call reached GitHub, and what the board now
    says. A failed sync is a 200 with ``ok=False`` and the reason on the card —
    an unreachable GitHub is not a board error.
    """
    card = visible_card(store, card_key, access, "member")
    if card.is_investigation:
        raise InvestigationCardError(InvestigationCardError.reason)
    result = sync_card(
        _checked_git(store, access), card, transport=transport, actor=ctx.actor, audit=ctx.audit
    )
    _record_sync(ctx, card_key, result)
    card = store.get(card_key) or card
    _require_card_role(card, access, "viewer")
    return {"sync": result, "card": card.model_dump(mode="json")}


def _finish_stage_action(
    store: CardStore, ctx: AuditContext, card_key: str, result: dict[str, Any], access: CardAccess
) -> dict[str, object]:
    """Turn a stage-action result into the response both surfaces return.

    A REFUSAL becomes :class:`StageRefusedError` (409 over REST, an error payload
    over MCP) and may carry a receipt for stages queued before the refusal.
    Anything that reached (or deliberately skipped) an upstream is audited and answered
    with both halves: what the dispatch did, and what the board now says.
    """
    receipt = result.pop("receipt", None)
    refused = result.get("refused")
    if refused and not receipt:
        # Nothing queued: the card was not touched, so refuse exactly as before.
        raise StageRefusedError(str(refused), str(result.get("reason", "")))
    if not refused:
        record_dispatch(ctx, card_key, result)
    card = store.get(card_key)
    if card is None:
        receipt = None
    else:
        _require_card_role(card, access, "viewer")
    if refused:
        raise StageRefusedError(str(refused), str(result.get("reason", "")), receipt)
    return {
        "stage": result,
        "card": card.model_dump(mode="json") if card else None,
        "dispatch_receipt": receipt,
    }


def run_card_stage(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    stage: str,
    *,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
    agent: object = None,
) -> dict[str, object]:
    """Push one card into ONE named stage — ``plan``, ``code`` or ``test``.

    Deliberately overrides tier routing for the DESTINATION (a ``low`` card can be
    planned, a ``hard`` one built straight away) while the tier still supplies the
    payload. Refuses rather than dispatching into nothing: no tier, a stage already
    in flight, ``test`` with no completed build, or no configured intake project.
    Idempotent — a stage already recorded complete is skipped with a reason.
    """
    parsed = parse_stage(stage)
    if parsed is None:
        raise UnknownStageError(stage)
    agent = _checked_agent(agent)
    card = visible_card(store, card_key, access, "member")
    result = dispatch_stage(
        _checked_git(store, access), card, parsed, transport=transport, agent=agent
    )
    return _finish_stage_action(store, ctx, card_key, result, access)


def run_card_sequence(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    *,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
    agent: object = None,
) -> dict[str, object]:
    """Push one card through plan -> code -> test.

    Only the FIRST stage still owed is dispatched now; each later one goes out when
    the previous reaches terminal success on the work-item timeline (see
    ``card_intake.apply_status``), so there is no second orchestrator to keep in
    step. Stages already complete are skipped, so this resumes a part-finished or
    failed card instead of restarting it.
    """
    agent = _checked_agent(agent)
    card = visible_card(store, card_key, access, "member")
    result = start_sequence(
        _checked_git(store, access),
        card,
        transport=transport,
        enforce_project=access.mode == "grants",
        agent=agent,
    )
    return _finish_stage_action(store, ctx, card_key, result, access)


def _stage_card(
    store: CardStore, card_key: str, stage: object, access: CardAccess, role: Role
) -> tuple[Card, Any]:
    """The card and parsed stage of a run-identity call, or the usual errors."""
    parsed = parse_stage(stage) if isinstance(stage, str) else None
    if parsed is None:
        raise UnknownStageError(stage)
    card = visible_card(store, card_key, access, role)
    if card.is_investigation:
        raise InvestigationCardError(InvestigationCardError.reason)
    return card, parsed


def stop_card_stage(  # noqa: PLR0913 — the run identity is four values by design (#584)
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    *,
    repository_id: object,
    stage: object,
    run_id: object,
    expected_revision: object,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
    mark_ended: object = False,
) -> dict[str, object]:
    """Stop exactly one attempt of one stage, named by its full identity (#584).

    A caller holding an old ``run_id`` or ``expected_revision`` stops nothing: the
    answer is ``outcome: "refused"`` with a ``reason`` code, nothing is written,
    nothing is sent upstream and nothing is audited. Otherwise the outcome is
    ``stopped`` (confirmed) or ``stop_accepted`` (reserved; the upstream has not
    confirmed, see ``reason``), and the call is audited. When the upstream itself
    refuses the answer is ``refused`` / ``upstream_refused`` with the reason
    in ``detail``: the stage is left as it was, and the call is audited.

    ``mark_ended`` must be a real boolean, checked before anything is read or sent.
    ``mark_ended`` (#696) marks a run a stop could not confirm as ended, audited as
    ``mark_card_stage_ended``; see :func:`card_intake.stop_stage`.
    """
    if type(mark_ended) is not bool:
        raise InvalidMarkEndedError("mark_ended must be true or false")
    card, parsed = _stage_card(store, card_key, stage, access, "member")
    pending_audit_id: int | None = None

    def audit_reservation(session: Session, reserved: Card) -> None:
        nonlocal pending_audit_id
        entry = reserved.stage_runs[parsed.value]
        # #696: called again for the write of a person's mark, its own entry.
        marked = bool(entry.get("marked_ended"))
        stopped = marked or entry["status"] == STOPPED
        recorded = ctx.audit.record(
            actor=ctx.actor,
            kind="mark_card_stage_ended" if marked else "stop_card_stage",
            correlation_key=reserved.correlation_key or card_key,
            target_service=str(entry.get("service") or _SELF),
            endpoint=f"{ctx.endpoint}/{card_key}",
            status_code=0,
            ok=stopped,
            session=session,
        )
        if not stopped:
            pending_audit_id = recorded.id

    result = stop_stage(
        _checked_git(store, access),
        card,
        parsed,
        run_id,
        expected_revision,
        repository_id=repository_id,
        transport=transport,
        on_reserve=audit_reservation,
        mark_ended=mark_ended,
    )
    relay = result["relay"]
    if pending_audit_id is not None:
        ctx.audit.finish_stop(
            pending_audit_id,
            status_code=int(relay.get("status_code", 0)) if relay else 0,
            # #643: ok follows the outcome; the status code stays the upstream's answer.
            # #696: a person's mark is not the stop succeeding.
            ok=bool(relay and relay.get("ok"))
            or (result["outcome"] == "stopped" and not result["marked"]),
        )
    return {
        "repository_id": repository_id,
        "card_key": card_key,
        "stage": parsed.value,
        "run_id": run_id,
        "revision": result["revision"],
        "outcome": result["outcome"],
        "reason": result["reason"],
        # #675: the factory's sentence on a refusal; #696: why there is no mark, or
        # that a ``stopped`` answer is a person's mark.
        **({"detail": result["detail"]} if result.get("detail") else {}),
    }


def get_card_stage_run(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    card_key: str,
    *,
    repository_id: object,
    stage: object,
    run_id: object,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """One attempt of one stage by its identity: the current one or one kept in
    the stage's history (``current`` says which). Unknown identity is refused
    with ``run_not_found``, the same code the stop answers."""
    card, parsed = _stage_card(store, card_key, stage, access, "viewer")
    found = find_run(card, parsed, run_id, repository_id=repository_id)
    if found is None:
        raise StageRefusedError(
            "run_not_found", f"{card_key} has no {parsed.value} run with that identity"
        )
    entry, current = found
    return {
        "repository_id": repository_id,
        "card_key": card_key,
        "stage": parsed.value,
        "run_id": run_id,
        **{k: entry.get(k) for k in ("revision", "status", "service", "dispatched_at", "detail")},
        "current": current,
    }


def _plan_blocker(session: dict[str, Any] | None) -> str | None:
    """Why this PFactory session cannot be revised, or None (#723)."""
    if session is None:
        return "plan_unreadable"
    if session.get("status") != "processed":
        return "not_waiting"
    return None if card_plan_version(session.get("plan_version"), None) else "pfactory_too_old"


def get_card_plan(  # noqa: PLR0913 — independent authorization and operation inputs
    store: CardStore,
    card_key: str,
    *,
    repository_id: object,
    run_id: object,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """The plan of one attempt, the card text it came from, and a ``version`` of both.

    ``revisable`` says whether :func:`revise_card_plan` would take it, else ``reason``.
    """
    card, stage = _stage_card(store, card_key, "plan", access, "viewer")
    found = find_run(card, stage, run_id, repository_id=repository_id)
    if found is None:
        raise StageRefusedError("run_not_found", f"{card_key} has no plan run with that identity")
    entry, _current = found
    session = read_plan(card, entry, settings=get_settings(), transport=transport)
    reason = revise_blocker(card, run_id, repository_id) or _plan_blocker(session)
    text = session.get("plan") if session else None
    text = text if isinstance(text, dict) else {}
    return {
        "repository_id": repository_id,
        "card_key": card_key,
        "run_id": run_id,
        "revision": entry.get("revision"),
        "stage_status": entry.get("status"),
        "plan": session
        and {
            "status": session.get("status"),
            **{k: text.get(k) for k in ("title", "description", "criteria")},
        },
        "card_description": card.description,
        "version": card_plan_version(
            session and session.get("plan_version"), card.description, card.issue_ref
        ),
        "revisable": reason is None,
        "reason": reason,
    }


class _ReviseEndedError(Exception):
    """A revise that ends before the plan is sent, with its answer (#723)."""

    def __init__(
        self, outcome: str, reason: str, detail: str | None = None, *, card_updated: bool | None
    ) -> None:
        super().__init__(reason)
        self.answer = {
            "outcome": outcome,
            "reason": reason,
            "detail": detail,
            "card_updated": card_updated,
        }


def _write_revised_text(  # noqa: PLR0913 — the card, its new text and who may write it
    store: CardStore,
    ctx: AuditContext,
    card: Card,
    description: str,
    revise_id: str,
    *,
    transport: httpx.BaseTransport | None,
    access: CardAccess,
) -> Card:
    """Save the text on the card and its linked issue, and nothing else (#723).

    Not :func:`update_card`: that also syncs the issue and can start a build.
    """
    fields: dict[str, Any] = {"description": description}
    _prepare_card_patch(store, ctx, card, fields, access, allow_issue_adoption=False)
    same = ("description", "issue_ref", "repository_id", "issue_create_attempt")
    written = False

    def check(now: Card | None) -> None:
        moved = now is None or any(getattr(now, name) != getattr(card, name) for name in same)
        if now is not None and not moved and holds_revise(now, revise_id):
            return
        if written:
            raise _ReviseEndedError(
                "unconfirmed",
                "description_conflict",
                "the issue body was written, but the card changed meanwhile and was not",
                card_updated=None,
            )
        raise _ReviseEndedError(
            "refused",
            "description_conflict",
            "the card changed meanwhile; read the plan again",
            card_updated=False,
        )

    if description == card.description:
        saved = store.get(card.card_key)
        check(saved)
        return saved or card
    try:
        push = _push_description(store, ctx, card, fields, transport)
    except DescriptionNotSavedError as exc:
        # A conflict is found before the write; any other failure may be a lost answer.
        if exc.code == "description_conflict":
            raise _ReviseEndedError("refused", exc.code, exc.message, card_updated=False) from exc
        raise _ReviseEndedError("unconfirmed", exc.code, exc.message, card_updated=None) from exc
    if push is not None:
        fields["description"], written = push["description"], push["written"]
    updated = store.update(card.card_key, fields, prepare=check)
    if updated is None:
        check(None)
    return updated or card


def _revise_held_plan(  # noqa: PLR0913 — the held attempt, the new text and the seams
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    held: dict[str, Any],
    description: str,
    expected_version: object,
    *,
    transport: httpx.BaseTransport | None,
    access: CardAccess,
) -> dict[str, Any]:
    card = store.get(card_key)
    if card is None:
        raise CardNotFoundError(card_key)
    settings, revise_id = get_settings(), held["revising"]["id"]
    session = read_plan(card, held, settings=settings, transport=transport)
    reason = _plan_blocker(session)
    read = session.get("plan_version") if session else None
    if (
        reason is None
        and card_plan_version(read, card.description, card.issue_ref) != expected_version
    ):
        reason = "version_mismatch"
    if reason is not None:
        raise _ReviseEndedError("refused", reason, card_updated=False)
    saved = _write_revised_text(
        store, ctx, card, description, revise_id, transport=transport, access=access
    )
    if not holds_revise(saved, revise_id):
        raise _ReviseEndedError(
            "unconfirmed", "revise_expired", "the plan was not sent", card_updated=True
        )
    sent = send_revision(saved, held, str(read), settings=settings, transport=transport)
    return {
        **sent,
        "card_updated": True,
        "version": card_plan_version(sent["plan_version"], saved.description, saved.issue_ref),
    }


def revise_card_plan(  # noqa: PLR0913 — the run identity, the version and the new text
    store: CardStore,
    ctx: AuditContext,
    card_key: str,
    *,
    repository_id: object,
    run_id: object,
    expected_revision: object,
    expected_version: object,
    description: object,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """Change the card's description, then its waiting plan, to one new text (#723).

    The card comes first, because the build and the test get the card's text.
    ``outcome`` is ``revised``, ``refused`` (nothing was written), ``card_only`` (the
    plan was approved or changed during the call and was left as it is) or
    ``unconfirmed`` (read the plan again). Nothing here approves or dispatches.
    """
    card, _stage = _stage_card(store, card_key, "plan", access, "member")
    store = _checked_git(store, access)
    result: dict[str, Any]
    revision = None
    reason: str | None
    if not isinstance(description, str) or not description.strip():
        reason, held = "blank_description", None
    else:
        reason, held = reserve_revise(
            store,
            card,
            run_id=run_id,
            expected_revision=expected_revision,
            repository_id=repository_id,
        )
    if held is None:
        result = {"outcome": "refused", "reason": reason, "card_updated": False}
    else:
        revision = held["revision"]
        try:
            result = _revise_held_plan(
                store,
                ctx,
                card_key,
                held,
                str(description),
                expected_version,
                transport=transport,
                access=access,
            )
        except _ReviseEndedError as exc:
            result = exc.answer
        finally:
            release_revise(store, card_key, held["revising"]["id"])
    if held is not None:  # the hold itself was a write: it raised the revision
        ctx.audit.record(
            actor=ctx.actor,
            kind="revise_card_plan",
            correlation_key=card.correlation_key or card_key,
            target_service=Service.PFACTORY.value,
            endpoint=f"{ctx.endpoint}/{card_key}",
            status_code=int(result.get("status_code") or 0),
            ok=result["outcome"] == "revised",
        )
    return {
        "repository_id": repository_id,
        "card_key": card_key,
        "stage": "plan",
        "run_id": run_id,
        "revision": revision,
        "outcome": result["outcome"],
        "reason": result.get("reason"),
        "card_updated": result["card_updated"],
        "version": result.get("version"),
        **({"detail": result["detail"]} if result.get("detail") else {}),
    }


def import_cards(  # noqa: PLR0913 — keyword-only, independent seams (which
    # repository, which project, which transport, full or incremental); an options
    # object would hide the call sites rather than simplify them.
    store: CardStore,
    ctx: AuditContext,
    *,
    project: str | None = None,
    repository_id: int | None = None,
    full: bool = False,
    transport: httpx.BaseTransport | None = None,
    access: CardAccess = TENANT_ACCESS,
) -> dict[str, object]:
    """Import ONE repository's EXISTING issues as cards (RFC-0020 §3.6).

    The other direction from :func:`sync_card_github`: that one takes a card and
    finds it an issue, this one takes a repository and fills the board. Which
    repository is ``repository_id``, else the one whose project path matches
    ``project``, else the tenant's default (RFC-0020 §3.3 phase 8) — and its
    connection supplies the host and the credential. Runs
    incrementally once a watermark exists (``full=True`` re-reads everything);
    both are safe to repeat, because the import is an upsert against the unique
    ``(tenant_id, issue_ref)`` index rather than an insert.

    Imported cards land in ``backlog`` (or ``done`` if the issue is closed) and
    **never** in ``ready`` — see :mod:`cfactory.issue_import`.

    Audited like every other card mutation, with ``ok`` carried from the result:
    an unreachable provider is a visible ``ok=False`` entry on the chain, not a
    gap in it and not a 500.
    """
    result = import_issues(
        store,
        project=project,
        repository_id=repository_id,
        full=full,
        transport=transport,
        actor=ctx.actor,
        audit=ctx.audit,
        access=access,
    )
    ctx.audit.record(
        actor=ctx.actor,
        kind="import_cards",
        correlation_key=str(result.get("project") or "-"),
        target_service="git_provider",
        endpoint=f"{ctx.endpoint}/import",
        status_code=int(HTTPStatus.OK) if result.get("ok") else 0,
        ok=bool(result.get("ok", False)),
    )
    return result


def delete_card(
    store: CardStore, ctx: AuditContext, card_key: str, *, access: CardAccess = TENANT_ACCESS
) -> dict[str, object]:
    card = visible_card(store, card_key, access, "admin")
    if not store.delete(card_key, expected=card if access.mode == "grants" else None):
        raise CardNotFoundError(card_key)
    _record(ctx, kind="delete_card", card_key=card_key, status_code=int(HTTPStatus.OK))
    return {"card_key": card_key, "deleted": True}
