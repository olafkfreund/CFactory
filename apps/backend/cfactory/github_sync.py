"""Card <-> git-provider issue sync (RFC-0019 §3.5 Phase 6; RFC-0020 phase 1).

**The governing law: the git provider is the record of truth (RFC-0003). The
board is a planning projection.** Everything in this module follows from that one
sentence, so it is worth stating the consequences explicitly rather than leaving
them to be inferred from the code:

*Mirrored fields* — ``title``, ``description`` (the issue body, RFC-0020 §3.6),
``issue_state`` (open/closed), ``labels``, and the ``done`` end of ``status``.
These are the provider's. On a conflict — both sides
changed since the last sync — **the provider wins** (on a GitHub deploy, that is
Phase 6's "GitHub wins" verbatim): the card is overwritten, the local edit is
lost, and that is the intended semantics, not a bug. A planner who renames a card
and then finds the issue's title back after a sync is seeing the rule work.

*Planning-only fields* — ``priority``, ``tier``, ``milestone``,
``acceptance_criteria``, ``assignee``, ``correlation_key``. The provider has no
opinion on these (they are the board's reason to exist), so a sync never touches
them. There is no field that both sides own, which is what keeps "the provider
wins" a one-line rule instead of a merge algorithm.

Direction of travel:

* **card -> issue**: a ready card can open an issue. An explicit description
  edit writes its body after checking the last synced description. A confirmed
  issue-state change can close or reopen it. Issue titles stay host-owned.
* **issue -> card**: ``fetch_issue`` and mirror it down. This is the half that
  keeps the board from lying about work that moved on the host.

**Which host (RFC-0020 phases 1 and 2).** Both verbs above are the fleet's
canonical ``GitProvider`` protocol, vendored at ``apps/backend/runners/github/``
and drift-gated — not GitHub URLs. Nothing below this line knows what a repo path
or an issue state looks like on any particular host: the TENANT's git
configuration (§3.3) selects github (default) / gitlab / azure_devops and names
the project, resolved once per sync from the tenant-scoped store this module is
handed, and the provider hands back
normalised ``IssueData`` where the number is the host's own identifier (a GitLab
IID, say) and the state is ``open``/``closed`` whatever the host calls it. The
card's columns keep their ``github_*`` names — renaming a column is a migration
with no behavioural payoff, and the RFC-0020 phases that own the settings UI can
carry that if it is ever wanted.

A card with an ``issue_ref`` mirrors that issue. The create path reserves an
attempt before posting and uses its marker to recover an issue after a lost
response.

Fail-safe, same contract as ``card_intake.dispatch_card``: nothing here raises.
A provider outage records the reason on the card (``github_sync_error``) and
returns ``ok=False`` for the caller to audit. The board keeps serving, the card
does not silently look synced, and no card field is half-written — the mirror is
computed in full and applied as one update, or not applied at all.

**Deferred (not half-built):** there is no webhook receiver and no poller, so
issue -> card mirroring happens when a sync is *asked for* (the explicit
endpoint/tool, or a card write that reaches ``ready``), not the instant someone
closes an issue on github.com. Live inbound sync needs a public webhook endpoint
with signature verification — infrastructure this deployment does not have.
Until then a card can be stale, which is why ``issue_state`` is stored and shown
rather than inferred.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from threading import Lock
from typing import Any

import httpx
from fastapi import HTTPException
from runners.github.providers.protocol import IssueData

from .audit import AuditStore
from .cards import (
    SYSTEM_ACTOR,
    Card,
    CardStore,
    DuplicateIssueRefError,
    IssueCreateTarget,
    IssueState,
)
from .config import Settings, get_settings
from .error_ref import error_reference
from .git_config import PROJECT_PATTERN, UNRESOLVED_PROVIDER, GitTarget
from .git_providers import (
    HttpGitHubProvider,
    IssueProvider,
    add_issue_comment,
    build_provider,
    run_sync,
    update_issue_body,
)

logger = logging.getLogger(__name__)
_POSSIBLE_DUPLICATE = "possible duplicate: check the issue tracker"
_SYNC_UNCONFIGURED = "github sync not configured"
_ISSUE_CREATION_IN_PROGRESS = "issue creation in progress"
# Leave another replica's create time to finish. The GitHub HTTP client timeout is 10 s.
_ISSUE_CREATE_RECOVERY_GRACE = timedelta(seconds=120)
# shortcut: the cockpit runs one process; use shared locks before scaling issue delivery.
_ISSUE_CREATE_LOCKS = tuple(Lock() for _ in range(64))
_UNCERTAIN_CREATE_STATUSES = {
    HTTPStatus.REQUEST_TIMEOUT,
    HTTPStatus.CONFLICT,
    HTTPStatus.TOO_MANY_REQUESTS,
}
_CREATE_MARKER_PREFIX = "<!-- cfactory-issue-create:"
_CREATE_MARKER_RE = re.compile(
    rf"^{re.escape(_CREATE_MARKER_PREFIX)}([0-9a-f-]{{36}}) -->\r?(?:\n|$)", re.MULTILINE
)

# A ref to an issue in a project ("owner/repo#123"). Anchored and
# character-restricted because these strings end up interpolated into a request
# PATH by the provider: an unvalidated ref carrying "../" or a host would let a
# card write choose which resource we call. The project half is the same pattern
# a stored git config is validated against — one definition, in
# :mod:`cfactory.git_config`, so a project path the config accepts is exactly a
# project path a ref may name.
_ISSUE_REF_RE = re.compile(rf"^({PROJECT_PATTERN})#([0-9]+)$")


@dataclass(frozen=True)
class IssueRef:
    """A parsed, validated ``<project path>#<number>``.

    Provider-neutral: ``project`` is whatever path the configured host addresses
    a repository by, and ``number`` is whatever integer that host names an issue
    by — a GitHub issue number, a GitLab IID, held as a decimal string
    (Factory#3774). A non-numeric key is rejected by ``_ISSUE_REF_RE`` until a
    column migration lands. The board stores and compares it;
    only the provider interprets it.
    """

    project: str
    number: str

    def __str__(self) -> str:
        return f"{self.project}#{self.number}"

    @classmethod
    def parse(cls, text: str | None) -> IssueRef | None:
        """The ref, or ``None`` if it is absent or malformed."""
        match = _ISSUE_REF_RE.match((text or "").strip())
        if match is None:
            return None
        return cls(match.group(1), str(int(match.group(2))))


def sync_enabled(target: GitTarget) -> bool:
    """True when issue sync is configured for THIS TENANT.

    Unconfigured is the default and means OFF: a card write makes no network
    call and opens no issue. This is what keeps the sync inert for every deploy
    that has not opted in — and note what "configured" means: a credential the
    tenant stored (RFC-0020 §3.4) or an explicitly set
    ``CFACTORY_GIT_PROVIDER_TOKEN``/``CFACTORY_GITHUB_TOKEN``, never the ambient
    ``GITHUB_TOKEN``/``GH_TOKEN`` a logged-in ``gh`` leaves lying around.

    Takes the resolved target rather than ``Settings`` since phase 3: the answer
    is now per tenant, and asking the environment would say "off" for a tenant
    that has a perfectly good credential of its own. Answered WITHOUT decrypting
    anything — ``configured`` is presence, not plaintext.

    **A DEGRADED INSTALL COUNTS AS ON (RFC-0020 §3.4 phase 4).** A connection
    somebody installed a GitHub App on, whose last token mint failed, would
    otherwise report "github sync not configured" and return ``ok=True`` — a card
    write that silently does nothing and blames the user for a setup they did
    perform. Letting it through means the mint raises where ``sync_card`` already
    catches, so the reason lands on the card, in the log and in the caller's
    ``ok=False``. Loud, which is the requirement.
    """
    side = target.work_item_side
    return (
        side.credential.configured
        or side.credential.installed
        or side.provider == UNRESOLVED_PROVIDER
    )


def issue_create_markers(body: str) -> set[str]:
    return set(_CREATE_MARKER_RE.findall(body))


def issue_description(body: str) -> str | None:
    return _CREATE_MARKER_RE.sub("", body) or None


def _issue_body(card: Card, attempt: str) -> str:
    """The issue body a card opens with: the plan, plus the card id to trace back."""
    lines = [
        f"{_CREATE_MARKER_PREFIX}{attempt} -->",
        f"_Planned on the CFactory board as `{card.card_key}`._",
    ]
    if card.description:
        lines += ["", card.description]
    if card.acceptance_criteria:
        lines += ["", "## Acceptance Criteria", ""]
        lines += [f"- [ ] {ac}" for ac in card.acceptance_criteria]
    return "\n".join(lines)


def _provider(
    project: str, target: GitTarget, transport: httpx.BaseTransport | None
) -> IssueProvider:
    """The tenant's configured provider, pointed at *project*."""
    return build_provider(target.work_item_side, project, transport=transport)


class _DefiniteIssueCreateError(Exception):
    """The create request was rejected before an issue could be created."""


def _open_issue(
    card: Card,
    attempt: str,
    project: str,
    *,
    target: GitTarget,
    transport: httpx.BaseTransport | None,
) -> IssueData:
    """Open a new issue for a card in the tenant's configured project.

    The only labels sent are the tenant's ``default_labels``, and an
    ``factory:<tier>`` label can never be among them: the fleet's issue-driven
    intake (RFC-0011) triggers on exactly that label, and the card has already
    been (or is about to be) dispatched by the §3.2 intake hook — labelling the
    issue with a tier would build the same card twice. The configuration refuses
    such a label on the way in (``git_config.validate_labels``), so it cannot
    reach here whatever the tenant typed. That rule is provider-independent.
    """
    labels = list(target.work_item_side.default_labels) or None
    provider = _provider(project, target, transport)
    try:
        issue = run_sync(provider.create_issue(card.title, _issue_body(card, attempt), labels))
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if (
            exc.request.method == "POST"
            and HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR
            and status not in _UNCERTAIN_CREATE_STATUSES
        ):
            raise _DefiniteIssueCreateError("The provider rejected issue creation") from exc
        raise
    if not issue.number:
        raise ValueError(f"provider returned no issue number for {card.card_key!r}")
    return issue


async def _recover_issue(provider: HttpGitHubProvider, attempt: str) -> IssueData | None:
    match = None
    async for issue in provider.iter_issues_for_recovery():
        if attempt in issue_create_markers(issue.body):
            if match is not None:
                raise ValueError("Multiple issues carry the create attempt marker")
            match = issue
    return match


def _fetch_issue(
    ref: IssueRef, *, target: GitTarget, transport: httpx.BaseTransport | None
) -> IssueData:
    return run_sync(_provider(ref.project, target, transport).fetch_issue(ref.number))


class DescriptionNotSavedError(Exception):
    """A card description that was not written to its issue (CFactory#585).

    Carries the machine-readable ``code`` (``description_conflict`` or
    ``description_not_saved``) and the human ``message``; the whole card write is
    refused, so the card never holds a body its issue does not.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def issue_sync_on(
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    actor: str = SYSTEM_ACTOR,
    audit: AuditStore | None = None,
) -> bool:
    """Whether the card links to an issue on its authorized, sync-enabled target."""
    if IssueRef.parse(card.issue_ref) is None:
        return False
    return sync_enabled(
        store.git_target_for_card(
            card,
            settings or get_settings(),
            actor=actor,
            audit=audit,
        )
    )


def _recoverable(target: GitTarget) -> bool:
    """Whether an unsettled issue create on *target* can be found again by a sync."""
    return target.work_item_side.provider == "github" and sync_enabled(target)


def issue_create_recoverable(
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    actor: str = SYSTEM_ACTOR,
    audit: AuditStore | None = None,
) -> bool:
    """Whether a sync can still find the issue an unsettled create may have opened.

    Shares ``_recoverable`` with ``_recover_pinned_issue`` (CFactory#644).
    """
    if not card.issue_create_attempt or card.issue_ref:
        return False
    try:
        pinned = IssueCreateTarget.model_validate_json(card.issue_create_target or "")
        target = store.git_target_for_issue_create(
            card, pinned, settings or get_settings(), actor=actor, audit=audit
        )
    except (ValueError, LookupError):  # unreadable pin, changed or deleted target
        return False
    return _recoverable(target)


def maybe_push_description(  # noqa: PLR0913 — the same keyword-only seams as ``sync_card``.
    store: CardStore,
    card: Card,
    description: str | None,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    actor: str = SYSTEM_ACTOR,
    audit: AuditStore | None = None,
) -> dict[str, Any] | None:
    """Write *description* to the card's issue as its body, if nobody changed it.

    ``None`` means "not a push event": the card tracks no issue, or the tenant
    does not sync. Otherwise ``{"written": bool, "description": saved body}``.
    Target authorization failures propagate. Conflicts and provider errors raise
    :class:`DescriptionNotSavedError`. The caller stores the saved body.
    """
    ref = IssueRef.parse(card.issue_ref)
    if card.is_investigation or ref is None:
        return None
    target = store.git_target_for_card(card, settings or get_settings(), actor=actor, audit=audit)
    if not sync_enabled(target):
        return None
    want = description or ""
    try:
        # Built once: each build fetches the credential and writes an audit entry.
        provider = _provider(ref.project, target, transport)
        issue = run_sync(provider.fetch_issue(ref.number))
        host = issue_description(issue.body or "") or ""
        if host == want:
            return {"written": False, "description": host or None}
        if host != (card.description or ""):
            raise DescriptionNotSavedError(
                "description_conflict",
                "the issue body changed since this card last synced; sync the card and retry",
            )
        # shortcut: no conditional update on GitHub/GitLab issues, an edit between the
        # fetch and the write is overwritten; upgrade when a host offers If-Match.
        # Recovery markers are host metadata excluded from the mirrored description.
        markers = "".join(
            match[0].rstrip("\r\n") + "\n" for match in _CREATE_MARKER_RE.finditer(issue.body or "")
        )
        saved = run_sync(update_issue_body(provider, ref.number, markers + want, snapshot=issue))
    except DescriptionNotSavedError:
        raise
    except Exception as exc:  # noqa: BLE001 — third-party provider code sits behind
        # the protocol, as in ``sync_card``; its text never reaches a caller (CWE-209).
        error_id = error_reference(logger, f"issue body update failed for {card.card_key}", exc)
        raise DescriptionNotSavedError(
            "description_not_saved", f"the issue body could not be saved (reference {error_id})"
        ) from None
    return {"written": True, "description": issue_description(saved.body or "")}


class CommentRefusedError(Exception):
    """A comment that was certainly not posted (#722).

    ``message`` is our own text and safe to show; it never quotes the host.
    ``status_code`` is set only when the host answered the POST with a rejection.
    """

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class CommentUncertainError(Exception):
    """The POST started and its outcome is unknown: the comment may exist."""


def post_issue_comment(
    ref: IssueRef, body: str, target: GitTarget, transport: httpx.BaseTransport | None
) -> int:
    """Post *body* to the issue, at most once, and return the comment id."""
    kind = target.work_item_side.provider
    if kind not in ("github", "gitlab"):
        raise CommentRefusedError(f"Issue comments are not supported for {kind}")
    if not sync_enabled(target):
        raise CommentRefusedError("Issue sync is not configured; nothing was posted")
    if kind == "gitlab" and any(line.lstrip().startswith("/") for line in body.splitlines()):
        raise CommentRefusedError(
            "GitLab would run a line starting with / as a quick action; nothing was posted"
        )
    try:
        provider = _provider(ref.project, target, transport)
        if kind == "github":  # the issues endpoint would comment on a pull request
            issue = run_sync(provider.fetch_issue(ref.number))
            if "pull_request" in issue.raw_data:
                raise CommentRefusedError("The ref is a pull request; nothing was posted")
    except CommentRefusedError:
        raise
    except Exception as exc:  # noqa: BLE001 — host error text never reaches a caller (CWE-209).
        error_id = error_reference(logger, f"comment check failed for {ref}", exc)
        raise CommentRefusedError(
            f"The issue could not be checked; nothing was posted (reference {error_id})"
        ) from None
    try:
        return run_sync(add_issue_comment(provider, ref.number, body))
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if (
            HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR
            and status not in _UNCERTAIN_CREATE_STATUSES
        ):
            error_id = error_reference(logger, f"comment rejected for {ref}", exc)
            raise CommentRefusedError(
                f"The host rejected the comment; nothing was posted (reference {error_id})", status
            ) from None
        raise CommentUncertainError from exc
    except Exception as exc:  # anything after the send started is unclear
        raise CommentUncertainError from exc


def apply_issue_state(
    ref: IssueRef, wanted: IssueState, target: GitTarget, transport: httpx.BaseTransport | None
) -> None:
    if target.work_item_side.provider not in ("github", "gitlab"):
        raise NotImplementedError("Issue state write-back is unsupported for this provider")
    if not sync_enabled(target):
        raise ValueError("Issue sync is not configured")
    provider = _provider(ref.project, target, transport)
    issue = run_sync(provider.fetch_issue(ref.number))
    if "pull_request" in issue.raw_data or issue.state not in ("open", "closed"):
        raise ValueError("The provider did not return an open or closed issue")
    if issue.state != wanted:
        change_state = provider.close_issue if wanted == "closed" else provider.reopen_issue
        if not run_sync(change_state(ref.number)):
            raise httpx.HTTPError("The provider rejected the issue state change")


def _is_missing(exc: Exception) -> bool:
    """True when the host said the issue is not there (RFC-0020 §3.6).

    Only a 404 counts. A 403, a timeout or a malformed payload mean "we could not
    read it", which is a stale card, not a gone issue — recording ``missing`` for
    those would turn a rate limit into a board full of phantom deletions.
    """
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404  # noqa: PLR2004


def _status_for(issue_state: str, card_status: str) -> str | None:
    """The card status the issue's state implies, or ``None`` to leave it be.

    Only the two states a provider actually asserts are mapped — and they are the
    same two everywhere, because the protocol normalises them (GitLab's "opened"
    arrives here as ``open``):

    * **closed** -> ``done``. The work is finished wherever it was finished.
    * **open** while the card says ``done`` -> ``in_progress``. This is the
      conflict case, and the provider wins: a reopened issue means the work is
      NOT done, so the board must stop claiming it is.

    Every other open-issue status (backlog / ready / in_progress / blocked) is
    the board's own planning column, about which the provider has no opinion, so
    it is left exactly as the planner set it.
    """
    if issue_state == "closed":
        return "done"
    if card_status == "done":
        return "in_progress"
    return None


def _mirror(card: Card, ref: IssueRef, issue: IssueData) -> dict[str, Any]:
    """The card fields the issue overwrites — the provider-wins rule, in code.

    A pending state confirmation keeps the board status and last sync error
    while the issue's other fields continue to mirror.

    Reads only normalised ``IssueData``, so nothing host-shaped reaches a card:
    GitHub's ``[{"name": "bug"}]`` and GitLab's ``["bug"]`` have both already
    become ``["bug"]``, and GitLab's ``opened`` has already become ``open``.

    Note what is NOT here: priority, tier, milestone, acceptance_criteria,
    assignee, correlation_key. Those are planning-only and survive a sync
    untouched no matter what the issue says.
    """
    changes: dict[str, Any] = {"issue_ref": str(ref)}
    if card.issue_intent[0] is None:
        changes["github_sync_error"] = None

    # A GitLab issue that is now confidential: its text stays off the board (#724).
    if not issue.raw_data.get("confidential"):
        if issue.title:
            changes["title"] = issue.title  # Provider wins: the issue's title is the title.

        # Provider wins: the issue's body is the card's description (RFC-0020 §3.6
        # classifies it mirrored, exactly like the title, so no field has two owners).
        changes["description"] = issue_description(issue.body)

        # Provider wins: labels are the issue's.
        changes["labels"] = [name for name in issue.labels if isinstance(name, str)]

    if issue.state:
        changes["issue_state"] = issue.state
        status = _status_for(issue.state, card.status)
        if status is not None and card.issue_intent[0] is None:
            changes["status"] = status  # Provider wins on open/closed.

    return {field: v for field, v in changes.items() if getattr(card, field) != v}


def _sync_failure(card: Card, exc: Exception, *, recovering: bool = False) -> str:
    reference = error_reference(logger, f"issue sync failed for {card.card_key}", exc)
    return (
        _POSSIBLE_DUPLICATE if recovering else f"the provider call failed (reference {reference})"
    )


def _sync_success(ref: IssueRef, changes: dict[str, Any], *, created: bool) -> dict[str, Any]:
    return {
        "synced": True,
        "ok": True,
        "created": created,
        "issue_ref": str(ref),
        "mirrored": sorted(k for k in changes if k != "github_sync_error"),
    }


def _sync_existing_issue(
    store: CardStore, card: Card, target: GitTarget, transport: httpx.BaseTransport | None
) -> dict[str, Any]:
    if not sync_enabled(target):
        return {"synced": False, "ok": True, "reason": _SYNC_UNCONFIGURED}
    try:
        ref = IssueRef.parse(card.issue_ref)
        if ref is None:
            raise ValueError("invalid issue reference")
        issue = _fetch_issue(ref, target=target, transport=transport)
    except Exception as exc:  # noqa: BLE001 — provider failures belong on the card
        reason = _sync_failure(card, exc)
        changes: dict[str, Any] = {"github_sync_error": reason}
        if _is_missing(exc):
            changes["issue_state"] = "missing"
        store.update_issue_mirror(card, changes)
        return {"synced": False, "ok": False, "created": False, "error": reason}

    changes = _mirror(card, ref, issue)
    try:
        if changes:
            store.update_issue_mirror(card, changes)
    except DuplicateIssueRefError:
        reason = f"another card already tracks {ref}"
        store.update_issue_mirror(card, {"github_sync_error": reason})
        return {"synced": False, "ok": False, "created": False, "error": reason}
    return _sync_success(ref, changes, created=False)


def _recover_pinned_issue(
    target: GitTarget, project: str, attempt: str, transport: httpx.BaseTransport | None
) -> IssueData | None:
    if not _recoverable(target):
        raise ValueError("The provider cannot list all issues for recovery")
    provider = _provider(project, target, transport)
    if not isinstance(provider, HttpGitHubProvider):
        raise ValueError("The provider cannot list all issues for recovery")
    return run_sync(_recover_issue(provider, attempt))


def _complete_issue_create(
    store: CardStore,
    card: Card,
    pinned: IssueCreateTarget,
    issue: IssueData,
    *,
    created: bool,
) -> dict[str, Any]:
    ref = IssueRef(pinned.project, issue.number)
    changes = _mirror(card, ref, issue)
    changes["github_sync_error"] = None
    if pinned.repository_id is not None and pinned.repository_id != card.repository_id:
        changes["repository_id"] = pinned.repository_id
    try:
        settled = store.finish_issue_create(card, changes)
    except DuplicateIssueRefError:
        reason = f"another card already tracks {ref}"
        store.finish_issue_create(card, {"github_sync_error": reason})
        return {"synced": False, "ok": False, "created": created, "error": reason}
    if settled is None or settled.issue_ref != str(ref):
        return {
            "synced": False,
            "ok": False,
            "created": created,
            "error": "issue create attempt changed",
        }
    return _sync_success(ref, changes, created=created)


def _post_reserved_issue(
    store: CardStore,
    card: Card,
    pinned: IssueCreateTarget,
    target: GitTarget,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    attempt = card.issue_create_attempt
    if attempt is None:
        return {"synced": False, "ok": False, "reason": "issue create attempt changed"}
    try:
        issue = _open_issue(card, attempt, pinned.project, target=target, transport=transport)
    except Exception as exc:  # noqa: BLE001 — unknown POST outcomes must remain recoverable
        reason = _sync_failure(card, exc)
        store.finish_issue_create(
            card, {"github_sync_error": reason}, clear=isinstance(exc, _DefiniteIssueCreateError)
        )
        return {"synced": False, "ok": False, "created": False, "error": reason}
    return _complete_issue_create(store, card, pinned, issue, created=True)


def _resume_issue_create(
    store: CardStore,
    card: Card,
    pinned: IssueCreateTarget,
    target: GitTarget,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    attempt = card.issue_create_attempt
    if attempt is None:
        return {"synced": False, "ok": False, "reason": "issue create attempt changed"}
    try:
        issue = _recover_pinned_issue(target, pinned.project, attempt, transport)
    except Exception as exc:  # noqa: BLE001 — an incomplete search cannot justify a new POST
        reason = _sync_failure(card, exc, recovering=True)
        store.finish_issue_create(card, {"github_sync_error": reason})
        return {"synced": False, "ok": False, "created": False, "error": reason}
    if issue is not None:
        return _complete_issue_create(store, card, pinned, issue, created=False)

    reserved = store.retry_issue_create(card)
    if reserved is None:
        return {"synced": False, "ok": False, "reason": "issue create attempt changed"}
    return _post_reserved_issue(store, reserved, pinned, target, transport)


def _sync_issue_create(  # noqa: PLR0911, PLR0913 — early exits for distinct sync outcomes
    store: CardStore,
    card: Card,
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None,
    actor: str,
    audit: AuditStore | None,
    automatic: bool,
) -> dict[str, Any]:
    target: GitTarget | None = None

    def pin(current: Card) -> IssueCreateTarget | None:
        nonlocal target
        target = store.git_target_for_card(current, settings, actor=actor, audit=audit)
        project = target.work_item_side.project
        if not sync_enabled(target) or (
            automatic and (project is None or current.status != "ready")
        ):
            return None
        if project is None:
            raise ValueError("cannot open an issue: no work-item project is configured")
        return IssueCreateTarget.from_target(target, project)

    try:
        reservation = store.reserve_issue_create(card.card_key, pin)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — configuration failures belong on the card
        reason = _sync_failure(card, exc)
        store.update_issue_mirror(card, {"github_sync_error": reason}, expected=card)
        return {"synced": False, "ok": False, "created": False, "error": reason}
    if reservation is None:
        return {"synced": False, "ok": False, "reason": "card no longer exists"}

    card, encoded, created = reservation
    if card.issue_ref is not None:
        target = store.git_target_for_card(card, settings, actor=actor, audit=audit)
        return _sync_existing_issue(store, card, target, transport)
    if card.issue_create_attempt is None:
        return {"synced": False, "ok": True, "reason": _SYNC_UNCONFIGURED}
    started_at = card.issue_create_started_at
    if not created and (
        started_at is None or started_at >= datetime.now(UTC) - _ISSUE_CREATE_RECOVERY_GRACE
    ):
        store.finish_issue_create(card, {"github_sync_error": _ISSUE_CREATION_IN_PROGRESS})
        return {
            "synced": False,
            "ok": False,
            "created": False,
            "error": _ISSUE_CREATION_IN_PROGRESS,
        }

    try:
        pinned = IssueCreateTarget.model_validate_json(encoded or "")
        if target is None:
            target = store.git_target_for_issue_create(
                card, pinned, settings, actor=actor, audit=audit
            )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — configuration failures belong on the card
        reason = _sync_failure(card, exc)
        store.finish_issue_create(card, {"github_sync_error": reason})
        return {"synced": False, "ok": False, "created": False, "error": reason}

    sync = _post_reserved_issue if created else _resume_issue_create
    return sync(store, card, pinned, target, transport)


def sync_card(  # noqa: PLR0913 — independent settings, audit and transport seams
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    actor: str = SYSTEM_ACTOR,
    audit: AuditStore | None = None,
    automatic: bool = False,
) -> dict[str, Any]:
    """Mirror an existing issue, or reserve and settle an issue-create attempt."""
    if card.is_investigation:
        return {"ok": False, "skipped": "investigation_card"}
    settings = settings or get_settings()
    store = store.scoped(card.tenant_id)
    if card.issue_ref is None:
        lock = _ISSUE_CREATE_LOCKS[hash((card.tenant_id, card.card_key)) % len(_ISSUE_CREATE_LOCKS)]
        with lock:
            return _sync_issue_create(
                store,
                card,
                settings,
                transport=transport,
                actor=actor,
                audit=audit,
                automatic=automatic,
            )
    target = store.git_target_for_card(card, settings, actor=actor, audit=audit)
    return _sync_existing_issue(store, card, target, transport)


def maybe_sync(  # noqa: PLR0913 — keyword-only seams: which settings, which transport, and
    # WHO the call is for (#334). An options object would hide the actor at the call
    # sites, which is the one thing this signature exists to make visible.
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    actor: str = SYSTEM_ACTOR,
    audit: AuditStore | None = None,
) -> dict[str, Any] | None:
    """Sync hook for the card write path (RFC-0019 §3.5).

    ``None`` means "not a sync event". The trigger is the RFC's own wording —
    "creating a ``ready`` card can open/adopt a GitHub issue" — so a card is
    synced once it reaches ``ready``: that is the point at which it stops being
    a private thought and becomes work, which is what belongs in GitHub. A card
    that already carries an ``issue_ref`` syncs on any write, since it has an
    issue to stay honest about.

    A card with no issue is only synced when the TENANT has a project to open one
    in (RFC-0020 §3.3). A deploy that sets a token but names no project has opted
    into mirroring adopted issues, not into filing new ones, so the hook stays
    quiet instead of failing every ready card. Asking explicitly (the endpoint /
    MCP tool) still says plainly that no project is configured.
    """
    if card.is_investigation:
        return None
    if not (card.issue_ref or card.issue_create_attempt or card.status == "ready"):
        return None
    result = sync_card(
        store,
        card,
        settings=settings,
        transport=transport,
        actor=actor,
        audit=audit,
        automatic=True,
    )
    return None if result.get("reason") == _SYNC_UNCONFIGURED else result
