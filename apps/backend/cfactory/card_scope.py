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

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple

from pydantic import BaseModel

from .cards import Card, CardStore, _issue_project
from .config import DEFAULT_TENANT
from .git_connections import GitResourceNotFoundError
from .models import CompletionEvent, Service, ServiceState, WorkItem, as_utc
from .status_taxonomy import is_dead_stage, is_review, is_terminal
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


# ── a card's own runs, wherever their results are stored (#748) ───────────────


class _Task(NamedTuple):
    """An upstream task as a stored slice or event names it."""

    service: Service
    task_id: str
    project: str | None  # TFactory only: its ids repeat across projects (#672)


@dataclass(frozen=True, eq=False)
class _Run:
    """One recorded dispatch of a card's stage."""

    card: Card
    service: Service
    ids: frozenset[str]
    by_ref: str | None  # the only thing an attempt older than #673 recorded
    project: str | None
    since: datetime | None  # a re-run keeps its task id: only later reports are its own
    past: bool  # from ``history``


def _sent_at(attempt: dict[str, Any]) -> datetime:
    try:
        return as_utc(datetime.fromisoformat(str(attempt.get("dispatched_at"))))
    except ValueError:
        return datetime.max.replace(tzinfo=UTC)  # unknown: no report can be shown to be later


def _runs(card: Card) -> list[_Run]:
    """The runs a card recorded, newest first per stage. A send with no answer yet is none."""
    found = []
    for stage, service in _STAGE_SERVICE.items():
        entry = (card.stage_runs or {}).get(stage)
        if not isinstance(entry, dict):
            continue
        history = entry.get("history")
        for past, attempt in enumerate([entry, *(history if isinstance(history, list) else [])]):
            if not isinstance(attempt, dict) or attempt.get("service") != service.value:
                continue
            own = {str(v) for k in ("upstream_id", "listed_id") if (v := attempt.get(k))}
            ref = str(attempt.get("ref") or "")
            if own or ref or attempt.get("dispatched_at"):
                project = attempt.get("upstream_project") if service is Service.TFACTORY else None
                found.append(
                    _Run(
                        card=card,
                        service=service,
                        ids=frozenset(own | ({ref} if ref else set())),
                        by_ref=ref if ref and not own else None,
                        project=project or None,
                        since=_sent_at(attempt)
                        if attempt.get("reran") or attempt.get("resumed")
                        else None,
                        past=past > 0,
                    )
                )
    return found


class _RunIndex:
    """Which of some runs a stored task is."""

    def __init__(self, runs: Iterable[_Run]) -> None:
        self._runs: dict[tuple[Service, str], list[_Run]] = {}
        for run in runs:
            for name in run.ids:
                self._runs.setdefault((run.service, name), []).append(run)

    def _named(self, *names: str, service: Service) -> list[_Run]:
        return [run for name in names for run in self._runs.get((service, name), [])]

    def by_id(self, task: _Task) -> list[_Run]:
        return self._named(task.task_id, f"af-{task.task_id}", service=task.service)

    def by_key(self, key: str, task: _Task) -> list[_Run]:
        """Attempts that recorded no id, only the key this row has."""
        return [run for run in self._named(key, service=task.service) if run.by_ref == key]


def _event_task(row: WorkItem, event: CompletionEvent) -> _Task:
    project = None
    if event.service is Service.TFACTORY:
        state = row.tfactory
        known = state.extra.get("project_id") if state.task_id == event.task_id else None
        project = event.project_id or known or None
    return _Task(event.service, event.task_id, project)


def _slice_task(row: WorkItem, service: Service) -> _Task | None:
    state: ServiceState = getattr(row, service.value)
    if not state.task_id:
        return None
    project = state.extra.get("project_id") if service is Service.TFACTORY else None
    return _Task(service, state.task_id, project or None)


def _tasks(row: WorkItem) -> set[_Task]:
    slices = {task for service in Service if (task := _slice_task(row, service))}
    return slices | {_event_task(row, event) for event in row.timeline if event.task_id}


@dataclass(eq=False)
class _Report:
    """What one stored row says about one run."""

    row: WorkItem
    run: _Run
    events: list[CompletionEvent]
    state: ServiceState | None = None  # the stored slice, when it names the run

    @property
    def newest(self) -> CompletionEvent | None:
        scalar = [event for event in self.events if _is_scalar(event)]
        return max(reversed(scalar), key=_event_time) if scalar else None

    @property
    def scalars(self) -> dict[str, str | None]:
        """A poll knows only these; the rest of a slice may be an earlier task's."""
        source = self.state or self.newest
        fields = ("task_id", "status", "phase")
        return {name: getattr(source, name, None) for name in fields}

    @property
    def rank(self) -> tuple[bool, bool, float, float]:
        """One with a status before a worker's event alone, finished before unfinished,
        then the newest event. The row's own time comes last: a heartbeat of another
        stage changes it."""
        status, newest, written = self.scalars["status"], self.newest, self.row.updated_at
        return (
            status is not None,
            is_terminal(status) or is_dead_stage(status),
            _event_time(newest).timestamp() if newest else 0.0,
            written.timestamp() if written else 0.0,
        )


class _Ownership:
    """Which stored results belong to some cards of one repository."""

    def __init__(self, cards: CardStore, mine: Sequence[Card], repo_id: int | None) -> None:
        self._cards, self._repo_id = cards, repo_id
        self._tenants = {card.tenant_id for card in mine}
        own = {card_id(card) for card in mine}
        self.runs = [run for card in mine for run in _runs(card)]
        self._mine = _RunIndex(self.runs)
        # Every tenant's cards, deleted ones too: read only to refuse, never to show.
        self._others = _RunIndex(
            run
            for card, _ in cards.stage_run_cards()
            if card_id(card) not in own
            for run in _runs(card)
        )
        self._elsewhere: dict[tuple[str, str], bool] = {}

    def _is_elsewhere(self, card: Card) -> bool:
        """In another tenant, or in another or unverifiable repository."""
        key = card_id(card)
        if key not in self._elsewhere:
            repo_id = effective_repository_id(self._cards, card)
            self._elsewhere[key] = (
                card.tenant_id not in self._tenants or repo_id is None or repo_id != self._repo_id
            )
        return self._elsewhere[key]

    def foreign(self, row: WorkItem, task: _Task) -> bool:
        """Whether a card elsewhere recorded this task too: then it is nobody's."""
        claims = [
            run
            for run in self._others.by_id(task)
            if run.project is None or task.project is None or run.project == task.project
        ]
        if not self._mine.by_id(task):
            claims += self._others.by_key(row.correlation_key, task)
        return any(self._is_elsewhere(run.card) for run in claims)

    def _owners(self, row: WorkItem, task: _Task) -> list[_Run]:
        named = [*self._mine.by_id(task), *self._mine.by_key(row.correlation_key, task)]
        # A blank project can mean that two projects hold the id (adapters/tfactory.py).
        runs = [run for run in dict.fromkeys(named) if run.project in (None, task.project)]
        return [] if runs and self.foreign(row, task) else runs

    def contradicted(self, row: WorkItem) -> bool:
        """Whether the row names a run's id in another, or an unnamed, TFactory project."""
        return any(
            run.project not in (None, task.project)
            for task in _tasks(row)
            for run in self._mine.by_id(task)
        )

    def reports(self, row: WorkItem) -> dict[_Run, _Report]:
        """What ``row`` says about each of the cards' runs."""
        found: dict[_Run, _Report] = {}
        for event in row.timeline:
            if not event.task_id:
                continue
            for run in self._owners(row, _event_task(row, event)):
                later = event.updated_at and run.since and event.updated_at >= run.since
                if run.since is None or later:
                    found.setdefault(run, _Report(row, run, [])).events.append(event)
        for service in Service:
            task = _slice_task(row, service)
            for run in self._owners(row, task) if task else []:
                if run.since is None or (run in found and found[run].newest):
                    report = found.setdefault(run, _Report(row, run, []))
                    report.state = getattr(row, service.value)
        return found


def _distinct(events: Iterable[CompletionEvent]) -> list[CompletionEvent]:
    """The events in time order, each once. One without an id is only itself."""
    once: dict[object, CompletionEvent] = {}
    for event in events:
        once.setdefault(event.id or id(event), event)
    return sorted(once.values(), key=_event_time)


def _view(
    key: str, title: str, events: list[CompletionEvent], slices: dict[Service, ServiceState]
) -> WorkItem:
    times = [event.time for event in events if event.time is not None]
    return WorkItem(
        correlation_key=key,
        title=title,
        timeline=events,
        created_at=min(times, default=None),
        updated_at=max(times, default=None),
    ).model_copy(update={service.value: state for service, state in slices.items()})


class CardItem(NamedTuple):
    """A card's view of its results, and how it was made."""

    item: WorkItem
    filtered: bool
    attempts: dict[str, list[AttemptDetail]]


def card_item(cards: CardStore, items: WorkItemStore, card: Card) -> CardItem | None:
    """The results of the runs ``card`` recorded, from whichever rows hold them (#748).

    A card whose only run per stage reports under the card's key keeps the answer of
    :func:`scoped_item`. None when nothing is stored for the card.
    """
    key = card.correlation_key or ""
    owned = _Ownership(cards, [card], effective_repository_id(cards, card))
    ids = {name for run in owned.runs for name in run.ids}
    # PFactory's closing event puts a discarded session on ``pf-<session>``.
    closed = {
        f"pf-{name}" for run in owned.runs if run.service is Service.PFACTORY for name in run.ids
    }
    tasks = ids | {name.removeprefix("af-") for name in ids}
    rows = items.holding({key} | ids | closed, sorted(tasks))
    base = rows.get(key)
    reports = [report for row in rows.values() for report in owned.reports(row).values()]
    if base is None and not reports:
        return None

    current = {service: [r for r in owned.runs if r.service is service] for service in Service}
    if (
        base is not None
        and all(len(runs) <= 1 and not any(r.past for r in runs) for runs in current.values())
        and all(report.row is base for report in reports)
        and not owned.contradicted(base)
        and not any(owned.foreign(base, task) for task in _tasks(base))
    ):
        view, filtered = scoped_item(cards, card, base)
        return CardItem(view, filtered, attempts(view))

    best: dict[_Run, _Report] = {}
    for report in sorted(reports, key=lambda r: r.rank):
        best[report.run] = report
    slices = {service: ServiceState() for service in Service}
    for service, runs in current.items():
        if runs and (latest := best.get(runs[0])):
            own = _distinct(e for r in reports if r.run is runs[0] for e in r.events)
            slices[service] = _rebuilt_slice(own, service).model_copy(update=latest.scalars)
    rest = [service for service, runs in current.items() if not runs]
    events = [event for report in reports for event in report.events]
    if base is not None:
        # A stage this card never sent: what the row under its key says, as before.
        seen = scoped_item(cards, card, base)[0]
        for service in rest:
            stored = [e for e in seen.timeline if e.service is service]
            kept = [e for e in stored if not owned.foreign(base, _event_task(base, e))]
            task = _slice_task(seen, service)
            hidden = len(kept) < len(stored) or (task and owned.foreign(base, task))
            slices[service] = (
                _rebuilt_slice(kept, service) if hidden else getattr(seen, service.value)
            )
            events += kept
    timeline = _distinct(events)
    view = _view(key, card.title, timeline, slices)
    return CardItem(view, True, _all_attempts(view, owned.runs, best))


def _all_attempts(
    view: WorkItem, runs: list[_Run], best: dict[_Run, _Report]
) -> dict[str, list[AttemptDetail]]:
    """:func:`attempts`, with the runs that only a poll reported, oldest run first."""
    result = attempts(view)
    for stage, service in _STAGE_SERVICE.items():
        listed = {attempt.task_id: attempt for attempt in result[stage]}
        ordered: dict[str, AttemptDetail] = {}
        for run in reversed([r for r in runs if r.service is service and r in best]):
            state = ServiceState().model_copy(update=best[run].scalars)
            if state.task_id:
                polled = _attempt(state.task_id, [], state)
                polled.approval_pending = polled.approval_pending and not run.past
                found = listed.pop(state.task_id, None) or polled
                ordered.setdefault(state.task_id, found)
        result[stage] = [*ordered.values(), *listed.values()]
    return result


def repository_items(
    cards: CardStore, items: WorkItemStore, group: Sequence[Card], repo_id: int
) -> list[WorkItem]:
    """The stored rows holding results of ``group``, a repository's cards, for its totals.

    One view per row, and a run that two rows hold counts on one of them only.
    """
    owned = _Ownership(cards, group, repo_id)
    keyed: dict[str, list[Card]] = {}
    for card in group:
        if card.correlation_key:
            keyed.setdefault(card.correlation_key, []).append(card)
    rows = items.holding((), None)
    found = {key: owned.reports(row) for key, row in rows.items()}
    best: dict[_Run, _Report] = {}
    for report in sorted(
        (r for by_run in found.values() for r in by_run.values()), key=lambda r: r.rank
    ):
        best[report.run] = report

    views = []
    for key, row in rows.items():
        here = [report for run, report in found[key].items() if best[run] is report]
        moved = len(here) < len(found[key])
        joined = keyed.get(key)
        if (
            joined
            and not moved
            and not owned.contradicted(row)
            and not any(owned.foreign(row, task) for task in _tasks(row))
        ):
            view, filtered = scoped_item(cards, joined[0], row, repository_peers=joined[1:])
            if not (filtered and here):  # a filtered view leaves out the cards' earlier runs
                views.append(view)
                continue
        if here or (joined and not moved):
            events = _distinct(e for report in here for e in report.events)
            slices = {service: _rebuilt_slice(events, service) for service in Service}
            for report in here:
                if report.state is not None:
                    service = report.run.service
                    slices[service] = slices[service].model_copy(update=report.scalars)
            title = (joined[0] if joined else here[0].run.card).title
            views.append(_view(key, title, events, slices))
    return views
