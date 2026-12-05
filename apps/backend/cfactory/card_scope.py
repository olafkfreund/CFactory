"""Which part of a shared work item belongs to one card (#583).

``work_items.correlation_key`` is globally unique, so cards in different
repositories that carry the same key share ONE work item whose slices and
timeline merge every run. A repository check on the card is therefore not
enough: the item itself has to be filtered down to the events the card's own
dispatches produced. Reads and the completion write-back both decide ownership
here, with one rule, so they cannot disagree.

Must not import ``card_intake`` or ``mcp``: both import this module.
"""

from __future__ import annotations

from datetime import UTC, datetime

from .cards import Card, CardStore, _issue_project
from .git_connections import GitResourceNotFoundError
from .models import CompletionEvent, Service, ServiceState, WorkItem
from .store import _ANNOTATION_FIELDS, _is_worker_event, _is_worker_progress_event


def effective_repository_id(cards: CardStore, card: Card) -> int | None:
    """The repository a card's dispatches go to, or None when that is not verifiable.

    Follows dispatch's own resolution (``CardStore.resolve_repository``), but that
    falls through to the tenant default by design. The default is only trusted
    while it is the tenant's single repository: otherwise changing the default
    would re-attribute every unpinned card's past runs.
    """
    project = _issue_project(card.issue_ref)
    try:
        resolved = cards.resolve_repository(repository_id=card.repository_id, project=project)
    except GitResourceNotFoundError:
        return None
    if resolved is None:
        return None
    repo = resolved.repository
    pinned = card.repository_id is not None or (
        bool(project) and project in (repo.project, repo.work_item_project)
    )
    return repo.id if pinned or len(cards.repositories()) == 1 else None


def matches_event(card: Card, event: CompletionEvent) -> bool:
    """True when one of the card's dispatches to the event's service produced it."""
    if not event.task_id:
        return False
    refs = (event.task_id, f"af-{event.task_id}")
    return any(
        isinstance(entry, dict)
        and entry.get("service") == event.service.value
        and entry.get("ref") in refs
        for entry in (card.stage_runs or {}).values()
    )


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
        (other_repo is None or other_repo != repo_id) and matches_event(other, event)
        for other, other_repo in others
    )


def other_claimants(cards: CardStore, card: Card, key: str) -> list[tuple[Card, int | None]]:
    """The other claimants of ``key``, each with its effective repository."""
    return [
        (other, effective_repository_id(cards, other))
        for other in claimants(cards, key)
        if other.card_key != card.card_key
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
    return ServiceState(
        task_id=event.task_id,
        status=event.status,
        phase=event.phase,
        usage=event.usage,
        extra=extra,
    )


def scoped_item(cards: CardStore, card: Card, item: WorkItem) -> tuple[WorkItem, bool]:
    """The card's view of ``item`` and whether it had to be filtered.

    The item is returned unchanged only when the key is exclusive to the card:
    every other claimant is in the card's verifiable repository AND the card has
    dispatch evidence for the key (a ref equal to it, or a match on one of its
    events). Otherwise the view holds only the events the card owns.
    """
    repo_id = effective_repository_id(cards, card)
    others = other_claimants(cards, card, item.correlation_key)
    same_repository = all(repo_id is not None and other_repo == repo_id for _, other_repo in others)
    has_evidence = any(
        isinstance(entry, dict) and entry.get("ref") == item.correlation_key
        for entry in (card.stage_runs or {}).values()
    ) or any(matches_event(card, event) for event in item.timeline)
    if same_repository and has_evidence:
        return item, False

    owned = [e for e in item.timeline if owns_event(card, e, others, repo_id)]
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
