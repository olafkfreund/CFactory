"""Persistence for WorkItems — the cross-service correlation store.

A WorkItem is keyed by its correlation key (the GitHub issue number) and holds a
per-service slice (plan / code / test) plus an ordered event timeline. Completion
events upsert the matching slice and append to the timeline.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import TYPE_CHECKING, Any, cast

from factory_common.logsafe import sanitize_log
from sqlalchemy import DateTime, Index, Integer, Select, String, inspect, or_, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.types import JSON

from .config import DEFAULT_TENANT, get_settings
from .db import Base, add_column_ddl, make_engine
from .models import CompletionEvent, Liveness, Service, ServiceState, WorkItem, as_utc
from .status_taxonomy import is_dead_stage, is_done, is_terminal as _is_terminal
from .usage import add_usage, empty_bucket

if TYPE_CHECKING:
    from .adapters.base import AdapterItem

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


# Idle budget before an active (non-terminal) stage is flagged stalled (#105).
# Generous by default — real stages can be legitimately quiet (LLM calls, Docker,
# stability re-runs); mirrors TFactory's watchdog default. Env-tunable.
_DEFAULT_STALL_DEADLINE_SECONDS = 900.0
_PIPELINE_ORDER = ("pfactory", "aifactory", "tfactory")


def stall_deadline_seconds() -> float:
    """The stall deadline in seconds (env ``CFACTORY_STALL_DEADLINE_SECONDS``)."""
    raw = os.environ.get("CFACTORY_STALL_DEADLINE_SECONDS")
    if raw is None:
        return _DEFAULT_STALL_DEADLINE_SECONDS
    try:
        val = float(raw)
    except ValueError:
        return _DEFAULT_STALL_DEADLINE_SECONDS
    return val if val > 0 else _DEFAULT_STALL_DEADLINE_SECONDS


# How long a dead (stalled/stuck) stage stays on the board before the poller
# removes its row (#479, #187). Long enough to be seen and counted in needs-you.
_DEFAULT_STALLED_PRUNE_HOURS = 24.0


def stalled_prune_seconds() -> float:
    """The dead-row removal age in seconds (env ``CFACTORY_STALLED_PRUNE_HOURS``)."""
    raw = os.environ.get("CFACTORY_STALLED_PRUNE_HOURS")
    try:
        hours = float(raw) if raw is not None else _DEFAULT_STALLED_PRUNE_HOURS
    except ValueError:
        hours = _DEFAULT_STALLED_PRUNE_HOURS
    return (hours if hours > 0 else _DEFAULT_STALLED_PRUNE_HOURS) * 3600


# `_as_aware` used to live here as a second copy of `db.as_utc`, used only for
# liveness arithmetic. Folded into the one implementation (#258) so the read
# path and the clock arithmetic cannot disagree about what a naive stored
# timestamp means.


def compute_liveness(
    item: WorkItem,
    *,
    now: datetime | None = None,
    deadline_seconds: float | None = None,
) -> Liveness:
    """Compute a WorkItem's liveness signal (RFC-0008 §3.4, #105).

    The *active frontier* is the furthest-along service (pfactory → aifactory →
    tfactory) that has a status; the item is "active" only when that frontier
    status is non-terminal (an agent claims to be working). ``stalled`` is True
    when it's active but ``updated_at`` hasn't moved within ``deadline_seconds``
    — the silent 'reviewing' hang from the taskboard demo. An item between
    stages (frontier terminal, downstream not started) is NOT flagged, to keep
    false positives out of the watch plane.
    """
    now = now or _now()
    deadline = stall_deadline_seconds() if deadline_seconds is None else deadline_seconds
    updated = as_utc(item.updated_at)
    age = (now - updated).total_seconds() if updated is not None else 0.0

    last_service: str | None = None
    last_status: str | None = None
    for svc in _PIPELINE_ORDER:
        status = getattr(item, svc).status
        if status:
            last_service, last_status = svc, status

    active = last_status is not None and not _is_terminal(last_status)
    stalled = active and updated is not None and age > deadline
    return Liveness(
        last_activity_age_seconds=round(age, 1),
        active_service=last_service if active else None,
        active_status=last_status if active else None,
        stalled=stalled,
        deadline_seconds=deadline,
    )


def _row_has_stage_data(row: WorkItemRow) -> bool:
    """True if any of the three service stages carries a status or task_id —
    i.e. the work item still represents real upstream state."""
    for svc in ("pfactory", "aifactory", "tfactory"):
        data = getattr(row, svc, None) or {}
        if data.get("status") or data.get("task_id"):
            return True
    return False


def _is_worker_event(event: CompletionEvent) -> bool:
    """True for a v1.3 live per-worker sub-event (``phase:"worker"`` + worker)."""
    return event.phase == "worker" and event.worker is not None


def _is_worker_progress_event(event: CompletionEvent) -> bool:
    """True for a Tier-1.5 heartbeat sample (``phase:"worker_progress"`` + worker).

    A stream sample appended to the rolling ``worker_progress`` series — it never
    mutates the scalar service slice (it is not terminal)."""
    return event.phase == "worker_progress" and event.worker is not None


# Cap the rolling per-worker progress series. A ~10s heartbeat over a long build
# would otherwise grow unbounded; keeping the last ~120 points (~20 min at 10s)
# bounds store growth while leaving plenty for a smooth sparkline. The series is
# only needed WHILE running and is pruned entirely on a terminal event.
_PROGRESS_SERIES_CAP = 120


def _coerce_ts_ms(event: CompletionEvent) -> int:
    """Best-effort epoch-ms for a heartbeat sample, from the event ``updated_at``.

    Gives the series a monotone-ish x-axis for the sparkline even when individual
    heartbeats don't carry their own timestamp. Never raises."""
    try:
        return int(event.updated_at.timestamp() * 1000)
    except (AttributeError, ValueError, OSError):  # pragma: no cover - defensive
        return 0


def rollup_by(workers: dict | None, dim: str) -> dict[str, dict]:
    """Roll a ``worker_id -> worker`` map up by a dimension (``provider``/``model``).

    Returns ``{dim_value: {tokens..., cost_usd, workers: <count>}}``. Workers
    with a null/empty dimension value bucket under ``"unknown"``. Pure +
    side-effect-free so the API can recompute it on read.
    """
    out: dict[str, dict] = {}
    for w in (workers or {}).values():
        wd = w if isinstance(w, dict) else w.model_dump()
        key = wd.get(dim) or "unknown"
        b = out.setdefault(key, empty_bucket())
        add_usage(b, wd, count_worker=True)
        b["duration_ms"] = b.get("duration_ms", 0) + (wd.get("duration_ms", 0) or 0)
        # A provider bucket shares one billing mode (#96); carry it when present
        # (live worker sub-events may omit it — then it stays absent until the
        # terminal by_provider rollup supplies it).
        if wd.get("billing_mode"):
            b.setdefault("billing_mode", wd.get("billing_mode"))
    return out


def _already_recorded(timeline: list | None, event: CompletionEvent) -> bool:
    """True if this event is already in the timeline (idempotency check).

    Live per-worker sub-events (v1.3, ``phase:"worker"``) dedup on
    ``(service, correlation_key, worker_id)`` — every worker shares the same
    ``status`` ("worker_done"), so the legacy ``(service, status)`` key would
    wrongly collide across distinct workers. A re-emit of the *same* worker_id
    is a no-op for the timeline (the slice still upserts/replaces — no double
    count). When the producer also stamps a per-event ``id`` we honour it first
    (re-delivery → no-op).

    For non-worker events the per-event envelope ``id`` (#468 — AIFactory #466 /
    TFactory #282) is the SOLE dedup key (#471 cutover): exactly-once on the ``id``
    makes the outbox relay's re-delivery a no-op *and* lets a legitimate re-run
    after handback through (same service + status but a new ``id``). The legacy
    ``(service, correlation_key, status)`` fallback was removed — every producer
    now stamps an ``id``, and that key wrongly collided on legitimate re-runs. A
    non-worker event WITHOUT an ``id`` is an ingest anomaly (logged), recorded
    without id-dedup rather than silently collapsed onto the removed legacy key.
    """
    entries = timeline or []
    # Heartbeat samples (``phase:"worker_progress"``) are a high-frequency STREAM:
    # every ~10s tick is a distinct, wanted sample. They are never deduped here
    # (and are not appended to the timeline at all — see upsert_from_event), so
    # the legacy ``(service, status="running")`` key can't collapse them.
    if _is_worker_progress_event(event):
        return False
    if event.id:
        return any(e.get("id") == event.id for e in entries)
    if _is_worker_event(event):
        wid = event.worker.worker_id
        return any(
            e.get("service") == event.service.value
            and (e.get("worker") or {}).get("worker_id") == wid
            for e in entries
        )
    # #471 cutover: the CloudEvents ``id`` is the only dedup key now. A non-worker
    # event without one is an ingest anomaly — every producer stamps an ``id``, so
    # this means a producer regressed or a malformed event slipped through. Surface
    # it (don't silently fall back to the removed legacy key) and record it anyway
    # (return False) — dropping a real terminal event is worse than a missed dedup.
    # Grep marker: "missing CloudEvents id".
    logger.error(
        "[#471] ingest anomaly: completion event missing CloudEvents id — "
        "service=%s correlation_key=%s status=%s; recording without id-dedup",
        event.service.value,
        event.correlation_key,
        event.status,
    )
    return False


# Clock drift allowed between TFactory pods before a stored time is not believed.
_CLOCK_SKEW = timedelta(minutes=5)
# Timeline key for an event that came without a time (kept by the JSON column).
_UNTIMED = "untimed"

# Card write-backs one delivery makes before it leaves a moving item to the next.
_APPLY_ROUNDS = 3


def _card_input(item: WorkItem) -> tuple[list[str | None], list[CompletionEvent]]:
    """What a card write reads. Cards that share an item use its timeline."""
    return [getattr(item, service.value).status for service in Service], item.timeline


def _event_time(event: CompletionEvent) -> datetime:
    """``updated_at``, which the model fills in for every event."""
    return event.updated_at or _now()


def _entry(event: CompletionEvent) -> dict[str, Any]:
    """``event`` as stored in the timeline, marked if its time is only arrival time."""
    entry = event.model_dump(mode="json")
    return {**entry, _UNTIMED: True} if event.untimed else entry


def _is_older_attempt(timeline: list[dict[str, Any]] | None, event: CompletionEvent) -> bool:
    """True if a newer TFactory result for this task is already recorded (TFactory#1718).

    A rerun reuses the task id and its envelope has no attempt number, so the
    event time is the order: reruns never overlap (TFactory#1853). Events with no
    ``id`` (the live-feed bridge) or no time of their own (stamped on arrival)
    take no part, and a stored time in the future is ignored, so one bad value
    cannot freeze a task.
    """
    if event.service != Service.TFACTORY or not event.id or event.untimed:
        return False
    if _is_worker_event(event) or _is_worker_progress_event(event):
        return False
    latest = _now() + _CLOCK_SKEW
    for entry in timeline or []:
        past = CompletionEvent(**entry)
        if (
            past.id
            and not entry.get(_UNTIMED)
            and not _is_worker_event(past)
            and (past.service, past.task_id, past.project_id)
            == (event.service, event.task_id, event.project_id)
            and _event_time(event) < _event_time(past) <= latest
        ):
            return True
    return False


def _apply_worker_progress(prev: dict, event: CompletionEvent) -> dict:
    """Build the slice for a Tier-1.5 heartbeat (``phase:"worker_progress"``).

    APPENDS a ProgressPoint to the rolling per-worker series, capped at the last
    ``_PROGRESS_SERIES_CAP`` points. Does NOT touch the service slice's
    status/phase/usage/workers — it's a stream, not a terminal record (and the
    caller appends no timeline entry; the series IS the record).
    """
    w = event.worker
    series_map = dict(prev.get("worker_progress") or {})
    series = list(series_map.get(w.worker_id) or [])
    series.append(
        {
            "ts": _coerce_ts_ms(event),
            "total_tokens": w.total_tokens,
            "cost_usd": w.cost_usd,
            "elapsed_ms": w.elapsed_ms,
        }
    )
    if len(series) > _PROGRESS_SERIES_CAP:
        series = series[-_PROGRESS_SERIES_CAP:]
    series_map[w.worker_id] = series
    slice_dict = {**prev, "worker_progress": series_map}
    # task_id is handy for the running-task progress API but never overwrites an
    # existing one.
    slice_dict.setdefault("task_id", event.task_id)
    return slice_dict


def _apply_worker(prev: dict, event: CompletionEvent) -> dict:
    """Build the slice for a live per-worker sub-event (``phase:"worker"``).

    Upserts into the slice's ``workers`` map (idempotent by worker_id — a re-emit
    replaces, no double count) WITHOUT touching the service-level
    usage/status/phase, then recomputes the provider/model rollups from the
    resulting map.
    """
    workers = dict(prev.get("workers") or {})
    workers[event.worker.worker_id] = event.worker.model_dump()
    return {
        **prev,
        "task_id": prev.get("task_id") or event.task_id,
        "workers": workers,
        "by_provider": rollup_by(workers, "provider"),
        "by_model": rollup_by(workers, "model"),
    }


# Slice fields a polled snapshot is structurally blind to: they exist only on the
# completion-event path (POST /api/events). A poll must carry them forward rather
# than write its own empty defaults over them — see upsert_snapshot (#257).
_POLL_BLIND_FIELDS = ("usage", "workers", "worker_progress", "by_provider", "by_model")


def _hold_failed_verify(
    service: Service, existing: dict[str, Any], new_slice: dict[str, Any]
) -> None:
    """Keep this task's ``verify_failed*`` over a polled done-looking status (#716)."""
    # The same id in two TFactory projects is two tasks. A missing one names neither.
    projects = {(s.get("extra") or {}).get("project_id") for s in (existing, new_slice)}
    if (
        service == Service.TFACTORY
        and existing.get("task_id") == new_slice.get("task_id")
        and len(projects - {None}) <= 1
        and str(existing.get("status")).startswith("verify_failed")
        # The list sends no outcome for ``generated_empty``, so it arrives unrewritten.
        # A listed failure is held too: a row without ``phase`` would drop the reason.
        and (
            is_done(new_slice.get("status"))
            or str(new_slice.get("status")).startswith(("generated_empty", "verify_failed"))
        )
    ):
        new_slice["status"] = existing["status"]
        new_slice["phase"] = existing.get("phase")


def _apply_terminal_or_scalar(prev: dict, event: CompletionEvent) -> dict:
    """Build the slice for an ordinary / terminal event.

    Refreshes the scalar slice but PRESERVES any per-worker map accumulated from
    live sub-events. A terminal event that carries its own
    ``usage.workers``/``by_provider``/``by_model`` seeds the slice too (terminal
    rollup), recomputing rollups from the merged worker map for consistency. The
    rolling progress series is preserved while running and pruned on a terminal
    event so finished tasks don't bloat the store.
    """
    slice_dict = ServiceState(
        task_id=event.task_id,
        status=event.status,
        phase=event.phase,
        usage=event.usage,
    ).model_dump()
    # Cost is last-known-good: a plain status/phase event (no usage of its own —
    # e.g. a human_review or failed transition) must NOT clobber the usage already
    # recorded from a live snapshot, else the cockpit drops a real figure back to
    # zero. Carry the previous slice's usage forward when this event omits it.
    if event.usage is None and prev.get("usage"):
        slice_dict["usage"] = prev["usage"]
    workers = dict(prev.get("workers") or {})
    if event.usage and event.usage.workers:
        for w in event.usage.workers:
            workers[w.worker_id] = w.model_dump()
    slice_dict["workers"] = workers
    # Prefer the terminal event's explicit breakdowns when present; otherwise
    # derive from the worker map.
    if event.usage and event.usage.by_provider:
        slice_dict["by_provider"] = event.usage.by_provider
    else:
        slice_dict["by_provider"] = rollup_by(workers, "provider")
    if event.usage and event.usage.by_model:
        slice_dict["by_model"] = event.usage.by_model
    else:
        slice_dict["by_model"] = rollup_by(workers, "model")
    if _is_terminal(event.status):
        slice_dict["worker_progress"] = {}
    else:
        slice_dict["worker_progress"] = prev.get("worker_progress") or {}
    return slice_dict


# Optional per-event annotation blocks carried onto the service slice's
# ``extra`` map, all following the same additive pattern: present on the event ->
# stored under the same key; absent -> the slice is untouched. access = RFC-0007
# (#88) credentialed-lane honesty; verification = RFC-0006 (#76) gate-normalized
# VAL block; routing = RFC-0014 (#124) cost-aware routing decision (now incl.
# the Factory#272 tier/tier_source/savings_usd); injection_scan (Factory#273),
# dependency_review (TFactory#650) and votes (TFactory#649) = the #167
# security-gate / judge-vote verdicts.
_ANNOTATION_FIELDS = (
    "access",
    "verification",
    "routing",
    "injection_scan",
    "dependency_review",
    "votes",
    # review = #245 PFactory plan-review verdict, so the cockpit can disable
    # Approve on a gate-blocked plan instead of letting the click 409.
    "review",
    # #716: TFactory's verdict and the reason for it.
    "outcome",
    "halt_reason",
)


def _attach_access_verification(slice_dict: dict, event: CompletionEvent) -> dict:
    """Carry the optional per-event annotation blocks onto a slice.

    Every ``_ANNOTATION_FIELDS`` block present on the event lands under the
    slice's ``extra`` map; absent blocks leave the slice untouched, so legacy
    envelopes round-trip unchanged. Returns the slice for chaining.
    """
    extra = dict(slice_dict.get("extra") or {})
    for field in _ANNOTATION_FIELDS:
        value = getattr(event, field, None)
        if value:
            # Pydantic model on the event (e.g. routing); persist JSON-safe.
            extra[field] = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    if extra:
        slice_dict["extra"] = extra
    return slice_dict


# Who wrote a row, and the repositories each writer reported (#636). Writer ids are
# "<service>:<task_id>"; the markers below have no ":" and never gain a repository,
# so a row carrying one stays admin-only.
Reports = dict[str, list[str]]
UNAUTHENTICATED_WRITER = "unauthenticated"
_LEGACY_WRITER = "legacy"  # written before reports were recorded (SQL NULL)
_RETENANT_WRITER = "retenant"
RowVersion = tuple[datetime, datetime, Reports]


def writer_id(service: str, task_id: str | None) -> str:
    return f"{service}:{task_id or ''}"


def _reports_of(row: WorkItemRow) -> Reports:
    return row.repo_reports if row.repo_reports is not None else {_LEGACY_WRITER: []}


def _record(row: WorkItemRow, writer: str, repo: str | None = None) -> None:
    """Add ``writer`` (and ``repo``, if it reported one) to the row. Only ever adds."""
    reports = {w: list(repos) for w, repos in _reports_of(row).items()}
    repos = reports.setdefault(writer, [])
    if isinstance(repo, str) and repo and repo not in repos:
        repos.append(repo)
    if reports == row.repo_reports:
        return
    row.repo_reports = reports
    if inspect(row).persistent:
        # Keep updated_at: onupdate would restart the stall clock (#105).
        flag_modified(row, "updated_at")


def _version_of(row: WorkItemRow) -> RowVersion:
    # Every content write moves updated_at; reports change without it.
    return row.created_at, row.updated_at, _reports_of(row)


class WorkItemRow(Base):
    __tablename__ = "work_items"
    # #710: a key is unique per tenant, not across tenants.
    __table_args__ = (
        Index(
            "ix_work_items_tenant_id_correlation_key", "tenant_id", "correlation_key", unique=True
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    correlation_key: Mapped[str] = mapped_column(String(128), index=True)
    # Tenant partition (#172). Always "default" in single-tenant mode; stamped
    # from the resolved request tenant when CFACTORY_MULTI_TENANT is on.
    tenant_id: Mapped[str] = mapped_column(
        String(64), default=DEFAULT_TENANT, server_default=DEFAULT_TENANT, index=True
    )
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    pfactory: Mapped[dict] = mapped_column(JSON, default=dict)
    aifactory: Mapped[dict] = mapped_column(JSON, default=dict)
    tfactory: Mapped[dict] = mapped_column(JSON, default=dict)
    timeline: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    # #636: authorization input only, never part of the WorkItem model.
    repo_reports: Mapped[Reports | None] = mapped_column(JSON, nullable=True)

    def to_model(self) -> WorkItem:
        return WorkItem(
            correlation_key=self.correlation_key,
            title=self.title,
            pfactory=ServiceState(**(self.pfactory or {})),
            aifactory=ServiceState(**(self.aifactory or {})),
            tfactory=ServiceState(**(self.tfactory or {})),
            timeline=[CompletionEvent(**e) for e in (self.timeline or [])],
            # Labelled UTC on the way out (#258) — a plain `DateTime` column
            # reads back naive, and an offsetless ISO string is read by the
            # browser in ITS zone, back-dating every row by the DST offset.
            created_at=as_utc(self.created_at),
            updated_at=as_utc(self.updated_at),
        )


def _ensure_tenant_column(engine: Engine) -> None:
    """Idempotent live-DB guard for the #172 ``tenant_id`` column.

    The deployed store bootstraps via ``create_all`` (no alembic step in the
    container), and ``create_all`` never ALTERs an existing table — so a DB
    created before #172 would crash every SELECT. The formal Alembic migration
    exists too; this guard covers deploys that don't run it. The DEFAULT
    backfills existing rows to the single ``default`` tenant.
    """
    if "tenant_id" in {c["name"] for c in inspect(engine).get_columns("work_items")}:
        return
    # The type comes off the model, not a literal beside it (#316). It happens to
    # agree today -- String(64) renders VARCHAR(64) on both dialects -- but this
    # is the same restatement that let the card guards drift, and a guard that is
    # right by luck is one edit from being wrong in silence.
    ddl = add_column_ddl(
        WorkItemRow, "tenant_id", f"NOT NULL DEFAULT '{DEFAULT_TENANT}'", engine.dialect
    )
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE work_items ADD COLUMN {ddl}"))
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_work_items_tenant_id ON work_items (tenant_id)")
        )


def _ensure_reports_column(engine: Engine) -> None:
    """The same live-DB guard for the #636 ``repo_reports`` column."""
    if "repo_reports" in {c["name"] for c in inspect(engine).get_columns("work_items")}:
        return
    ddl = add_column_ddl(WorkItemRow, "repo_reports", "", engine.dialect)
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE work_items ADD COLUMN {ddl}"))


def _ensure_tenant_key_index(engine: Engine) -> None:
    """The same live-DB guard for the #710 per-tenant unique key: an adopted
    database is stamped at head, so no revision ever runs against it. Safe to
    repeat, and to resume after stopping half way."""
    indexes = {i["name"]: i for i in inspect(engine).get_indexes("work_items")}
    plain = indexes.get("ix_work_items_correlation_key")
    if "ix_work_items_tenant_id_correlation_key" in indexes and plain and not plain["unique"]:
        return
    with engine.begin() as conn:
        # The new unique index goes first, so uniqueness never lapses.
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_work_items_tenant_id_correlation_key"
                " ON work_items (tenant_id, correlation_key)"
            )
        )
        conn.execute(text("DROP INDEX IF EXISTS ix_work_items_correlation_key"))
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_work_items_correlation_key"
                " ON work_items (correlation_key)"
            )
        )


def _upstream_row(
    rows: list[WorkItemRow], service: Service, task_id: str | None
) -> WorkItemRow | None:
    """Which of one key's rows an upstream task is (#710): the one already showing
    ``task_id`` (``default``'s first), else ``default``'s, else none."""
    ordered = sorted(rows, key=lambda r: (r.tenant_id != DEFAULT_TENANT, r.id))
    for row in ordered:
        if task_id is not None and (getattr(row, service.value) or {}).get("task_id") == task_id:
            return row
    return ordered[0] if ordered and ordered[0].tenant_id == DEFAULT_TENANT else None


class WorkItemStore:
    """Thin repository over the work_items table.

    Pass an explicit ``url`` for tests (a temp SQLite file); production resolves
    from settings (PostgreSQL). Tables are created on init for dev/test; real
    deployments manage schema via Alembic.

    Tenant scoping (#172): an unscoped store (the default) sees every row —
    exactly the pre-#172 behaviour. ``scoped(tenant)`` returns a view whose
    reads filter by ``tenant_id`` and whose writes stamp it; ``store_dep``
    hands routes a scoped view only when CFACTORY_MULTI_TENANT is on.
    """

    def __init__(self, url: str | None = None, *, create: bool = True) -> None:
        self._engine = make_engine(url)
        self._session = sessionmaker(self._engine, expire_on_commit=False)
        self._tenant: str | None = None  # None = unscoped (single-tenant mode)
        self._visible: Callable[[Reports], bool] | None = None  # None = every row
        if create:
            Base.metadata.create_all(self._engine)
            _ensure_tenant_column(self._engine)
            _ensure_reports_column(self._engine)
            _ensure_tenant_key_index(self._engine)

    @property
    def tenant(self) -> str | None:
        """The tenant this view is scoped to, None when unscoped."""
        return self._tenant

    def scoped(self, tenant: str) -> WorkItemStore:
        """A tenant-scoped view sharing this store's engine/session factory."""
        view = copy.copy(self)
        view._tenant = tenant
        return view

    def unscoped(self) -> WorkItemStore:
        """A view with no tenant filter, as the background poll loop uses (#521)."""
        view = copy.copy(self)
        view._tenant = None
        return view

    def restricted(self, visible: Callable[[Reports], bool]) -> WorkItemStore:
        """A view whose reads drop rows ``visible`` refuses (#636). Writes are not filtered."""
        view = copy.copy(self)
        view._visible = visible
        return view

    def allows(self, reports: Reports) -> bool:
        """Whether this view shows a row with these reports."""
        return self._visible is None or self._visible(reports)

    def _sees(self, row: WorkItemRow) -> bool:
        return self.allows(_reports_of(row))

    @contextmanager
    def _writing(self) -> Iterator[Session]:
        """A transaction that claims the writer before it reads, so it decides on
        the current row and no concurrent writer's report is lost."""
        with self._session.begin() as session:
            if self._engine.dialect.name == "sqlite":
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session

    def _locked_rows(self, session: Session) -> list[WorkItemRow]:
        # _select() is typed as a tuple Select; the rows are WorkItemRow.
        return cast("list[WorkItemRow]", session.scalars(self._select().with_for_update()).all())

    def _select(self) -> Select[tuple[WorkItemRow]]:
        """Base SELECT honouring the tenant scope (no filter when unscoped)."""
        stmt = select(WorkItemRow)
        if self._tenant is not None:
            stmt = stmt.where(WorkItemRow.tenant_id == self._tenant)
        return stmt

    def upsert_from_event(
        self, event: CompletionEvent, *, trusted: bool = True
    ) -> tuple[WorkItem, bool]:
        """Thread a completion event into its WorkItem.

        Idempotent by the envelope ``id`` (#471 cutover; see
        ``_already_recorded``): a duplicate delivery is a no-op — the existing
        item is returned with ``applied=False`` and the timeline is left
        untouched, so retried or relay-replayed deliveries don't double-count.
        A non-worker event without an ``id`` is logged as an ingest anomaly and
        recorded without id-dedup rather than collapsed onto the removed legacy
        key. Returns ``(work_item, applied)``.

        A late result from an older TFactory attempt (``_is_older_attempt``) is
        added to the timeline only, in time order: the slice stays and ``applied`` is False,
        so no card is moved.

        ``trusted=False`` (an event no factory key vouches for) records its writer
        without a repository, plus :data:`UNAUTHENTICATED_WRITER`.
        """
        # Two writers (poll loop + event ingest) can both miss the row and race
        # to INSERT the same key. On the resulting IntegrityError, retry once —
        # the row now exists, so the second pass takes the update path.
        for attempt in range(2):
            try:
                with self._writing() as session:
                    row = self._get_row(session, event.correlation_key, for_update=True)
                    if row is not None and _already_recorded(row.timeline, event):
                        return row.to_model(), False

                    if row is None:
                        row = WorkItemRow(
                            correlation_key=event.correlation_key,
                            timeline=[],
                            tenant_id=self._tenant or DEFAULT_TENANT,
                            repo_reports={},
                        )
                        session.add(row)

                    writer = writer_id(event.service.value, event.task_id)
                    _record(row, writer, event.repo if trusted else None)
                    if not trusted:
                        _record(row, UNAUTHENTICATED_WRITER)

                    if _is_older_attempt(row.timeline, event):
                        # In time order: readers take the last entry as the newest.
                        entries = list(row.timeline)
                        at = next(
                            i
                            for i, entry in enumerate(entries)
                            if _event_time(CompletionEvent(**entry)) > _event_time(event)
                        )
                        entries.insert(at, event.model_dump(mode="json"))
                        row.timeline = entries
                        logger.warning(
                            "late TFactory result %r for %r kept in the timeline only",
                            event.id,
                            event.correlation_key,
                        )
                        # No slice changed: keep the stall clock (#105).
                        flag_modified(row, "updated_at")
                        session.flush()
                        return row.to_model(), False

                    prev = getattr(row, event.service.value) or {}
                    if _is_worker_progress_event(event):
                        # A heartbeat is a high-frequency STREAM: it updates the
                        # rolling series only and appends NO timeline entry, so it
                        # returns early before the shared slice/timeline write.
                        setattr(row, event.service.value, _apply_worker_progress(prev, event))
                        row.updated_at = _now()
                        session.flush()
                        return row.to_model(), True

                    if _is_worker_event(event):
                        slice_dict = _apply_worker(prev, event)
                    else:
                        slice_dict = _apply_terminal_or_scalar(prev, event)
                    slice_dict = _attach_access_verification(slice_dict, event)
                    if event.service == Service.TFACTORY and slice_dict["task_id"] == event.task_id:
                        known = prev.get("extra") if prev.get("task_id") == event.task_id else None
                        project = event.project_id or (known or {}).get("project_id")
                        if project:
                            extra = slice_dict.get("extra") or {}
                            slice_dict["extra"] = {**extra, "project_id": project}
                    setattr(row, event.service.value, slice_dict)

                    # Reassign (not .append) so SQLAlchemy detects the JSON column change.
                    row.timeline = [
                        *(row.timeline or []),
                        _entry(event),
                    ]
                    row.updated_at = _now()
                    session.flush()
                    return row.to_model(), True
            except IntegrityError:
                if attempt == 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def apply_latest(self, item: WorkItem, apply: Callable[[WorkItem], object]) -> WorkItem:
        """Run ``apply`` (the card write) until the state it used is still stored.

        Two deliveries can commit in one order and write the card in the other,
        so each one reads the item again after its own write. Returns the newest
        item read (TFactory#1718).
        """
        for _ in range(_APPLY_ROUNDS):
            apply(item)
            latest = self.get(item.correlation_key)
            if latest is None or _card_input(latest) == _card_input(item):
                break
            item = latest
        else:
            logger.warning("card write gave up following a fast-changing work item")
        return item

    def upsert_snapshot(
        self,
        correlation_key: str,
        service: Service,
        state: ServiceState,
        *,
        title: str | None = None,
        newest: bool = False,
    ) -> WorkItem:
        """Update a service slice from a polled snapshot (no timeline entry).

        Used by the REST adapters (#7-#9), which reflect current upstream state
        rather than discrete events.
        """
        # Same INSERT race as upsert_from_event — retry once on collision.
        for attempt in range(2):
            try:
                with self._writing() as session:
                    row = self._upstream_target(
                        session, correlation_key, service, state.task_id, for_update=True
                    )
                    new_slice = state.model_dump()
                    existing = (getattr(row, service.value) if row is not None else None) or {}
                    # A polled snapshot is built from the upstream's LIST row: it
                    # knows task_id/status/phase/repo and nothing else. Token
                    # accounting only ever arrives on the completion-event path, so
                    # every poll carries usage=None, workers={}, rollups={}. Writing
                    # the slice wholesale therefore erased real usage within one
                    # 3-second poll of it landing — which is why Mission Control's
                    # cost widgets read empty on a busy cluster (#257).
                    #
                    # Same last-known-good rule the event path already applies when
                    # an event omits usage (_apply_terminal_or_scalar): a producer
                    # that cannot know a value must never be able to blank it.
                    for field in _POLL_BLIND_FIELDS:
                        if not new_slice.get(field) and existing.get(field):
                            new_slice[field] = existing[field]
                    if service == Service.AIFACTORY and existing.get("task_id") == new_slice.get(
                        "task_id"
                    ):
                        # Polls own these fields; keep this task's event metadata.
                        extra = existing.get("extra") or {}
                        new_slice["extra"] = {
                            **{
                                k: v
                                for k, v in extra.items()
                                if k not in ("reviewReason", "question", "project_slug")
                            },
                            **new_slice["extra"],
                        }
                    # #716: TFactory's list leaves out gates its event applies, so
                    # a poll never turns the same task's failed verify back to done.
                    # A re-run passes through a running status, or sends an event.
                    _hold_failed_verify(service, existing, new_slice)
                    # A TFactory poll owns only the project (#672): a changed one must
                    # reach the row without dropping what events put beside it.
                    project_changed = False
                    if service == Service.TFACTORY and all(
                        existing.get(k) == new_slice.get(k) for k in ("task_id", "status", "phase")
                    ):
                        kept = dict(existing.get("extra") or {})
                        old_project = kept.pop("project_id", None)
                        new_slice["extra"] = {**kept, **new_slice["extra"]}
                        project_changed = old_project != new_slice["extra"].get("project_id")
                    # A poll that re-reports the SAME status/phase must NOT reset
                    # the liveness clock (#105). updated_at (onupdate=_now) drives
                    # the stall age, so re-stamping it on every no-op poll makes a
                    # hung stage (e.g. gen_functional_initial_started for hours)
                    # look perpetually fresh and never trip `stalled` — the
                    # cockpit then shows a dead task as "running" indefinitely.
                    # Skip the write entirely when nothing material changed so
                    # updated_at keeps the timestamp of the last REAL transition.
                    title_needed = bool(title) and not (row.title if row is not None else None)
                    unchanged = (
                        row is not None
                        and not title_needed
                        # A replacement TFactory task restarts the stall clock (#672).
                        and (
                            service != Service.TFACTORY
                            or existing.get("task_id") == new_slice.get("task_id")
                        )
                        and existing.get("status") == new_slice.get("status")
                        and existing.get("phase") == new_slice.get("phase")
                        and (existing.get("usage") or None) == (new_slice.get("usage") or None)
                        and (
                            service != Service.AIFACTORY
                            or (existing.get("extra") or {}) == (new_slice.get("extra") or {})
                        )
                    )
                    # A dead task never takes a row back from a different task
                    # that already finished there (a completed re-run, #479).
                    # `newest` (#484): the poll found this task is the newest on the
                    # key, so a later stalled re-run does take the row back.
                    superseded = (
                        not newest
                        and is_done(existing.get("status"))
                        and existing.get("task_id") != new_slice.get("task_id")
                        and is_dead_stage(new_slice.get("status"))
                    )
                    if row is None:
                        row = WorkItemRow(
                            correlation_key=correlation_key,
                            timeline=[],
                            tenant_id=self._tenant or DEFAULT_TENANT,
                            repo_reports={},
                        )
                        session.add(row)
                    _record(row, writer_id(service.value, state.task_id), state.repo)
                    if (
                        unchanged and not project_changed
                    ) or superseded:  # never true for a new row
                        return row.to_model()
                    setattr(row, service.value, new_slice)
                    if title and not row.title:
                        row.title = title
                    if unchanged:  # only the project: keep the stall clock (#105)
                        flag_modified(row, "updated_at")
                    else:
                        row.updated_at = _now()
                    session.flush()
                    return row.to_model()
            except IntegrityError:
                if attempt == 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def reconcile_snapshot(self, service: Service, live_task_ids: set[str]) -> int:
        """Clear stale non-terminal stages for ``service`` after a successful poll.

        When an upstream no longer reports a task that the store still holds as
        *non-terminal* (running/queued/in-review), its agent is gone — keeping the
        old "in_progress" makes the cockpit show ghosts. We blank that stage so the
        work item reflects reality (and drops off if it becomes empty). Terminal
        stages (done/failed) are preserved — completed history must persist, and
        completion-event-sourced items aren't in the poll list. Returns the number
        of stages cleared. Call ONLY after a successful fetch (never on error, or a
        transient outage would wipe live state)."""
        cleared = 0
        with self._writing() as session:
            for row in self._locked_rows(session):
                data = getattr(row, service.value) or {}
                status = data.get("status")
                task_id = data.get("task_id")
                if not status or _is_terminal(status) or is_dead_stage(status):
                    continue  # idle, completed/failed, or stalled (#479) — leave it
                if task_id is not None and task_id not in live_task_ids:
                    setattr(row, service.value, ServiceState().model_dump())
                    row.updated_at = _now()
                    cleared += 1
        return cleared

    def prune_dead(
        self, *, now: datetime | None = None, max_age_seconds: float | None = None
    ) -> int:
        """Delete work items whose current stage is dead (stalled/stuck) and that
        have not changed for ``max_age_seconds`` (24 h by default).

        Until then the row stays, so the board, the plan DAG and needs-you show the
        stall (#479). A row whose current stage is running is never touched here,
        however old (#480): liveness flags it instead. Returns rows deleted.

        shortcut: if the upstream still lists the dead task, the next poll
        re-creates the row with a fresh clock, so it reappears for another limit;
        upgrade by remembering pruned task ids if that proves noisy.
        """
        now = now or _now()
        limit = stalled_prune_seconds() if max_age_seconds is None else max_age_seconds
        deleted = 0
        with self._writing() as session:
            for row in self._locked_rows(session):
                frontier = next(
                    (
                        data
                        for svc in reversed(_PIPELINE_ORDER)
                        if (data := getattr(row, svc) or {}).get("status")
                    ),
                    None,
                )
                updated = as_utc(row.updated_at)
                if frontier is None or not is_dead_stage(frontier["status"]) or updated is None:
                    continue
                if (now - updated).total_seconds() > limit:
                    logger.info(
                        "[cfactory] removed stalled work item key=%s task_id=%s",
                        sanitize_log(row.correlation_key),
                        sanitize_log(str(frontier.get("task_id"))),
                    )
                    session.delete(row)
                    deleted += 1
        return deleted

    def prune_duplicate_stages(self, service: Service, task_id_to_key: dict[str, str]) -> int:
        """Drop a service's stage from a work item when that task is now reported
        under a DIFFERENT correlation_key — i.e. the upstream re-keyed it.

        An early poll can key a task by a fallback id (e.g. ``af-<spec>``) before
        its real GitHub-issue key is exposed; once the issue appears the task is
        re-keyed, leaving an orphaned duplicate card frozen at its last (often
        terminal, e.g. ``failed``) stage that ``reconcile_snapshot`` deliberately
        preserves. This removes that orphan: clear the stale stage, and delete the
        row entirely if no stage data remains. Returns rows affected. Call only
        after a successful poll (``task_id_to_key`` from the same fetch)."""
        affected = 0
        with self._writing() as session:
            for row in self._locked_rows(session):
                data = getattr(row, service.value) or {}
                tid = data.get("task_id")
                if tid is None:
                    continue
                canon = task_id_to_key.get(tid)
                if canon is not None and canon != row.correlation_key:
                    setattr(row, service.value, ServiceState().model_dump())
                    row.updated_at = _now()
                    affected += 1
                    if not _row_has_stage_data(row):
                        session.delete(row)
        return affected

    def get(self, correlation_key: str) -> WorkItem | None:
        with self._session() as session:
            row = self._get_row(session, correlation_key)
            return row.to_model() if row and self._sees(row) else None

    def list(self) -> list[WorkItem]:
        with self._session() as session:
            rows = session.scalars(self._select().order_by(WorkItemRow.updated_at.desc()))
            return [r.to_model() for r in rows if self._sees(r)]

    def version(self, correlation_key: str) -> RowVersion | None:
        """``(created_at, updated_at, reports)`` of the row, None when absent or hidden."""
        with self._session() as session:
            row = self._get_row(session, correlation_key)
            return _version_of(row) if row and self._sees(row) else None

    def reports(self, keys: Iterable[str]) -> dict[str, Reports]:
        """Who wrote each of ``keys``; absent and hidden rows are left out."""
        return {k: _reports_of(r) for k, r in self._picked(keys).items() if self._sees(r)}

    def listed(self, tasks: Iterable[tuple[str, Service, str]]) -> set[tuple[str, Service, str]]:
        """Those ``(key, service, task_id)`` upstream tasks that are this view's (#710)."""
        tasks = list(tasks)
        stmt = select(WorkItemRow).where(WorkItemRow.correlation_key.in_([k for k, _, _ in tasks]))
        with self._session() as session:
            rows = cast("list[WorkItemRow]", session.scalars(stmt).all())
        mine = set()
        for key, service, task_id in tasks:
            of_key = [r for r in rows if r.correlation_key == key]
            row = _upstream_row(of_key, service, task_id)
            if row is not None and self._tenant in (None, row.tenant_id):
                mine.add((key, service, task_id))
        return mine

    def current_task(self, key: str, service: Service, task_id: str) -> str | None:
        """The task id on the row a poll of ``task_id`` would write (#710)."""
        with self._session() as session:
            row = self._upstream_target(session, key, service, task_id)
            return (getattr(row, service.value) or {}).get("task_id") if row else None

    def default_takes(self, key: str, service: Service, task_id: str | None) -> bool:
        """Whether an event that names no tenant may still be written for ``default``
        (#710). The tenant whose row already shows the task has it; for a task no
        row shows, whoever held the key first."""
        stmt = select(WorkItemRow).where(WorkItemRow.correlation_key == key)
        with self._session() as session:
            rows = cast("list[WorkItemRow]", session.scalars(stmt.order_by(WorkItemRow.id)).all())
        showing = {
            r.tenant_id
            for r in rows
            if task_id is not None and (getattr(r, service.value) or {}).get("task_id") == task_id
        }
        if showing:
            return DEFAULT_TENANT in showing
        return not rows or rows[0].tenant_id == DEFAULT_TENANT

    def _picked(self, keys: Iterable[str]) -> dict[str, WorkItemRow]:
        """One row per key, the one :meth:`_get_row` returns (unscoped: the oldest)."""
        stmt = self._select().where(WorkItemRow.correlation_key.in_(list(keys)))
        with self._session() as session:
            rows = cast("list[WorkItemRow]", session.scalars(stmt.order_by(WorkItemRow.id)).all())
        picked: dict[str, WorkItemRow] = {}
        for row in rows:
            picked.setdefault(row.correlation_key, row)
        return picked

    def holding(self, keys: Iterable[str], task_ids: Iterable[str] | None) -> dict[str, WorkItem]:
        """The visible rows under ``keys``, or whose slices or events name one of
        ``task_ids`` (#748), by key. ``None`` reads every row.

        The text match only narrows the read: the caller decides what a row says.
        """
        stmt = self._select()
        if task_ids is not None:
            columns = (*(getattr(WorkItemRow, s.value) for s in Service), WorkItemRow.timeline)
            named = [
                column.cast(String).contains(json.dumps(task_id), autoescape=True)
                for task_id in task_ids
                for column in columns
            ]
            stmt = stmt.where(or_(WorkItemRow.correlation_key.in_(list(keys)), *named))
        with self._session() as session:
            rows = cast("list[WorkItemRow]", session.scalars(stmt.order_by(WorkItemRow.id)).all())
        picked: dict[str, WorkItemRow] = {}
        for row in rows:
            picked.setdefault(row.correlation_key, row)  # as :meth:`_picked`
        return {key: row.to_model() for key, row in picked.items() if self._sees(row)}

    def record_writers(self, items: Iterable[AdapterItem]) -> dict[tuple[str, str], datetime]:
        """Record every listed task on its existing row, owner or not: one locked
        transaction per key. Returns, per ``(key, writer)``, the ``created_at`` of
        the row that took it (#710: the task's own tenant's)."""
        by_key: dict[str, list[AdapterItem]] = {}
        for item in items:
            by_key.setdefault(item.correlation_key, []).append(item)
        created: dict[tuple[str, str], datetime] = {}
        for key, group in by_key.items():
            with self._writing() as session:
                for item in group:
                    row = self._upstream_target(
                        session, key, item.service, item.task_id, for_update=True
                    )
                    if row is not None:
                        writer = writer_id(item.service.value, item.task_id)
                        _record(row, writer, item.repo)
                        created[key, writer] = row.created_at
        return created

    def distrust_all(self, writer: str) -> int:
        """Record ``writer`` with no repository on every row (rollback recovery):
        those rows stay admin-only for good. Returns the number of rows."""
        with self._writing() as session:
            rows = self._locked_rows(session)
            for row in rows:
                _record(row, writer)
            return len(rows)

    def retenant(
        self,
        tenant: str,
        keys: Iterable[str],
        from_tenant: str = DEFAULT_TENANT,
        *,
        dry_run: bool = False,
    ) -> int:
        """Move rows owned by ``from_tenant`` to ``tenant`` (#521); others are skipped.

        Unscoped store only. Run before binding an org key to a tenant, so its
        existing items follow it. A key ``tenant`` already has is skipped.
        """
        if self._tenant is not None:
            raise ValueError("retenant needs the unscoped store")
        moved = 0
        with self._writing() as session:
            for key in keys:
                row = self.scoped(from_tenant)._get_row(session, key, for_update=True)
                taken = tenant != from_tenant and self.scoped(tenant)._get_row(session, key)
                if row is not None and not taken:
                    if not dry_run:
                        row.tenant_id = tenant
                        # Its reports were never matched against this tenant's repositories.
                        _record(row, _RETENANT_WRITER)
                    moved += 1
        return moved

    def delete(self, correlation_key: str, expected: RowVersion | None = None) -> bool:
        """Remove a work item entirely from the cockpit store.

        Returns True if a row was deleted, False if none matched. Backs the HITL
        ``delete_task`` ("Remove") action so a finished/failed task can be cleared
        from the board. The upstream-factory delete is best-effort and separate:
        an orphaned card whose upstream task is already gone (e.g. a planner that
        failed before the task ever materialized) must still be removable here.

        With ``expected`` (from :meth:`version`), a row changed or replaced since
        then survives.
        """
        with self._writing() as session:
            row = self._get_row(session, correlation_key, for_update=True)
            if row is None or (expected is not None and _version_of(row) != expected):
                return False
            session.delete(row)
            return True

    def _upstream_target(
        self,
        session: Session,
        key: str,
        service: Service,
        task_id: str | None,
        *,
        for_update: bool = False,
    ) -> WorkItemRow | None:
        """The row an upstream list result belongs to. With multi-tenant on, the
        poll and refresh (unscoped) never fall through to whichever row is oldest."""
        if self._tenant is not None or not get_settings().multi_tenant:
            return self._get_row(session, key, for_update=for_update)
        query = self._select().where(WorkItemRow.correlation_key == key)
        if for_update:
            query = query.with_for_update()
        rows = cast("list[WorkItemRow]", session.scalars(query).all())
        return _upstream_row(rows, service, task_id)

    def _get_row(
        self, session: Session, correlation_key: str, *, for_update: bool = False
    ) -> WorkItemRow | None:
        query = self._select().where(WorkItemRow.correlation_key == correlation_key)
        query = query.order_by(WorkItemRow.id)  # unscoped: the oldest (#710)
        if for_update:
            query = query.with_for_update()
        return session.scalars(query).first()


@cache
def get_store() -> WorkItemStore:
    """Cached default store, built from settings (lazy)."""
    return WorkItemStore(get_settings().database_url)


def reset_store() -> None:
    """Drop the cached store (tests)."""
    get_store.cache_clear()
