"""Which part of a shared work item belongs to one card (#583).

A tenant holds one work item per ``correlation_key``, so its cards in different
repositories that carry the same key share that ONE work item whose slices and
timeline merge every run. A repository check on the card is therefore not
enough: the item itself has to be filtered down to the events the card's own
dispatches produced. Reads and the completion write-back both decide ownership
here, with one rule, so they cannot disagree.

Must not import ``card_intake`` or ``mcp``: both import this module.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from .cards import Card, CardStore, _issue_project
from .config import DEFAULT_TENANT
from .git_connections import GitResourceNotFoundError
from .models import CompletionEvent, Service, ServiceState, WorkItem
from .status_taxonomy import is_review
from .store import (
    _ANNOTATION_FIELDS,
    WorkItemStore,
    _is_worker_event,
    _is_worker_progress_event,
)


def effective_repository_id(cards: CardStore, card: Card) -> int | None:
    """The repository a card's dispatches go to, or None when that is not verifiable.

    Follows dispatch's own resolution (``CardStore.resolve_repository``), but that
    falls through to the tenant default by design. The default is only trusted
    while it is the tenant's single repository: otherwise changing the default
    would re-attribute every unpinned card's past runs.
    """
    cards = cards.scoped(card.tenant_id)  # #684: never another tenant's repository
    project = _issue_project(card.issue_ref)
    try:
        resolved = cards.resolve_repository(repository_id=card.repository_id, project=project)
    except GitResourceNotFoundError:
        return None
    if resolved is None:
        return None
    repo = resolved.repository
    pinned = card.repository_id is not None or (
        (project or "").casefold()
        in {p.casefold() for p in (repo.project, repo.work_item_project, repo.intake_project) if p}
    )
    return repo.id if pinned or len(cards.repositories()) == 1 else None


def card_id(card: Card) -> tuple[str, str]:
    """What names one card: card keys repeat across tenants (#684)."""
    return card.tenant_id, card.card_key


def matches_event(card: Card, event: CompletionEvent, *, include_history: bool = False) -> bool:
    """Match a current dispatch, or also check retained attempts for conflicts."""
    if not event.task_id:
        return False
    refs = (event.task_id, f"af-{event.task_id}")

    def matches(attempt: object) -> bool:
        return (
            isinstance(attempt, dict)
            and attempt.get("service") == event.service.value
            # ``ref`` may be the shared correlation key; the run's own ids tell cards apart.
            and any(attempt.get(k) in refs for k in ("ref", "upstream_id", "listed_id"))
        )

    for entry in (card.stage_runs or {}).values():
        if not isinstance(entry, dict):
            continue
        if matches(entry):
            return True
        history = entry.get("history")
        if include_history and isinstance(history, list) and any(matches(run) for run in history):
            return True
    return False


def foreign_to_default(items: WorkItemStore, cards: CardStore, event: CompletionEvent) -> bool:
    """An event that names no tenant, for a key another tenant had first and that
    nothing ties to ``default``'s own run (#710): it must not move ``default``'s card."""
    key = event.correlation_key
    if items.default_takes(key, event.service, event.task_id):
        return False
    mine = cards.scoped(DEFAULT_TENANT).list_by_correlation_key(key)
    return not any(matches_event(card, event) for card in mine)


def claimants(cards: CardStore, key: str) -> list[Card]:
    """Every card that carries ``key``, soft-deleted included, oldest first."""
    return cards.list_by_correlation_key(key, include_deleted=True)


def owns_event(
    card: Card,
    event: CompletionEvent,
    others: list[tuple[Card, int | None]],
    repo_id: int | None,
) -> bool:
    """The card matches the event and no claimant elsewhere matches it too.

    ``others`` is every other claimant with its effective repository. A match by
    a claimant in a different or unverifiable repository makes the event nobody's.
    """
    if not matches_event(card, event):
        return False
    return not any(
        (other_repo is None or other_repo != repo_id)
        and matches_event(other, event, include_history=True)
        for other, other_repo in others
    )


def other_claimants(cards: CardStore, card: Card, key: str) -> list[tuple[Card, int | None]]:
    """The other claimants of ``key``, each with its effective repository."""
    return [
        (other, effective_repository_id(cards, other))
        for other in claimants(cards, key)
        if card_id(other) != card_id(card)
    ]


def _is_scalar(event: CompletionEvent) -> bool:
    return not _is_worker_event(event) and not _is_worker_progress_event(event)


def _event_time(event: CompletionEvent) -> datetime:
    # The model's validator always fills ``time``; the fallback is for the type.
    return event.time or datetime.min.replace(tzinfo=UTC)


def _rebuilt_slice(owned: list[CompletionEvent], service: Service) -> ServiceState:
    """A stage slice from the newest owned scalar event alone.

    The stored slice merges workers, cost and annotations across every run on the
    key, so nothing of it can be shown to one of several claimants.
    """
    scalar = [e for e in owned if e.service == service and _is_scalar(e)]
    if not scalar:
        return ServiceState()
    # max() keeps the first of equals, so reverse to prefer the later append.
    event = max(reversed(scalar), key=_event_time)
    extra = {}
    for field in _ANNOTATION_FIELDS:
        value = getattr(event, field, None)
        if value:
            extra[field] = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    if service is Service.TFACTORY and event.project_id:
        extra["project_id"] = event.project_id  # #737: it tells two projects' tasks apart
    return ServiceState(
        task_id=event.task_id,
        status=event.status,
        phase=event.phase,
        usage=event.usage,
        extra=extra,
    )


def scoped_item(
    cards: CardStore,
    card: Card,
    item: WorkItem,
    *,
    repository_peers: Sequence[Card] = (),
) -> tuple[WorkItem, bool]:
    """The card's view of ``item`` and whether it had to be filtered.

    The item is returned unchanged only when the key is exclusive to the card:
    every other claimant is in the card's verifiable repository AND the card has
    dispatch evidence for the key (a ref equal to it, or a match on one of its
    events). Otherwise the view holds only the events the card owns. Repository
    aggregates may also supply other live cards already verified in the same
    repository, so each event those cards own contributes once.
    """
    repo_id = effective_repository_id(cards, card)
    others = other_claimants(cards, card, item.correlation_key)
    same_repository = all(repo_id is not None and other_repo == repo_id for _, other_repo in others)
    candidates = (card, *repository_peers)
    if same_repository and any(
        any(
            isinstance(entry, dict) and entry.get("ref") == item.correlation_key
            for entry in (candidate.stage_runs or {}).values()
        )
        or any(matches_event(candidate, event) for event in item.timeline)
        for candidate in candidates
    ):
        return item, False

    owned = [
        event
        for event in item.timeline
        if any(owns_event(candidate, event, others, repo_id) for candidate in candidates)
    ]
    times = [e.time for e in owned if e.time is not None]
    view = item.model_copy(
        update={
            "title": card.title,
            "timeline": owned,
            "created_at": min(times, default=None),
            "updated_at": max(times, default=None),
            **{service.value: _rebuilt_slice(owned, service) for service in Service},
        }
    )
    return view, True


class AttemptDetail(BaseModel):
    """One run of a stage, read from stored data only (#583 D3). No source is null."""

    task_id: str
    status: str | None = None
    observed_at: datetime | None = None
    branch: str | None = None
    pr_ref: str | None = None
    tests_passed: int | None = None
    tests_failed: int | None = None
    failing_tests: list[str] = []
    plan_findings: list[dict[str, Any]] = []
    approval_pending: bool = False


_STAGE_SERVICE = {
    "plan": Service.PFACTORY,
    "code": Service.AIFACTORY,
    "test": Service.TFACTORY,
}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _test_counts(verification: dict[str, Any] | None) -> tuple[int | None, int | None, list[str]]:
    rows = (verification or {}).get("traceability")
    if not isinstance(rows, list):
        return None, None, []

    def names(status: str) -> set[str]:
        found: set[str] = set()
        for row in _dicts(rows):
            if row.get("status") == status and isinstance(row.get("tests"), list):
                found.update(t for t in row["tests"] if isinstance(t, str))
        return found

    passed, failed = names("passed"), names("failed")
    return len(passed), len(failed), sorted(failed)


def _findings(review: dict[str, Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for lens in _dicts((review or {}).get("lenses")):
        out.extend({"lens": lens.get("lens"), **f} for f in _dicts(lens.get("findings")))
    return out


def _attempt(task_id: str, events: list[CompletionEvent], state: ServiceState) -> AttemptDetail:
    newest = max(reversed(events), key=_event_time) if events else None

    def newest_with(field: str) -> dict[str, Any] | None:
        carrying = [e for e in events if isinstance(getattr(e, field, None), dict)]
        return getattr(max(reversed(carrying), key=_event_time), field) if carrying else None

    own_slice = state.task_id == task_id
    extra = state.extra if own_slice and isinstance(state.extra, dict) else {}

    def block(field: str) -> dict[str, Any] | None:
        found = newest_with(field)  # an empty block on an event still wins over the slice
        if found is not None:
            return found
        stored = extra.get(field)
        return stored if isinstance(stored, dict) else None

    verification, review = block("verification"), block("review")
    correlation = newest_with("correlation") or {}
    branch = correlation.get("branch")
    pr = correlation.get("pr_number")
    pr_ref = (
        str(pr)
        if (isinstance(pr, int) and not isinstance(pr, bool)) or (isinstance(pr, str) and pr)
        else None
    )
    passed, failed, failing = _test_counts(verification)
    return AttemptDetail(
        task_id=task_id,
        status=newest.status if newest else state.status,
        observed_at=_event_time(newest) if newest else None,
        branch=branch if isinstance(branch, str) and branch else None,
        pr_ref=pr_ref,
        tests_passed=passed,
        tests_failed=failed,
        failing_tests=failing,
        plan_findings=_findings(review),
        approval_pending=own_slice and is_review(state.status or ""),
    )


def attempts(item: WorkItem) -> dict[str, list[AttemptDetail]]:
    """Per-stage attempts, grouped by task id in first-seen order."""
    result: dict[str, list[AttemptDetail]] = {}
    for stage, service in _STAGE_SERVICE.items():
        state: ServiceState = getattr(item, service.value)
        groups: dict[str, list[CompletionEvent]] = {}
        for event in item.timeline:
            if event.service == service and _is_scalar(event) and event.task_id:
                groups.setdefault(event.task_id, []).append(event)
        result[stage] = [_attempt(tid, evs, state) for tid, evs in groups.items()]
        if state.task_id and state.task_id not in groups:
            result[stage].append(_attempt(state.task_id, [], state))
    return result
