"""Card -> factory intake, explicit stage actions, and PARR status write-back.

Two halves of one loop (RFC-0019 §3.2):

**Out.** Promoting a card to ``ready`` *with a tier* makes it a first-class
intake source alongside a labelled GitHub issue (RFC-0011). The dispatch reuses
the cockpit's existing confirmed-write path verbatim — a
:class:`~cfactory.actions.PreparedAction` executed by
:func:`~cfactory.actions.execute_action` — so it inherits the SSRF endpoint
guard, the upstream bearer token, and the never-raises contract. Tier routing is
RFC-0011 §3: ``low``/``medium`` take the skip-planning fast path straight into an
AIFactory build; ``hard`` routes through PFactory planning first.

**Back.** The card's ``correlation_key`` is set from the dispatch response, which
joins it to the work item. From then on the SAME completion-event stream that
threads the work-item timeline also writes the card's status, so the board is
the live view rather than a stale copy.

Explicit stage actions (RFC-0020 §3.7)
--------------------------------------
Tier routing decides where an *implicit* promotion goes. A human on the board can
instead say plan / code / test outright, or ``run`` the whole sequence — which
means an explicit action may send a ``low`` card to PFactory or a ``hard`` card
straight to a build. That override is deliberate; the tier still supplies the
PAYLOAD (planning depth, the ``factory:<tier>`` label AIFactory's classifier
reads), which is why a card with no tier is refused rather than guessed at.

Idempotency moved, and had to. It used to be "``correlation_key`` non-NULL means
already in the factory", but planning SETS that key, so under the old rule every
stage after the first no-oped and a sequence was impossible. The key now means
"the key this card's work is threaded on — reuse it", and the narrower question
("has THIS stage run?") is answered by the per-stage dispatch record in
``cards.stage_runs``. The write-once property is kept: the key is set exactly
once, and a later stage reuses it rather than re-pointing it.

A dispatch that fails moves the card to ``blocked`` with the reason recorded —
never left sitting in ``ready`` as though it had been dispatched, never a 500.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from http import HTTPStatus
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx
from factory_common.logsafe import sanitize_log
from sqlalchemy.orm import Session

from . import card_scope
from .actions import (
    PF_SESSION,
    PF_SESSION_CONTRACT,
    PF_SESSION_DISCARD,
    PF_SESSION_PROCESS,
    RECOVER_ENDPOINT,
    STOP_TASK_ENDPOINT,
    PreparedAction,
    execute_action,
    task_ref,
)
from .adapters.base import AdapterItem
from .cards import Card, CardStore
from .config import Settings, get_settings
from .git_config import GitTarget, clone_url, owns_project, qualify_repo
from .github_sync import DescriptionNotSavedError
from .models import CompletionEvent, Service, ServiceState, Stage, WorkItem
from .status_taxonomy import TESTS_REJECTED, is_done, is_failure_or_stuck, is_terminal

logger = logging.getLogger(__name__)
_MAX_KEY_LEN = 128  # work_items.correlation_key column width


class InvestigationCardError(ValueError):
    reason = "investigation_card"


# The three intake doors. plan/code are verified against the fleet's own driver
# docs (Factory docs/benchmarks/pipeline-driver-design.md, "Intake: three
# doors"): ``from-issue`` accepts a pre-fetched ``payload`` so no GitHub issue is
# needed — which is exactly a card — while ``from-plan`` is not usable here, it
# takes a signed contract a planning card does not have.
#
# The test door is TFactory's generic spec-ingestion route, read from the
# TFactory source at ``apps/web-server/server/routes/specs.py`` ("the portal 'New
# test from spec' door"): it takes ``{project_id, spec_id, spec_text}``, creates a
# verification task WITHOUT an AIFactory branch, and returns ``{"task_id": ...}``.
# It is the only TFactory door a card can use — ``/api/tfactory/tasks`` is
# read-only and ``/api/handback/aifactory-complete`` is AIFactory's re-test hook.
AIFACTORY_INTAKE_ENDPOINT = "/api/tasks/from-issue"
PFACTORY_INTAKE_ENDPOINT = "/api/plan/sessions/ingest-text"
TFACTORY_INTAKE_ENDPOINT = "/api/specs/ingest"

# RFC-0011 §3 (normative): `hard` is the only tier that gets PFactory's full
# decomposition; low/medium skip planning.
_PLANNING_TIERS = {"hard"}

# Work-item stage slices in pipeline order, furthest-along first — the same
# ordering ``actions._review_target`` uses to find the stage actually in flight.
_STAGE_ORDER = ("tfactory", "aifactory", "pfactory")

# ── Stage actions ──────────────────────────────────────────────────────────────

# The sequence ``run`` walks, and which service owns each stage. ``Stage`` is
# reused from cfactory.models rather than redeclared — it is already the fleet's
# plan/code/test vocabulary.
SEQUENCE: tuple[Stage, ...] = (Stage.PLAN, Stage.CODE, Stage.TEST)
STAGE_SERVICE: dict[Stage, Service] = {
    Stage.PLAN: Service.PFACTORY,
    Stage.CODE: Service.AIFACTORY,
    Stage.TEST: Service.TFACTORY,
}
# The same mapping read the other way, for turning a service name back into the
# stage it owns — which is what a completion event carries.
STAGE_FOR_SERVICE: dict[str, Stage] = {svc.value: stage for stage, svc in STAGE_SERVICE.items()}

# States a per-stage dispatch record can hold. ``queued`` is a stage a sequence
# has committed to but not yet sent; ``dispatched`` is in flight upstream;
# ``done``/``failed`` are terminal and settled from the work-item timeline.
QUEUED, DISPATCHED, DONE, FAILED = "queued", "dispatched", "done", "failed"
# Stages that still owe this card work. While any of these remain the card is
# NOT done, whatever an individual finished stage says (see card_status_for).
_PENDING = (QUEUED, DISPATCHED)
# A stop a caller asked for (#584): ``stopping`` is reserved and relayed but not
# confirmed, ``stopped`` is final for that attempt. Neither owes work, and neither
# may be overwritten by a late dispatch or completion (see :func:`_merge_run`).
STOPPING, STOPPED = "stopping", "stopped"
_STOP_STATES = (STOPPING, STOPPED)
_HISTORY_MAX = 5  # earlier attempts kept per stage
# A stop relay is not repeated within this window. It must exceed
# ``execute_action``'s 10 s timeout, so a retry cannot overlap a relay in flight.
_STOP_RELAY_GRACE_S = 15
# A reserved relay is only SENT this soon after its reservation, so that even a
# slow request has ended (10 s timeout) before the grace period lets a new
# attempt start. A worker that was paused longer sends nothing; the caller retries.
_STOP_RELAY_SEND_WINDOW_S = 5
# AIFactory answers 404 "Task is not running" only once the task has ended, so
# that is a confirmed stop. TFactory also answers 404 while its ingest planner is
# still running, so there it proves nothing and the entry stays ``stopping``.
_NOT_RUNNING_MEANS_STOPPED = {Service.AIFACTORY.value}
# #696: without a report from the factory, a person may only mark a TFactory run
# ended: TFactory refuses a second ingest while the first is alive, so no two runs
# of one stage can result. After a 404 at once, after silence only this long after
# the first stop request.
_MARK_ENDED_AFTER_S = 15 * 60


@dataclass(frozen=True)
class StageRefusal:
    """A stage action that must NOT be dispatched, and why.

    ``code`` is machine-readable (the REST route puts it on a 409, MCP returns
    it in the error payload); ``message`` is the sentence a human reads.
    """

    code: str
    message: str


def parse_stage(value: str) -> Stage | None:
    """The :class:`Stage` named by ``value``, or None if it is not a stage."""
    try:
        return Stage(value)
    except ValueError:
        return None


def _brief(card: Card) -> str:
    """The card rendered as the markdown body all three intake doors accept.

    Carries the card's DESCRIPTION, not just its acceptance criteria (#434).
    This used to be title plus criteria and nothing else, which meant every
    producer -- planner, coder and verifier alike -- worked from the criteria
    alone and never saw the body.

    Measured on FCT-4: a 2004-byte card describing a Goal, What to build (naming
    the exact functions to export), Acceptance Criteria and Out of scope reached
    the coder as 1000 bytes of acceptance criteria. AIFactory#1421 recorded the
    result as the coder "paraphrasing an enumerated API" -- 0/4 names at low
    tier, 1/4 at medium. It was not paraphrasing. It was never told, and a
    better model simply guessed better names from the same criteria.

    Nothing caught it because acceptance criteria are the part a reviewer
    checks, and they survived. A build that satisfies every criterion while
    ignoring the design reads as correct everywhere -- including in its own test
    suite, which the coder also writes.
    """
    lines: list[str] = []
    body = (card.description or "").strip()
    # The description usually opens with its own `# Title` (it is the issue body),
    # and AIFactory's from-issue prepends the title again on top of whatever it
    # receives. Emitting a heading here as well is how the title arrived three
    # times over. Add one only when the body carries none of its own.
    # An empty body does not start with "#" either, so a card with no
    # description still gets its title here -- this branch is what guarantees a
    # brief is never empty, and a build never dispatches with no instructions.
    if not body.startswith("#"):
        lines.append(f"# {card.title}")
        if body:
            lines.append("")
    if body:
        lines.append(body)

    # Appended, never substituted -- but not duplicated either. The description
    # is the issue body, and the tracked criteria were parsed out of its own
    # "Acceptance Criteria" section, so re-appending them emits the same list
    # twice. Two AC lists in one prompt is worse than either alone: a reader
    # (human or model) has to decide which governs, and if they ever diverge it
    # is silent.
    has_own_acs = re.search(r"^#{1,6}\s*acceptance\s+criteria\b", body, re.I | re.M)
    if card.acceptance_criteria and not has_own_acs:
        if lines:
            lines.append("")
        lines += ["## Acceptance Criteria", ""]
        lines += [f"- {ac}" for ac in card.acceptance_criteria]

    return "\n".join(lines)


def default_stage(card: Card) -> Stage:
    """The stage tier routing would pick for this card (RFC-0011 §3).

    ``hard`` plans first; everything else builds directly. An explicit stage
    action may override this — :func:`stage_warnings` says when it did.
    """
    return Stage.PLAN if card.tier in _PLANNING_TIERS else Stage.CODE


def repo_ref(store: CardStore, settings: Settings, card: Card) -> str | None:
    """The provider-qualified repo reference this card's work targets (§3.5).

    Resolved through the SAME per-card target ``aifactory_project_id`` uses, so
    the host a card is dispatched against is the host its own repository is on —
    never a tenant-wide assumption, and never the receiving service's environment
    default. That last part is the bug this phase exists to fix: PFactory,
    AIFactory and TFactory each chose a git host from their own config, so a
    GitLab tenant's run reconnoitred github.com and opened a GitHub PR.

    ``None`` when the tenant has configured no project. The downstream services
    then behave exactly as they did before this phase, which for a deployment
    that never filled the panel in is the only honest answer available.
    """
    target = store.git_target_for_card(card, settings)
    return qualify_repo(target.provider, target.project)


def _repository_refusal(card: Card, target: GitTarget) -> StageRefusal | None:
    """Refuse a stage whose repository is not the one the card's issue is in (#725)."""
    project, _, number = (card.issue_ref or "").rpartition("#")
    if not number or not project or owns_project(target, project):
        return None
    remedy = (
        f"register {project} in Settings > Git integration"
        if card.repository_id is None
        else "if you changed that repository's path, intake project or work-item project, "
        "set it back; otherwise it stays refused, as a card with an issue cannot be moved"
    )
    return StageRefusal(
        "issue_repository_not_registered",
        f"{card.card_key} is for {card.issue_ref}, but the card's repository is "
        f"{target.project}; {remedy}.",
    )


def card_clone_url(store: CardStore, settings: Settings, card: Card) -> str | None:
    """The clone URL for the repo this card's work targets (CFactory#438).

    Resolved through the SAME per-card target :func:`repo_ref` uses, so the host
    TFactory clones from is the card's own host rather than a tenant-wide guess.
    """
    target = store.git_target_for_card(card, settings)
    return clone_url(target.provider, target.base_url, target.project)


def aifactory_project_id(
    store: CardStore, settings: Settings, card: Card | None = None
) -> str | None:
    """The AIFactory project a dispatched card is BUILT in.

    RFC-0020 §3.3: it comes from THIS CARD's repository — the one it names, or the
    one its issue lives in, or the tenant's default — which is editable in the
    cockpit, falling back for one release to the ``CFACTORY_INTAKE_PROJECT_ID`` env
    var that used to be its only source (see :mod:`cfactory.git_config`). This is
    the ONE place the value is read, so "which project does my build land in?" has
    exactly one answer, and since phase 8 that answer can differ per card: two
    cards on one board may build into two different AIFactory projects because
    they are for two different repositories.
    """
    if card is None:
        return store.git_target(settings).aifactory_project_id
    return store.git_target_for_card(card, settings).aifactory_project_id


def prepare_stage(
    card: Card,
    stage: Stage,
    *,
    project_id: str | None,
    repo: str | None = None,
    git_url: str | None = None,
) -> PreparedAction | None:
    """Build the not-yet-executed intake write that sends ``card`` into ``stage``.

    Returns ``None`` only when the payload cannot be built because no intake
    project is configured — AIFactory's ``from-issue`` and TFactory's
    ``specs/ingest`` both require a ``project_id`` the card contract does not
    carry, so it comes from the tenant's git configuration
    (:func:`aifactory_project_id`). The caller turns that into a refusal
    (explicit action) or a blocked card (implicit promotion) rather than a silent
    no-op.

    ``repo`` is the provider-qualified reference from :func:`repo_ref`, and it is
    the ONLY thing RFC-0020 §3.5 adds to what goes out of here. It is sent on the
    existing ``repo`` field each door already has (TFactory's gained one in the
    same phase) rather than as a separate ``provider`` field, because two fields
    is two sources of truth and the one that got read would be whichever the
    receiving service happened to look at first. Omitted entirely when the tenant
    has configured no project, so an unconfigured deployment sends exactly the
    payload it sent before.
    """
    qualified = {"repo": repo} if repo else {}
    if stage is Stage.PLAN:
        return PreparedAction(
            kind="dispatch_card",
            correlation_key=card.card_key,
            target_service=Service.PFACTORY.value,
            method="POST",
            endpoint=PFACTORY_INTAKE_ENDPOINT,
            payload={
                "title": card.title,
                "category": "software",
                "channel": "cfactory",
                "process": True,  # plan it now; the approval stays with a person (#762)
                "text": _brief(card),
                **qualified,
            },
            rationale=(
                f"Plan {card.card_key!r} in PFactory — tier {card.tier!r} decides the "
                "decomposition depth (RFC-0011 §3); planning runs before any code."
            ),
        )
    if not project_id:
        return None
    if stage is Stage.TEST:
        return PreparedAction(
            kind="dispatch_card",
            correlation_key=card.card_key,
            target_service=Service.TFACTORY.value,
            method="POST",
            endpoint=TFACTORY_INTAKE_ENDPOINT,
            payload={
                "project_id": project_id,
                # TFactory keys the verification workspace on spec_id; the card's
                # own stable key is the natural one and is already a safe path
                # component ("FCT-42").
                "spec_id": card.card_key,
                "spec_text": _brief(card),
                # project_id is AIFactory's; TFactory keeps its own registry and
                # self-registers from the clone URL rather than 404ing (#438).
                **({"git_url": git_url} if git_url else {}),
                **qualified,
            },
            rationale=(
                f"Verify {card.card_key!r} in TFactory — the acceptance criteria on the "
                "card become the spec the verification lanes are generated from."
            ),
        )
    return PreparedAction(
        kind="dispatch_card",
        correlation_key=card.card_key,
        target_service=Service.AIFACTORY.value,
        method="POST",
        endpoint=AIFACTORY_INTAKE_ENDPOINT,
        payload={
            "project_id": project_id,
            "payload": {
                "title": card.title,
                "body": _brief(card),
                # The tier label AIFactory's classifier reads (RFC-0011 §2).
                "labels": [f"factory:{card.tier}"],
                # RFC-0001 correlation. AIFactory keys the completion event on
                # the ISSUE NUMBER and falls back to a synthetic `af-<spec_id>`
                # when it has none -- a key nothing else uses, so the usage block
                # lands on a THIRD work item and the cockpit's cost rollup reads
                # the two rows without it. Every card dispatched from the board
                # reported $0.00 for exactly this reason (#1418). The card knows
                # the number: it is the tail of `issue_ref`.
                **_issue_number_payload(card.issue_ref),
            },
            "auto_continue": True,
            **qualified,
        },
        rationale=(
            f"Build {card.card_key!r} in AIFactory — tier {card.tier!r} supplies the "
            "classifier label and the model picks (RFC-0011 §2)."
        ),
    )


def _issue_number_payload(issue_ref: str | None) -> dict[str, int]:
    """``{"number": N}`` from an ``owner/repo#123`` reference, or ``{}``.

    Returns a MAPPING rather than an int so the caller can splat it: a card with
    no issue (one created on the board rather than imported) sends no `number`
    key at all, which is what AIFactory's synthetic fallback is legitimately for.
    Passing an explicit ``None`` would look like a supplied-but-empty value.

    Mirrors :func:`cfactory.cards._issue_project`, which takes the other half of
    the same string. Parsed here rather than imported for the same reason it
    gives: the import would go the wrong way.
    """
    if not issue_ref or "#" not in issue_ref:
        return {}
    tail = issue_ref.rsplit("#", 1)[1].strip()
    return {"number": int(tail)} if tail.isdigit() else {}


# The coding agents a caller may name for the code stage (#676, AIFactory#2401).
AGENTS = ("claude", "codex", "antigravity")


def prepare_dispatch(
    card: Card, *, project_id: str | None, repo: str | None = None
) -> PreparedAction | None:
    """The tier-routed intake write for an implicitly promoted ready card."""
    return prepare_stage(card, default_stage(card), project_id=project_id, repo=repo)


# ── Preconditions ─────────────────────────────────────────────────────────────
#
# The rules, in the order they are checked. Every one is a REFUSAL: the card is
# left exactly as it was and the caller is told why, because dispatching into
# nothing and reporting success is the failure this exists to prevent.
#
# 1. ``no_tier``            — the card has no difficulty tier. The tier supplies
#                             the payload (decomposition depth, the
#                             ``factory:<tier>`` label), so there is nothing to
#                             send. Same rule the implicit path applies.
# 2. ``stage_already_running`` — that stage has a live dispatch. Refusing is what
#                             makes a double-press one dispatch, not two.
# 2b. ``stage_stopping``    — that stage has a stop in progress (#584); a new
#                             attempt would race the stop still being relayed.
# 3. ``no_build_to_verify`` — ``test`` on a card that has no ``correlation_key``
#                             or no COMPLETED code stage. There is no build to
#                             verify, so TFactory would generate lanes against
#                             nothing.
# 4. ``no_intake_project``  — ``code``/``test`` with no AIFactory project in the
#                             tenant's git config. Both doors require a
#                             project_id the card has not got.
#
# Deliberately NOT refusals — see :func:`stage_warnings`: coding a ``hard`` card
# with no plan (a skipped stage, warned about, still allowed), and any stage that
# overrides the tier's default destination (which is the point of the feature).


def _no_tier(card: Card) -> StageRefusal:
    """Rule 1, shared by the single-stage and the sequence entry points."""
    return StageRefusal(
        "no_tier",
        f"{card.card_key} has no difficulty tier, so there is no payload to build "
        "(the tier decides decomposition depth and the factory:<tier> label). "
        "Set a tier first.",
    )


def _stopping(card: Card, stage: Stage) -> StageRefusal:
    """Rule 2b, shared by the single-stage and the sequence entry points."""
    return StageRefusal(
        "stage_stopping",
        f"the {stage.value} stage of {card.card_key} is being stopped; wait for the "
        f"stop to be confirmed (and {_STOP_RELAY_GRACE_S} s after it) before starting "
        "it again.",
    )


def refuse_reason(card: Card, stage: Stage, *, project_id: str | None) -> StageRefusal | None:
    """The reason ``stage`` must not be dispatched for ``card``, or None."""
    if not card.tier:
        return _no_tier(card)
    if _stop_in_flight(_runs(card).get(stage.value, {})):
        return _stopping(card, stage)
    running = [s.value for s in SEQUENCE if stage_status(card, s) == DISPATCHED]
    if stage.value in running:
        return StageRefusal(
            "stage_already_running",
            f"the {stage.value} stage of {card.card_key} is already running upstream; "
            "wait for it to finish rather than starting a second one.",
        )
    if stage is Stage.TEST and (not card.correlation_key or stage_status(card, Stage.CODE) != DONE):
        return StageRefusal(
            "no_build_to_verify",
            f"{card.card_key} has no completed build to verify — run the code stage to "
            "completion first, otherwise TFactory would generate lanes against nothing.",
        )
    if stage is not Stage.PLAN and not project_id:
        return StageRefusal(
            "no_intake_project",
            f"no AIFactory project configured, so the {stage.value} stage has no target — "
            "set it in Settings > Git integration.",
        )
    return None


def stage_warnings(card: Card, stage: Stage) -> list[str]:
    """Things the caller should know about an ALLOWED stage action.

    Neither is a reason to refuse: overriding tier routing is the whole point of
    an explicit action, and coding without a plan is a legitimate (if lossy)
    choice a human is entitled to make. Both are surfaced so it is a choice
    rather than a surprise.
    """
    warnings = []
    if (
        stage is Stage.CODE
        and card.tier in _PLANNING_TIERS
        and stage_status(card, Stage.PLAN) != DONE
    ):
        warnings.append(
            f"plan_skipped: tier {card.tier!r} would normally be decomposed by PFactory "
            "first; building straight from the card skips that stage."
        )
    if stage is not default_stage(card) and stage is not Stage.TEST:
        warnings.append(
            f"tier_override: tier {card.tier!r} routes to {default_stage(card).value!r} by "
            f"default; this action sends it to {stage.value!r} instead."
        )
    return warnings


# ── The per-stage dispatch record ─────────────────────────────────────────────
#
# ``cards.stage_runs`` maps a stage name to
# ``{service, status, dispatched_at, ref, detail}`` plus, since #584, the attempt's
# identity: ``run_id`` (one per attempt), ``revision`` (1 for a new attempt, +1 on
# every change to it), ``upstream_id`` (the intake answer's ``task_id``),
# ``repository_id`` (the repository the card resolved to at dispatch),
# ``stop_relay_at`` and ``history`` (at most five earlier attempts, newest first).
# Entries written before #584 have none of these and still settle. It is the ONLY idempotency
# guard for a stage: read it through :func:`stage_status` and nothing else, so
# there is one place that decides whether a stage may be sent.


def _runs(card: Card) -> dict[str, dict[str, Any]]:
    """The card's dispatch records, copied so callers cannot mutate the row."""
    return {k: dict(v) for k, v in (card.stage_runs or {}).items() if isinstance(v, dict)}


def stage_status(card: Card, stage: Stage) -> str | None:
    """This stage's recorded state (queued/dispatched/done/failed/stopping/stopped),
    or None."""
    return _runs(card).get(stage.value, {}).get("status")


def pending_stages(card: Card) -> list[str]:
    """Stages this card still owes: queued, or in flight upstream.

    While any remain the card is not finished, however green an individual
    completed stage looks — see :func:`card_status_for`.
    """
    return [s.value for s in SEQUENCE if stage_status(card, s) in _PENDING]


def _relay_due(entry: dict[str, Any], now: datetime) -> bool:
    """Whether a ``stopping`` entry's last relay is old enough to send another."""
    try:
        last = datetime.fromisoformat(str(entry.get("stop_relay_at")))
    except ValueError:
        return True
    return (now - last).total_seconds() >= _STOP_RELAY_GRACE_S


def _send_window_over(stamp: object) -> bool:
    """Whether a send reserved at ``stamp`` is too old to start now (#584, #673)."""
    spare = _STOP_RELAY_GRACE_S - _STOP_RELAY_SEND_WINDOW_S
    return _relay_due({"stop_relay_at": stamp}, datetime.now(UTC) + timedelta(seconds=spare))


def _sending(entry: dict[str, Any]) -> bool:
    """Whether a claimed send of this queued entry may still be on its way (#673)."""
    if entry.get("status") != QUEUED:
        return False
    return not _relay_due({"stop_relay_at": entry.get("claimed_at")}, datetime.now(UTC))


def _being_sent(card: Card, stage: Stage) -> StageRefusal:
    """Another caller holds the claim on this stage's send (#673)."""
    return StageRefusal(
        "stage_already_running",
        f"the {stage.value} stage of {card.card_key} is being sent or has just changed; "
        f"wait {_STOP_RELAY_GRACE_S} s, read the card again and try again.",
    )


def _stop_in_flight(entry: dict[str, Any]) -> bool:
    """Whether a stop relay for this entry may still be on its way upstream.

    True while ``stopping``, and for the grace period after the last relay was
    reserved even once ``stopped``: a completion event can settle the entry
    before the relay is sent, and a new attempt that reused the upstream task id
    would then be the one the relay stops. No new attempt starts meanwhile.
    """
    status = entry.get("status")
    return status == STOPPING or (status == STOPPED and not _relay_due(entry, datetime.now(UTC)))


def _merge_run(stored: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any] | None:
    """One entry after ``fields`` is applied, or None when the stop guard drops it.

    A different ``run_id`` is a new attempt: the stored attempt moves to
    ``history`` and the revision restarts at 1. The same attempt gets
    ``revision + 1``. A ``stopping``/``stopped`` entry only yields to a write that
    itself sets a stop state, or to a new attempt once no stop relay can still be
    in flight (:func:`_stop_in_flight`).
    """
    new_attempt = "run_id" in fields and fields["run_id"] != stored.get("run_id")
    if new_attempt and (_stop_in_flight(stored) or _sending(stored)):
        return None
    if (
        stored.get("status") in _STOP_STATES
        and not new_attempt
        and fields.get("status") not in _STOP_STATES
    ):
        return None
    if not new_attempt:
        merged = {**stored, **fields}
        # #700: whatever writes the detail (a result, a stop, a mark, a refusal).
        if merged.get("reran") and "detail" in fields:
            merged["detail"] = _noted(merged, fields["detail"])
        if stored.get("run_id"):
            merged["revision"] = int(stored.get("revision") or 0) + 1
        return merged
    history = [h for h in stored.get("history") or [] if isinstance(h, dict)]
    if stored.get("run_id"):
        left = ("history", "revising")  # #723: a hold ends with its attempt
        history.insert(0, {k: v for k, v in stored.items() if k not in left})
    return {**fields, "revision": 1, "history": history[:_HISTORY_MAX]}


def _entry(runs: dict[str, Any], name: str) -> dict[str, Any]:
    """The stored record of one stage, or ``{}`` when it is missing or malformed."""
    value = runs.get(name)
    return value if isinstance(value, dict) else {}


def _answered(runs: dict[str, Any]) -> dict[str, Any]:
    """``runs`` as the status mappings read it: a press with no answer counts for
    nothing, so the attempt before it still stands (#713)."""
    read = dict(runs)
    for name, entry in runs.items():
        if isinstance(entry, dict) and entry.get("status") == QUEUED and entry.get("pressed"):
            past = [h for h in entry.get("history") or [] if isinstance(h, dict)]
            read[name] = {**past[0], "history": past[1:]} if past else {}
    return read


def _write_runs(
    store: CardStore,
    card: Card,
    updates: dict[str, dict[str, Any]],
    *,
    all_or_nothing: bool = False,
    applied_names: list[str] | None = None,
    **card_fields: Any,
) -> Card:
    """Merge ``updates`` into the card's dispatch records (plus any card fields).

    One locked read-merge-write on the row's CURRENT records. An update is dropped
    when the stored attempt is not the one ``card`` saw, at the revision it saw (a
    stale writer), or by the stop guard; when any is dropped the card fields are
    dropped with it, so a stale dispatch cannot set ``in_progress`` on a stopped
    card. While any stage is ``stopping``/``stopped`` the card status can only
    become ``blocked``: one stage's dispatch must not hide another stage's stop.
    With ``all_or_nothing`` a single dropped update writes nothing at all.
    If supplied, ``applied_names`` is filled with the stages this write updated.
    """
    seen = _runs(card)

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if applied_names is not None:
            applied_names.clear()
        applied = dropped = False
        for name, fields in updates.items():
            stored = _entry(runs, name)
            saw = seen.get(name, {})
            stale = (stored.get("run_id"), stored.get("revision")) != (
                saw.get("run_id"),
                saw.get("revision"),
            )
            merged = None if stale else _merge_run(stored, fields)
            if merged is None:
                dropped = True
            else:
                runs[name] = merged
                applied = True
                if applied_names is not None:
                    applied_names.append(name)
        if dropped:
            if applied and not all_or_nothing:
                return runs, {}
            if applied_names is not None:
                applied_names.clear()
            return None
        fields = dict(card_fields)
        read = _answered(runs)
        if fields.get("status") != "blocked" and (
            any(
                isinstance(run, dict) and run.get("status") in _STOP_STATES for run in read.values()
            )
            or _holds_refused(read)
        ):
            fields.pop("status", None)
        return runs, fields

    written = store.update_stage_runs(card.card_key, mutate)
    if written is None and applied_names is not None:
        applied_names.clear()
    return written or card


def _dispatch_receipt(card: Card, applied_names: list[str]) -> list[dict[str, Any]]:
    runs = _runs(card)
    receipt: list[dict[str, Any]] = []
    for stage in SEQUENCE:
        if stage.value not in applied_names:
            continue
        entry = _entry(runs, stage.value)
        status, run_id, revision = entry.get("status"), entry.get("run_id"), entry.get("revision")
        if status in _PENDING and isinstance(run_id, str) and type(revision) is int:
            receipt.append(
                {
                    "stage": stage.value,
                    "run_id": run_id,
                    "revision": revision,
                    "repository_id": entry.get("repository_id"),
                    "status": status,
                    **({"agent": entry["agent"]} if entry.get("agent") else {}),
                }
            )
    return receipt


_NO_BUILD_BRANCH = (
    " (the branch of this card's build is unknown, so nothing was sent: the default"
    " branch does not hold the build. Start this test in TFactory with the build's branch)"
)
_NO_CONTRACT = (
    " (nothing was sent: the approved plan could not be read; {}. Press Run to try again)"
)
_RERUN_NOTE = "TFactory re-ran the earlier task: its spec and source are those of that run"


def _session_id(attempt: dict[str, Any]) -> object:
    """A plan attempt's PFactory session. Before #700 only ``listed_id`` held it,
    and before #673 only ``ref``; a stop reads the session before it discards."""
    return attempt.get("upstream_id") or attempt.get("listed_id") or attempt.get("ref")


def _noted(attempt: dict[str, Any], detail: object) -> object:
    """``detail`` of a re-run, still saying which spec and source were tested (#700)."""
    if _RERUN_NOTE in str(detail):
        return detail
    note = _rerun_note(attempt)
    return f"{detail}; {note}" if detail else note


def _rerun_note(attempt: dict[str, Any]) -> str:
    """What a re-run says about itself, also once it has a result (#700)."""
    if attempt.get("spec_sha"):
        return _RERUN_NOTE
    return f"{_RERUN_NOTE}; whether the card's text changed since then was not recorded"


def _stopped_test(
    entry: dict[str, Any], repository_id: int | None, spec_sha: str | None
) -> dict[str, Any] | None:
    """The attempt TFactory's Recover may re-run, or None (#700): the newest one
    TFactory named, if it was stopped, marked, or a re-run that failed, in the
    same repository and for the same card text. An attempt from before #700 has
    no ``spec_sha``."""
    history = entry.get("history")
    for attempt in [entry, *(history if isinstance(history, list) else [])]:
        if not isinstance(attempt, dict) or not attempt.get("upstream_id"):
            if isinstance(attempt, dict) and attempt.get("dispatched_at"):
                return None  # a newer run than any below it: never re-run an older one
            continue
        usable = (
            (
                attempt.get("status") == STOPPED
                or attempt.get("marked_ended")
                or (attempt.get("reran") and attempt.get("status") == FAILED)
            )
            and attempt.get("upstream_project")
            and attempt.get("repository_id") == repository_id
            and attempt.get("spec_sha") in (None, spec_sha)
        )
        return attempt if usable else None
    return None


def _built_since(code: dict[str, Any], attempt: dict[str, Any]) -> bool:
    """Whether the card's code stage was sent after the source ``attempt`` tests
    was taken (#700). Recover does not fetch, so it would test the old checkout."""
    taken = str(attempt.get("snapshot_at") or attempt.get("dispatched_at") or "")
    history = code.get("history")
    return any(
        isinstance(sent, dict) and str(sent.get("dispatched_at") or "") > taken
        for sent in [code, *(history if isinstance(history, list) else [])]
    )


def _rerun_test(
    card: Card,
    earlier: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    """Run TFactory's Recover on ``earlier`` (#700). TFactory refuses with 409
    while that task may still be running. ``ok`` only when it started again, and
    then ``body`` reads like an intake answer."""
    ref = task_ref(str(earlier["upstream_id"]), earlier["upstream_project"])
    action = PreparedAction(
        kind="recover",
        correlation_key=card.correlation_key or card.card_key,
        target_service=Service.TFACTORY.value,
        method="POST",
        endpoint=RECOVER_ENDPOINT.format(task_id=quote(ref, safe=":")),
        payload={"source": "cockpit"},
        rationale=f"Re-run the test of {card.card_key}",
    )
    result = execute_action(action, settings=settings, transport=transport)
    if not result.get("ok"):
        return result
    body = result.get("body")
    data = body.get("data") if isinstance(body, dict) else None
    if not (isinstance(data, dict) and data.get("recovered") and data.get("autoRestarted")):
        return {**result, "ok": False}
    return {
        **result,
        "reran": True,
        "body": {
            "task_id": earlier["upstream_id"],
            "workspace_project_id": earlier["upstream_project"],
        },
    }


def _rerun_refusal(result: dict[str, Any]) -> str:
    """What TFactory said when it did not re-run the task, for the stage detail."""
    body = result.get("body")
    detail = body.get("detail") if isinstance(body, dict) else None
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, dict):
        detail = data.get("autoRestartError") or detail
    said = f": {detail}" if isinstance(detail, str) else ""
    return f" (TFactory did not re-run the earlier task{said})"


# #702: after TFactory's 409 and no re-run. It claims no task exists: the 409 may be
# for a run of another repository or card text, or one CFactory never heard of.
_TEST_BY_HAND = (
    ". If TFactory already has a task for this card, open it there; only if it is not"
    " running and its report is no longer needed, delete it and press Test again"
)


def _tfactory_said(refused: dict[str, Any]) -> str:
    """TFactory's own sentence for a refused test ingest; or nothing."""
    body = refused.get("body")
    said = body.get("detail") if isinstance(body, dict) else None
    said = said.strip() if isinstance(said, str) else ""
    return f" (TFactory: {said[:500]})" if said else ""


def _send_again(  # noqa: PLR0913 — the attempt, its refusal and the transport settings
    card: Card,
    entry: dict[str, Any],
    refused: dict[str, Any],
    identity: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[dict[str, Any], str | None, str]:
    """Answer a refused test ingest with TFactory's Recover, where that is safe
    (#700): ``(result, note of a re-run, why the refusal stands)``. A re-run also
    takes over what the earlier attempt recorded about itself in ``identity``."""
    earlier = _stopped_test(entry, identity.get("repository_id"), identity.get("spec_sha"))
    if earlier is None:
        return refused, None, _tfactory_said(refused) + _TEST_BY_HAND
    if earlier.get("build_ref") != identity.get("build_ref"):
        why = (
            " (the earlier test did not verify this build's branch, and TFactory's re-run"
            " would repeat it: start this test in TFactory)"
        )
        return refused, None, why + _TEST_BY_HAND
    if _built_since(_entry(_runs(card), Stage.CODE.value), earlier):
        why = (
            " (code ran again after the earlier test, and TFactory's re-run would test"
            " the old source: start this test in TFactory)"
        )
        return refused, None, why + _TEST_BY_HAND
    result = _rerun_test(card, earlier, settings=settings, transport=transport)
    if not result.get("ok"):
        why = _rerun_refusal(result)
        # Refused, or reset with nothing started; after other failures a run may exist.
        if result.get("status_code") in (200, 409):
            why += _TEST_BY_HAND
        return result, None, why
    identity["spec_sha"] = earlier.get("spec_sha")
    identity["snapshot_at"] = earlier.get("snapshot_at") or earlier.get("dispatched_at")
    identity["reran"] = True
    return result, _rerun_note(earlier), ""


def _build_branch(
    code: dict[str, Any], project_id: object, repository_id: int | None
) -> str | None:
    """The branch the card's ``code`` attempt built on, or None when unknown (#717).

    AIFactory's completion event names no branch, so it is derived from the task id
    its intake answered (``<project>:<spec>``) by AIFactory's own convention.
    Spec ids repeat across projects, so a build in another project is unknown too.
    """
    project, _, spec = str(code.get("upstream_id") or "").rpartition(":")
    elsewhere = code.get("repository_id") not in (None, repository_id)
    if not spec or elsewhere or project not in ("", project_id):
        return None
    return f"aifactory/{spec}"


def _approved_contract(
    card: Card,
    repository_id: int | None,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[dict[str, Any] | None, str]:
    """The signed contract of the card's approved plan, or why the build must wait (#764).

    ``(None, "")`` for a card that was never planned: it is built from its own text.
    """
    plan = _entry(_runs(card), Stage.PLAN.value)
    sid = _session_id(plan)
    if plan.get("status") != DONE:
        return None, ""
    moved = plan.get("repository_id", repository_id) != repository_id
    if moved or not sid:
        why = "it was made for another repository" if moved else "its session is not on record"
        return None, _NO_CONTRACT.format(why)
    action = PreparedAction(
        kind="dispatch_card",
        correlation_key=card.correlation_key or card.card_key,
        target_service=Service.PFACTORY.value,
        method="POST",
        endpoint=PF_SESSION_CONTRACT.format(sid=quote(str(sid), safe="")),
        payload={"dry_run": True},  # signs it and sends it nowhere
        rationale=f"Read the approved plan of {card.card_key}",
    )
    relay = execute_action(action, settings=settings, transport=transport)
    body = relay.get("body")
    if not relay.get("ok") or not isinstance(body, dict):
        return None, _NO_CONTRACT.format("PFactory did not give it")
    if body.get("status") not in _PLAN_ACCEPTED:
        return None, _NO_CONTRACT.format(f"the plan is {body.get('status')}, not approved")
    result = body.get("contract_result")
    contract = result.get("contract") if isinstance(result, dict) and result.get("ok") else None
    if not isinstance(contract, dict) or not contract.get("approval"):
        return None, _NO_CONTRACT.format("it is not complete or not signed")
    return contract, ""


def _with_contract(
    action: PreparedAction,
    card: Card,
    repository_id: int | None,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[PreparedAction, str]:
    """A build with the approved plan's contract, or why it must not be sent (#764)."""
    if action.target_service != Service.AIFACTORY.value:
        return action, ""
    contract, why = _approved_contract(card, repository_id, settings=settings, transport=transport)
    if contract:
        payload = {**action.payload, "contract": contract}
        action = action.model_copy(update={"payload": payload})
    return action, why


# ── Resume a build AIFactory already has (#778) ──────────────────────────────

_RECOVER = {"targetStatus": "backlog", "autoRestart": True}
_RUNNING_ENDPOINT = "/api/tasks/{task_id}/running"


def _resumable(
    card: Card,
    entry: dict[str, Any],
    repository_id: int | None,
    project_id: object,
    agent: str | None,
) -> dict[str, Any] | None:
    """What is kept of the card's failed or stopped build, or None for a new one.

    The newest code attempt AIFactory took decides. It is not resumed into another
    repository or project, for another agent, or after the card was planned again.
    """
    history = entry.get("history") or []
    attempt = next(
        (
            a
            for a in (entry, *history)
            if isinstance(a, dict) and (a.get("upstream_id") or a.get("dispatched_at"))
        ),
        None,
    )
    if attempt is None or ":" not in str(attempt.get("upstream_id") or ""):
        return None
    if attempt.get("status") not in (FAILED, STOPPED):
        return None
    sent_at = str(attempt.get("sent_at") or attempt.get("dispatched_at") or "")
    planned_at = str(_entry(_runs(card), Stage.PLAN.value).get("dispatched_at") or "")
    if (
        attempt.get("repository_id") != repository_id
        or str(attempt["upstream_id"]).partition(":")[0] != project_id
        or (agent and agent not in (attempt.get("agent"), attempt.get("agent_used")))
        or planned_at > sent_at
    ):
        return None
    keep = ("upstream_id", "listed_id", "ref", "hands_over", "agent", "agent_used")
    return {**{k: attempt[k] for k in keep if k in attempt}, "sent_at": sent_at}


def _task_path(task_id: object, template: str = "/api/tasks/{task_id}") -> str:
    return template.format(task_id=quote(str(task_id), safe=":"))


def _task_call(  # noqa: PLR0913 — one HTTP step and the transport settings
    card: Card,
    method: str,
    endpoint: str,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    action = PreparedAction(
        kind="dispatch_card",
        correlation_key=card.correlation_key or card.card_key,
        target_service=Service.AIFACTORY.value,
        method=method,
        endpoint=endpoint,
        payload=payload or {},
        rationale=f"Resume the build of {card.card_key}",
    )
    return execute_action(action, settings=settings, transport=transport)


def _find_task(
    card: Card,
    kept: dict[str, Any] | None,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[dict[str, Any] | None, str]:
    """``kept`` while AIFactory still has its task, None once it does not, and why
    nothing may be sent when it cannot tell: a second build is paid for twice."""
    if kept is None:
        return None, ""
    path = _task_path(kept["upstream_id"])
    found = _task_call(card, "GET", path, settings=settings, transport=transport)
    status, body = found["status_code"], found.get("body")
    if status == HTTPStatus.NOT_FOUND:
        return None, ""
    if status == HTTPStatus.OK and isinstance(body, dict) and body.get("success") is not False:
        return kept, ""
    asked = f"cannot tell whether AIFactory still has task {kept['upstream_id']}"
    return kept, f" ({asked}; nothing was sent)"


def _recover(
    card: Card,
    kept: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[dict[str, Any], str | None, str]:
    """Reset and restart the task in one call. Returns as :func:`_relay_dispatch` does.
    A restart stamps ``kept`` with the time before the call: a report made during
    it is already about this run."""
    task_id, started = kept["upstream_id"], datetime.now(UTC).isoformat()
    call = partial(_task_call, card, settings=settings, transport=transport)
    result = call("POST", _task_path(task_id, RECOVER_ENDPOINT), payload=_RECOVER)
    # The answer names no task: the rest of the send reads it as the intake's.
    named = {"task_id": task_id, "correlation_key": kept.get("ref")}
    body = result.get("body")
    body = body if isinstance(body, dict) else {}
    nested = body.get("data")
    data: dict[str, Any] = nested if isinstance(nested, dict) else {}
    restarted = data.get("autoRestarted") is True or data.get("newStatus") == "queued"
    clear = body.get("success") is True and not data.get("autoRestartError")
    if result.get("ok") and clear and restarted:
        kept["dispatched_at"] = started
        return {**result, "body": named}, "resumed the earlier build", ""
    if result.get("status_code") == HTTPStatus.CONFLICT:
        running = call("GET", _task_path(task_id, _RUNNING_ENDPOINT)).get("body")
        if isinstance(running, dict) and running.get("is_running") is True:
            kept["dispatched_at"] = started  # the reported failure is not its
            followed = {**result, "ok": True, "body": named}
            return followed, "AIFactory was already building it", ""
    why = data.get("autoRestartError") or body.get("detail") or result.get("error")
    why = why or "AIFactory did not restart it"
    return {**result, "ok": False}, None, f" ({str(why)[:300]})"


def _relay_dispatch(  # noqa: PLR0913 — the attempt and the transport settings
    stage: Stage,
    card: Card,
    entry: dict[str, Any],
    action: PreparedAction,
    identity: dict[str, Any],
    *,
    refused: str,
    resume: dict[str, Any] | None,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[dict[str, Any], str | None, str]:
    """Send ``action``, unless it is ``refused``, or restart the ``resume`` task (#778).

    A test also records the card text it was sent with, and a 409 is answered by
    :func:`_send_again` (#700). Returns as that does. A card whose code stage was
    sent is tested on that build's branch, or not at all (#717)."""
    if refused:
        return {"ok": False, "status_code": 0}, None, refused
    if resume:
        return _recover(card, resume, settings=settings, transport=transport)
    if stage is Stage.TEST:
        code = _entry(_runs(card), Stage.CODE.value)
        if code.get("dispatched_at") or code.get("upstream_id"):  # CFactory sent a build
            project_id = action.payload.get("project_id")
            branch = _build_branch(code, project_id, identity.get("repository_id"))
            if branch is None:
                return {"ok": False, "status_code": 0}, None, _NO_BUILD_BRANCH
            # `ref`, never `source_branch`: TFactory commits and pushes its tests
            # to a source_branch, and keeps it as the project's clone branch.
            payload = {**action.payload, "ref": branch}
            action = action.model_copy(update={"payload": payload})
            identity["build_ref"] = branch  # ``ref`` is the upstream's own id
        text = str(action.payload.get("spec_text"))
        identity["spec_sha"] = hashlib.sha256(text.encode()).hexdigest()
    result = execute_action(action, settings=settings, transport=transport)
    if stage is Stage.TEST and result.get("status_code") == 409:  # noqa: PLR2004
        # TFactory still holds the workspace of the stopped attempt.
        return _send_again(card, entry, result, identity, settings=settings, transport=transport)
    return result, None, ""


def _refused(refusal: StageRefusal, stage: Stage) -> dict[str, Any]:
    """The never-raises result shape for a refused stage action."""
    return {
        "dispatched": False,
        "ok": False,
        "stage": stage.value,
        "refused": refusal.code,
        "reason": refusal.message,
    }


def _listed_id(body: Any) -> str | None:
    """The new task's id as the upstream's list reports it (#673)."""
    if not isinstance(body, dict):
        return None
    value = body.get("task_id") or body.get("session_id") or body.get("spec_id")
    return str(value) if value else None


def _upstream_key(body: Any, service: str | None = None) -> str | None:
    """The correlation key to join the card on, out of an intake response.

    Neither door returns an RFC-0001 correlation key directly: with no GitHub
    issue behind the card, both adapters key the work item on the upstream's own
    id (``adapters/aifactory.py`` and ``adapters/pfactory.py`` both fall back to
    ``task_id``), so that id IS the correlation key CFactory will see.

    AIFactory is the exception (#478): from-issue answers ``<project>:<spec>``.
    When it also sends ``correlation_key`` the loop below takes it; without one
    the completion event is keyed ``af-<task_id>`` (AIFactory
    ``services/completion.py`` ``correlation_key()``; ``task_id`` is
    ``<project_id>:<spec_id>``, project-scoped since spec ids repeat across
    projects, #1972). The card is joined on that, or the event never finds it
    and CODE never settles. With no ``task_id`` there is no key (never
    ``af-<spec_id>``).
    """
    if not isinstance(body, dict):
        return None
    if service == "aifactory" and not body.get("correlation_key") and body.get("spec_id"):
        key = f"af-{body['task_id']}" if body.get("task_id") else None
        if key and len(key) > _MAX_KEY_LEN:  # never truncate (AIFactory#1972)
            logger.warning(
                "aifactory task id %s is too long for a key; none set",
                sanitize_log(body["task_id"]),
            )
            key = None
        return key
    for key in ("correlation_key", "task_id", "session_id", "id", "spec_id"):
        value = body.get(key)
        if value:
            return str(value)
    return None


def _with_agent(
    action: PreparedAction, agent: str | None, queued: dict[str, Any]
) -> tuple[PreparedAction, str | None]:
    """The action with the agent to ask for, and that agent (#676).

    Only AIFactory takes one. A queued attempt keeps the one it was asked for.
    """
    if action.target_service != Service.AIFACTORY.value:
        return action, None
    agent = agent or queued.get("agent")
    if agent:
        action = action.model_copy(update={"payload": {**action.payload, "agent": agent}})
    return action, agent


def _agent_refusal(result: dict[str, Any]) -> str:
    """AIFactory's own sentence for a 422, to follow the reason; or nothing."""
    body = result.get("body")
    said = body.get("detail") if isinstance(body, dict) else None
    text = (said.get("message") or said.get("error")) if isinstance(said, dict) else None
    if result.get("status_code") != HTTPStatus.UNPROCESSABLE_ENTITY or not text:
        return ""
    return f": {str(text)[:500]}"


def _agent_used(agent: str, result: dict[str, Any]) -> str | None:
    """Put the agent AIFactory answered with into ``result``; a note when it differs.

    An older AIFactory ignores the field, and an issue it already has a task for
    keeps that task's agent: say so, and never send a second time.
    """
    body = result.get("body")
    named = body.get("agent") if isinstance(body, dict) else None
    used = named[:64] if isinstance(named, str) else None
    result["agent_used"] = used
    if used == agent:
        return None
    note = f"agent {agent} was not honoured: AIFactory answered {used or 'no agent'}"
    result["warnings"] = [note]
    return note


def _note_agent(
    agent: str,
    kept: dict[str, Any] | None,
    result: dict[str, Any],
    identity: dict[str, Any],
) -> str | None:
    """Record which agent took the send; the note for the stage when it is not ``agent``."""
    result["agent"] = agent
    if kept:  # the restart answer names no agent: the task keeps its own
        result["agent_used"] = kept.get("agent_used")
        return "resumed the earlier build"
    note = _agent_used(agent, result)
    identity["agent_used"] = result["agent_used"]
    return note


def _prepare_send(  # noqa: PLR0913 — the attempt and the transport settings
    card: Card,
    action: PreparedAction,
    entry: dict[str, Any],
    repository_id: int | None,
    agent: str | None,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[PreparedAction, dict[str, Any] | None, str]:
    """What to send: the task to resume (#778), or ``action`` with the approved
    plan's contract (#764); and why nothing may be sent."""
    if action.target_service == Service.AIFACTORY.value:
        project_id = action.payload.get("project_id")
        kept = _resumable(card, entry, repository_id, project_id, agent)
        kept, why = _find_task(card, kept, settings=settings, transport=transport)
        if kept or why:
            return action, kept, why
    action, why = _with_contract(
        action, card, repository_id, settings=settings, transport=transport
    )
    return action, None, why


def _send(  # noqa: PLR0913 — keep the prepared repository with the dispatch
    store: CardStore,
    card: Card,
    action: PreparedAction,
    *,
    repository_id: int | None,
    settings: Settings,
    transport: httpx.BaseTransport | None,
    advancing: bool = False,
    agent: str | None = None,
) -> dict[str, Any]:
    """Execute one prepared stage write and record what happened. Never raises.

    The single place a stage's dispatch record is written, so the implicit
    tier-routed promotion and an explicit stage action cannot disagree about what
    "dispatched" means. The stage is read back off the action's target service
    rather than passed in again — one stage per service, so the action already
    says which stage it is.
    """
    stage = STAGE_FOR_SERVICE[action.target_service]
    entry = _runs(card).get(stage.value, {})
    # A queued attempt keeps its identity through dispatch; anything else is new.
    queued = entry.get("status") == QUEUED and entry.get("run_id")
    identity = {
        "run_id": entry["run_id"] if queued else str(uuid4()),
        "repository_id": repository_id,
    }
    action, agent = _with_agent(action, agent, entry if queued else {})
    if agent:
        identity["agent"] = agent
    if _stop_in_flight(entry):
        # The one place every dispatch path goes through (promotion to ready, a
        # stage action, a sequence advancing): nothing is sent upstream while a
        # stop relay for this stage may still be on its way (#584).
        return {
            "dispatched": False,
            "ok": False,
            "stage": stage.value,
            "target_service": action.target_service,
            "status_code": 0,
            "reason": "superseded: the stage is being stopped",
        }
    # Read before the claim: the claim leaves time for one request only (#673, #764).
    action, kept, unsent = _prepare_send(
        card, action, entry, repository_id, agent, settings=settings, transport=transport
    )
    claimed = _claim(store, card, stage, {"service": action.target_service, **identity}, advancing)
    if isinstance(claimed, dict):
        refused = {**claimed, "target_service": action.target_service}
        return {**refused, "unclaimed": True} if advancing else refused  # read by _advance
    card = claimed
    claimed_at = _entry(_runs(card), stage.value).get("claimed_at")
    if _send_window_over(claimed_at):
        # The claim may lapse while this request runs, and another caller would
        # send the stage a second time (#673). A later event claims a queued attempt
        # again; a ``pressed`` one waits for a person (#713).
        return {
            "dispatched": False,
            "ok": False,
            "stage": stage.value,
            "target_service": action.target_service,
            "status_code": 0,
            "reason": "the stage was claimed too long ago to send safely",
        }
    result, note, why = _relay_dispatch(
        stage,
        card,
        entry,
        action,
        identity,
        refused=unsent,
        resume=kept,
        settings=settings,
        transport=transport,
    )
    if not result.get("ok"):
        # Fail-safe and truthful: a card that could NOT enter the factory must
        # not sit in `ready` looking dispatched. It is blocked with the reason on
        # the record, and the audit entry the caller writes carries the upstream
        # status.
        reason = f"dispatch failed: HTTP {result.get('status_code', 0)}{why}"
        if agent:
            result["agent"] = agent
            reason += _agent_refusal(result)
        _write_runs(
            store,
            card,
            {
                stage.value: {
                    "service": action.target_service,
                    "status": FAILED,
                    "detail": reason,
                    # #778: a failed resume must not lose the task it was about.
                    **(kept or {}),
                    **identity,
                }
            },
            status="blocked",
        )
        return {
            "dispatched": False,
            "stage": stage.value,
            "target_service": action.target_service,
            "reason": reason,
            **result,
        }

    body = result.get("body")
    ref = _upstream_key(body, action.target_service)
    # Write-once: the FIRST stage to land sets the correlation key and every later
    # stage of the same card threads that same key rather than re-pointing it. No
    # key in the response at all would leave the card unjoinable, so fall back to
    # the card's own stable id.
    correlation_key = card.correlation_key or ref or card.card_key
    # PFactory answers its session, which has ``session_id`` and no ``task_id`` (#700).
    id_key = "session_id" if action.target_service == Service.PFACTORY.value else "task_id"
    task_id = body.get(id_key) if isinstance(body, dict) else None
    # TFactory's intake names its own project; `project_id` there is AIFactory's (#672).
    project = None
    if action.target_service == Service.TFACTORY.value and isinstance(body, dict):
        named = body.get("workspace_project_id") or body.get("workspaceProjectId")
        project = named if isinstance(named, str) and named else None
    if agent:
        note = _note_agent(agent, kept, result, identity)
    applied_names: list[str] = []
    written = _write_runs(
        store,
        card,
        {
            stage.value: {
                "service": action.target_service,
                "status": DISPATCHED,
                "dispatched_at": datetime.now(UTC).isoformat(),
                "ref": ref,
                "upstream_id": str(task_id) if task_id else None,
                # The id the upstream's task list shows (#673). The key being there
                # also says polling may dispatch what follows this attempt.
                "listed_id": _listed_id(body),
                "upstream_project": project,
                "detail": note,
                # #763: AIFactory starts the test of this build itself.
                **({"hands_over": True} if _hands_over(stage, body) else {}),
                # #778: the same task, restarted; only reports from now on are its.
                **({**kept, "resumed": True} if kept else {}),
                **identity,
            }
        },
        applied_names=applied_names,
        correlation_key=correlation_key,
        status="in_progress",
    )
    stored = _runs(written).get(stage.value, {})
    if (
        stage.value not in applied_names
        or stored.get("run_id") != identity["run_id"]
        or stored.get("status") != DISPATCHED
    ):
        # A concurrent dispatch, stop or replacement can make this write stale.
        lost = {
            "dispatched": False,
            "ok": False,
            "stage": stage.value,
            "target_service": action.target_service,
            "status_code": result.get("status_code", 0),
            "reason": "superseded: the stage changed while it was being dispatched",
            **({"agent": agent} if agent else {}),
        }
        # The upstream took the work: name it, so a person can stop it (#669).
        orphan = _listed_id(body) or ref
        # Only a live record counts: TFactory reuses one id for every attempt of a card.
        live = _entry(_runs(written), stage.value)
        ids = (live.get("upstream_id"), live.get("listed_id"), live.get("ref"))
        held = live.get("status") in (DISPATCHED, DONE, STOPPING) and orphan in ids
        # The same id in another TFactory project is another task (#672).
        elsewhere = project and live.get("upstream_project") not in (None, project)
        if orphan and (not held or elsewhere):
            lost["orphaned_upstream_id"] = task_ref(orphan, project)
        return lost
    if receipt := _dispatch_receipt(written, applied_names):
        result["receipt"] = receipt
    return {
        "dispatched": True,
        "stage": stage.value,
        "target_service": action.target_service,
        # The row's key: one set during the send was kept (#662).
        "correlation_key": written.correlation_key,
        **result,
    }


def dispatch_card(
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Send a ready card into the factory along its TIER's route. Never raises.

    Idempotent on the dispatch record of the stage the tier routes to, so
    re-promoting an already-dispatched card is a no-op exactly as before. (It used
    to key off ``correlation_key``; that could not survive a multi-stage sequence,
    since planning sets the key and every later stage would then no-op.)
    """
    if card.is_investigation:
        return {"dispatched": False, "ok": False, "reason": InvestigationCardError.reason}
    settings = settings or get_settings()
    stage = default_stage(card)
    if stage_status(card, stage) in (DISPATCHED, DONE, STOPPING):
        return {
            "dispatched": False,
            "ok": True,
            "reason": "already dispatched",
            "stage": stage.value,
            "correlation_key": card.correlation_key,
        }

    target = store.git_target_for_card(card, settings)
    refusal = _repository_refusal(card, target)
    if refusal is not None:
        store.update(card.card_key, {"status": "blocked"})
        return {
            "dispatched": False,
            "ok": False,
            "status_code": 0,
            "refused": refusal.code,
            "reason": refusal.message,
        }
    action = prepare_dispatch(
        card,
        project_id=target.aifactory_project_id,
        repo=qualify_repo(target.provider, target.project),
    )
    if action is None:
        store.update(card.card_key, {"status": "blocked"})
        return {
            "dispatched": False,
            "ok": False,
            "status_code": 0,
            "reason": (
                "no AIFactory project configured — set one in Settings > Git integration "
                "to dispatch a low/medium card to AIFactory"
            ),
        }
    return _send(
        store,
        card,
        action,
        repository_id=target.repository_id,
        settings=settings,
        transport=transport,
    )


def maybe_dispatch(
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any] | None:
    """Intake hook for the card write routes.

    RFC-0019 §3.2: intake is "a card in ``ready`` status WITH a difficulty tier".
    A ready card with no tier is a legitimate board state (queued for triage), so
    it is left alone — ``None`` means "not an intake event".
    """
    if card.is_investigation:
        return None
    if card.status != "ready" or not card.tier:
        return None
    return dispatch_card(store, card, settings=settings, transport=transport)


def dispatch_stage(  # noqa: PLR0913 — independent dispatch inputs
    store: CardStore,
    card: Card,
    stage: Stage,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    advancing: bool = False,
    agent: str | None = None,
) -> dict[str, Any]:
    """Send a card into ONE named stage, overriding tier routing.

    Refuses (``ok=False`` with a ``refused`` code) rather than dispatching into
    nothing; no-ops with a reason on a stage already recorded complete, exactly as
    :func:`maybe_dispatch` no-ops on an already-dispatched card.
    """
    if card.is_investigation:
        raise InvestigationCardError(InvestigationCardError.reason)
    settings = settings or get_settings()
    if stage_status(card, stage) == DONE:
        return {
            "dispatched": False,
            "ok": True,
            "reason": f"the {stage.value} stage of {card.card_key} has already completed",
            "skipped": "stage_already_complete",
            "stage": stage.value,
            "correlation_key": card.correlation_key,
        }
    target = store.git_target_for_card(card, settings)
    project_id = target.aifactory_project_id
    entry = _entry(_runs(card), stage.value)
    if (
        entry.get("status") == QUEUED
        and "authorized_project_id" in entry
        and (
            entry["authorized_project_id"] != card.project_id
            or card.project_id != project_id
            or entry.get("repository_id") != target.repository_id
        )
    ):
        return _refused(
            StageRefusal(
                "repository_project_changed", "The queued stage's authorized repository changed"
            ),
            stage,
        )
    refusal = _repository_refusal(card, target) or refuse_reason(card, stage, project_id=project_id)
    if refusal is not None:
        return _refused(refusal, stage)
    if stage is Stage.TEST and _awaits_handed_over(_runs(card)):
        return _adopt_test(store, card)
    action = prepare_stage(
        card,
        stage,
        project_id=project_id,
        repo=qualify_repo(target.provider, target.project),
        git_url=clone_url(target.provider, target.base_url, target.project),
    )
    if action is None:  # refuse_reason already covers every buildable case
        return _refused(
            StageRefusal("no_intake_project", f"no payload can be built for {stage.value}"), stage
        )
    warnings = stage_warnings(card, stage)
    sent = _send(
        store,
        card,
        action,
        repository_id=target.repository_id,
        settings=settings,
        transport=transport,
        advancing=advancing,
        agent=agent,
    )
    return {**sent, "warnings": [*warnings, *sent.get("warnings", [])]}


def start_sequence(  # noqa: PLR0911, PLR0913 — one return per refusal; dispatch inputs
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    enforce_project: bool = False,
    agent: str | None = None,
) -> dict[str, Any]:
    """Queue plan -> code -> test and dispatch the first stage still owed.

    ``run`` is the full sequence whatever the tier, which for ``low``/``medium``
    deliberately overrides the skip-planning default; the tier still supplies the
    payload. Stages already recorded complete are SKIPPED rather than re-run, so
    ``run`` resumes a part-finished card instead of restarting it.
    """
    if card.is_investigation:
        raise InvestigationCardError(InvestigationCardError.reason)
    settings = settings or get_settings()
    if not card.tier:
        return _refused(_no_tier(card), SEQUENCE[0])
    live = next((s for s in SEQUENCE if stage_status(card, s) == DISPATCHED), None)
    if live is not None:
        later = SEQUENCE[SEQUENCE.index(live) + 1 :]
        # Started alone, a stage queues nothing after it (#788).
        owed = [s.value for s in later if stage_status(card, s) not in (*_PENDING, DONE)]
        then = (
            f"on its own: {' and '.join(owed)} {'are' if len(owed) > 1 else 'is'} not queued. "
            "Run again when it has completed."
            if owed
            else "so the sequence is already in motion; nothing to start."
        )
        return _refused(
            StageRefusal(
                "stage_already_running",
                f"the {live.value} stage of {card.card_key} is already running, {then}",
            ),
            live,
        )
    runs = _runs(card)
    for held in SEQUENCE:
        entry = _entry(runs, held.value)
        if _stop_in_flight(entry) or _sending(entry):
            refusal = _stopping if _stop_in_flight(entry) else _being_sent
            return _refused(refusal(card, held), held)
    todo = [s for s in SEQUENCE if stage_status(card, s) != DONE]
    ignored = (
        [f"agent {agent} ignored: the code stage already completed"]
        if agent and Stage.CODE not in todo
        else []
    )
    # A run without an agent keeps the one a still queued code stage holds (#676).
    held_code = _entry(runs, Stage.CODE.value)
    if agent is None and held_code.get("status") == QUEUED:
        agent = held_code.get("agent")
    if not todo:
        return {
            "dispatched": False,
            "ok": True,
            "reason": f"every stage of {card.card_key} has already completed",
            "skipped": "sequence_already_complete",
            "sequence": [],
            **({"warnings": ignored} if ignored else {}),
        }
    target = store.git_target_for_card(card, settings)
    unregistered = _repository_refusal(card, target)
    if unregistered is not None:  # before anything is queued
        return _refused(unregistered, todo[0])
    repository_id = target.repository_id if enforce_project else store.repository_id_for_card(card)
    # #778: a build made without a plan is not planned now: that would build it again.
    # A task AIFactory no longer has is built again, and so is planned as usual.
    kept = _resumable(card, held_code, target.repository_id, target.aifactory_project_id, agent)
    if (
        not _entry(runs, Stage.PLAN.value)
        and _find_task(card, kept, settings=settings, transport=transport)[0]
    ):
        todo = [s for s in todo if s is not Stage.PLAN]
    queued = {
        s.value: {
            "service": STAGE_SERVICE[s].value,
            "status": QUEUED,
            "detail": None,
            "run_id": str(uuid4()),
            "repository_id": repository_id,
            **({"authorized_project_id": card.project_id} if enforce_project else {}),
            **({"agent": agent} if agent and s is Stage.CODE else {}),
        }
        for s in todo
    }
    applied_names: list[str] = []
    card = _write_runs(store, card, queued, all_or_nothing=True, applied_names=applied_names)
    stored = _runs(card)
    changed = next(
        (s for s in todo if stored.get(s.value, {}).get("run_id") != queued[s.value]["run_id"]),
        None,
    )
    if changed is not None:
        # A stage was stopped or replaced after this request read the card (#584):
        # its queue write was dropped, so nothing may be dispatched from here.
        return _refused(
            StageRefusal(
                "superseded",
                f"the {changed.value} stage of {card.card_key} changed while the sequence "
                "was being started; read the card again.",
            ),
            changed,
        )
    queued_receipt = _dispatch_receipt(card, applied_names)
    result = dispatch_stage(store, card, todo[0], settings=settings, transport=transport)
    receipt = result.pop("receipt", []) + [
        item for item in queued_receipt if item["stage"] != todo[0].value or result.get("refused")
    ]
    if receipt:
        result["receipt"] = receipt
    if ignored:
        result["warnings"] = [*result.get("warnings", []), *ignored]
    return {"sequence": [s.value for s in todo], **result}


# ── Stop one exact attempt (#584) ─────────────────────────────────────────────


def _same_identity(entry: dict[str, Any], repository_id: object, run_id: object) -> bool:
    """Whether ``entry`` is the attempt the caller named. Type-strict on purpose:
    ``True`` and ``1.0`` compare equal to 1 in Python, and must not match here."""
    if not isinstance(run_id, str) or entry.get("run_id") != run_id:
        return False
    if repository_id is not None and type(repository_id) is not int:
        return False
    return entry.get("repository_id") == repository_id


def _find(
    entry: dict[str, Any], repository_id: object, run_id: object
) -> tuple[dict[str, Any], bool] | None:
    """The attempt in a stage entry: ``(item, is_current)``, or None."""
    if _same_identity(entry, repository_id, run_id):
        return entry, True
    for item in entry.get("history") or []:
        if isinstance(item, dict) and _same_identity(item, repository_id, run_id):
            return item, False
    return None


def find_run(
    card: Card, stage: Stage, run_id: object, *, repository_id: object
) -> tuple[dict[str, Any], bool] | None:
    """One attempt of ``stage`` by its identity: the current entry or a
    ``history`` item, with whether it is the current one. None when nothing matches."""
    return _find(_runs(card).get(stage.value, {}), repository_id, run_id)


def _reserve_stop(  # noqa: PLR0911, PLR0912 — one return per row of the reserve table
    entry: dict[str, Any],
    run_id: object,
    expected_revision: object,
    repository_id: object,
    mark_ended: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    """The reserve table: ``(verdict, fields to merge)``. ``fields`` is None for a
    refusal, where the verdict is the reason code; otherwise the verdict is
    ``stopped`` (no relay needed) or ``relay``."""
    found = _find(entry, repository_id, run_id)
    if found is None:
        return "run_not_found", None
    if not found[1]:
        return "already_terminal", None  # an earlier attempt, kept only in history
    if entry.get("status") == DISPATCHED and _revising(entry):
        return "revise_in_progress", None  # #723: its text may be on the way
    if type(expected_revision) is not int or entry.get("revision") != expected_revision:
        return "revision_mismatch", None
    status = entry.get("status")
    now = datetime.now(UTC)
    ended = entry.get("ended")
    if mark_ended and status == STOPPED and ended:
        # #696: the factory reported how this run ended; take that result. Not
        # while a relay may be on its way (:func:`_stop_in_flight`).
        if not _relay_due(entry, now):
            return "stop_in_progress", None
        result = FAILED if is_failure_or_stuck(ended) else DONE
        return "ended", {"status": result, "detail": ended, "marked_ended": True}
    if status in (DONE, FAILED, STOPPED):
        return "already_terminal", None
    if mark_ended and status != STOPPING:
        return "not_stopping", None  # stop it first
    if _sending(entry):
        return "stop_in_progress", None  # its send may be in flight (#673)
    if status == QUEUED:
        detail = "stopped before dispatch"
        if entry.get("pressed"):
            detail = "stopped; the send got no answer, check the factory for a run"
        return "stopped", {"status": STOPPED, "detail": detail}
    if status == STOPPING and not _relay_due(entry, now):
        return "stop_in_progress", None
    if status not in (DISPATCHED, STOPPING):
        return "not_stoppable", None
    # Only an entry from before #696 lacks the key; a 409 sets it to None.
    first = entry.get("stop_requested_at", entry.get("stop_relay_at"))
    return "relay", {
        "status": STOPPING,
        "stop_relay_at": now.isoformat(),
        "stop_requested_at": first if status == STOPPING and first else now.isoformat(),
    }


def _mark_blocker(
    entry: dict[str, Any], reason: str | None, relay: dict[str, Any] | None
) -> str | None:
    """Why a person may not mark this unconfirmed run ended, or None (#696)."""
    if entry.get("service") != Service.TFACTORY.value:
        return "only a test run can be marked ended without the factory's report"
    # With no task id nothing can ever be sent (#702): only the wait applies.
    if reason != "no_upstream_id":
        if relay is None:  # not reached: with a task id the relay always answers
            return "no stop was sent to the factory, so the run cannot be marked ended"
        if reason == "upstream_not_running":
            return None
        # No answer is a gateway error, or status 0 of a request that was attempted
        # (``steps``); 401 or 500 is an answer, and no end.
        if relay.get("status_code") not in (0, 502, 503, 504) or "steps" not in relay:
            return "the factory's answer does not allow a mark"
    first = datetime.fromisoformat(entry["stop_requested_at"])  # the reservation set it
    if (datetime.now(UTC) - first).total_seconds() >= _MARK_ENDED_AFTER_S:
        return None
    minutes = _MARK_ENDED_AFTER_S // 60
    return f"the run can be marked ended {minutes} minutes after the first stop request"


# #702: what a person does with a run CFactory has no id for.
_NO_ID_HELP = {
    Service.AIFACTORY.value: (
        "CFactory has no AIFactory task id for this run, so it cannot stop it. Stop the"
        " task in AIFactory; the stage settles when AIFactory reports it. If it never"
        " does, make a new card for the work"
    ),
    Service.PFACTORY.value: (
        "CFactory has no PFactory session id for this plan, so it cannot discard it."
        " Discard it in PFactory and make a new card for the work"
    ),
    Service.TFACTORY.value: (
        "CFactory has no TFactory task id for this run, so it cannot stop it. Stop it in"
        " TFactory. Once you have checked it is over, mark the test ended, 15 minutes"
        " after the first stop request. To test again, read its report in TFactory and"
        " delete the task there first"
    ),
}


def _relay_stop(
    card: Card,
    entry: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Ask the upstream to stop the reserved attempt: ``(stopped, reason, relay)``.
    ``relay`` is the ``execute_action`` result, or None when nothing was sent."""
    service = str(entry.get("service"))
    plan = service == Service.PFACTORY.value
    upstream_id = _session_id(entry) if plan else entry.get("upstream_id")
    if not upstream_id:
        return False, "no_upstream_id", None
    if plan:
        return _discard_plan(card, entry, settings=settings, transport=transport)
    ref = task_ref(str(upstream_id), entry.get("upstream_project"))
    action = PreparedAction(
        kind="stop_stage",
        correlation_key=card.correlation_key or card.card_key,
        target_service=service,
        method="POST",
        endpoint=STOP_TASK_ENDPOINT.format(task_id=quote(ref, safe=":")),
        rationale=f"Stop run {entry.get('run_id')} of {card.card_key}",
    )
    relay = execute_action(action, settings=settings, transport=transport)
    if relay.get("ok"):
        return True, None, relay
    if relay.get("status_code") == 409:  # noqa: PLR2004 — the HTTP status itself
        return False, "upstream_refused", relay
    if relay.get("status_code") == 404:  # noqa: PLR2004 — the HTTP status itself
        return service in _NOT_RUNNING_MEANS_STOPPED, "upstream_not_running", relay
    return False, "upstream_unconfirmed", relay


# #700: PFactory lets a session be discarded from any status, and that would
# rewrite the record of a plan a person already accepted.
_PLAN_ACCEPTED = frozenset({"approved", "emitted"})
_PLAN_KEPT = "the plan is already {}; PFactory keeps it"


def _lacks_field(relay: dict[str, Any], name: str) -> bool:
    """Whether PFactory refused the request only because it does not know ``name``:
    that error is the only one."""
    body = relay.get("body")
    said = body.get("detail") if isinstance(body, dict) else None
    return (
        relay.get("status_code") == 422  # noqa: PLR2004 — the HTTP status itself
        and isinstance(said, list)
        and len(said) == 1
        and isinstance(said[0], dict)
        and said[0].get("type") == "extra_forbidden"
        and said[0].get("loc") == ["body", name]
    )


def _discard_refused(
    relay: dict[str, Any], found: str
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """What a discard PFactory did not do means for the stop (#706)."""
    body = relay.get("body")
    said = body.get("detail") if isinstance(body, dict) else None
    code = relay.get("status_code")
    # A PFactory without #1271 names ``expected_status`` as an unknown field.
    if _lacks_field(relay, "expected_status"):
        detail = (
            "this PFactory is too old to discard a plan only in the status just read, "
            "so nothing was discarded; update PFactory, then stop again"
        )
    elif code != 409:  # noqa: PLR2004 — the HTTP status itself
        return False, "upstream_unconfirmed", relay
    elif not (isinstance(said, dict) and said.get("code") == "status_mismatch"):
        return False, "upstream_refused", relay
    else:
        now = str(said.get("status"))
        if now == "discarded":
            return True, None, relay
        if now in _PLAN_ACCEPTED:
            detail = _PLAN_KEPT.format(now)
        else:
            detail = f"the plan is now {now}, not {found}; nothing was discarded, stop again"
    return False, "upstream_refused", {**relay, "body": {"detail": detail}}


def _discard_plan(
    card: Card,
    entry: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Stop a plan by discarding its PFactory session (#700). Answers like
    :func:`_relay_stop`.

    ``stop_run`` asks PFactory to end a planning run that holds the session; it
    refuses an accepted plan itself (#584). An older PFactory does not know the
    field: it refuses with 409 while a run holds the session, and discards only in
    the status that was read (#706)."""
    sid = quote(str(_session_id(entry)), safe="")
    key = card.correlation_key or card.card_key

    def send(method: str, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        action = PreparedAction(
            kind="stop_stage",
            correlation_key=key,
            target_service=Service.PFACTORY.value,
            method=method,
            endpoint=endpoint.format(sid=sid),
            payload=payload,
            rationale=f"Stop run {entry.get('run_id')} of {card.card_key}",
        )
        return execute_action(action, settings=settings, transport=transport)

    probe = send("GET", PF_SESSION, {})
    body = probe.get("body")
    found = body.get("status") if probe.get("ok") and isinstance(body, dict) else None
    if not (isinstance(found, str) and found.strip()):
        # An unread status may be an accepted plan. Nothing was changed, so this
        # is not an attempted stop (no ``steps``).
        return False, "upstream_unconfirmed", {"status_code": probe.get("status_code", 0)}
    if found in _PLAN_ACCEPTED:
        detail = _PLAN_KEPT.format(found)
        return False, "upstream_refused", {"status_code": 409, "body": {"detail": detail}}
    reason = f"Stopped from CFactory: run {entry.get('run_id')} of {card.card_key}"
    payload = {"actor": "cfactory", "reason": reason}
    relay = send("POST", PF_SESSION_DISCARD, {**payload, "stop_run": True})
    if _lacks_field(relay, "stop_run"):  # the 422 wrote nothing
        relay = send("POST", PF_SESSION_DISCARD, {**payload, "expected_status": found})
    if relay.get("ok"):
        return True, None, relay
    return _discard_refused(relay, found)


def stop_stage(  # noqa: PLR0913 — the identity, audit callback and transport settings
    store: CardStore,
    card: Card,
    stage: Stage,
    run_id: object,
    expected_revision: object,
    *,
    repository_id: object,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    on_reserve: Callable[[Session, Card], None] | None = None,
    mark_ended: bool = False,
) -> dict[str, Any]:
    """Stop exactly one attempt of ``stage``.

    ``mark_ended`` (#696) is a person saying the run is over: the stop is still sent
    first, and only when it is not confirmed is the stage written ``stopped``
    (see :func:`_mark_blocker`). A stopped run whose end the factory reported takes
    that result (outcome ``ended``).

    The stop is reserved in one locked write BEFORE any upstream request, so two
    callers cannot both relay it and a caller holding an old revision stops
    nothing. Returns ``{outcome, reason, detail, revision, service, relay}``. A
    refusal (``outcome == "refused"``) wrote nothing and called nothing, except
    ``upstream_refused``: the upstream refused (409, or a PFactory too old for
    ``expected_status``), the reservation is taken back and ``detail`` says why.
    """
    verdict: tuple[str, dict[str, Any] | None] = ("run_not_found", None)
    before: dict[str, Any] = {}

    def reserve(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        nonlocal verdict, before
        entry = before = _entry(runs, stage.value)
        verdict = _reserve_stop(entry, run_id, expected_revision, repository_id, mark_ended)
        if verdict[1] is None:
            return None
        if verdict[0] == "ended":
            # Written past :func:`_merge_run`, like :func:`_release_stop`.
            revision = int(entry.get("revision") or 0) + 1
            taken = {**entry, **verdict[1], "revision": revision}
            if entry.get("reran"):
                taken["detail"] = _noted(entry, taken["detail"])
            runs[stage.value] = taken
            return runs, _fields_after_stop(runs, verdict[1]["status"])
        runs[stage.value] = _merge_run(entry, verdict[1])
        return runs, ({"status": "blocked"} if verdict[0] == "stopped" else {})

    reserved = store.update_stage_runs(card.card_key, reserve, on_update=on_reserve)
    if reserved is None or verdict[1] is None:
        return {
            "outcome": "refused",
            "reason": verdict[0],
            "revision": expected_revision,
            "service": None,
            "relay": None,
        }
    entry = _runs(reserved)[stage.value]
    reason: str | None = None
    detail: str | None = None
    relay: dict[str, Any] | None = None
    if verdict[0] == "relay" and _send_window_over(entry.get("stop_relay_at")):
        reason = "upstream_unconfirmed"  # reserved too long ago to send safely
    elif verdict[0] == "relay":
        stopped, reason, relay = _relay_stop(
            card, entry, settings=settings or get_settings(), transport=transport
        )
        if stopped:
            _confirm_stop(store, card, stage, entry, reason)
        elif mark_ended and reason != "upstream_refused":
            detail = _mark_blocker(entry, reason, relay)
            if detail is None:
                note = f"marked ended by a person; not confirmed by the factory: {reason}"
                _confirm_stop(store, card, stage, entry, note, on_reserve, marked_ended=True)
        elif reason == "upstream_refused":
            body = relay.get("body") if relay else None
            said = body.get("detail") if isinstance(body, dict) else None
            detail = said[:500] if isinstance(said, str) else None
            _release_stop(store, card, stage, entry, before)
        if reason == "no_upstream_id":
            detail = detail or _NO_ID_HELP.get(str(entry.get("service")))
    # A completion event may have settled this attempt while the relay was out,
    # and a subsequent dispatch may have moved it into history.
    after = store.get(card.card_key)
    found = find_run(after, stage, run_id, repository_id=repository_id) if after else None
    if found is not None:
        entry, _ = found
    outcome = "refused" if reason == "upstream_refused" else "stop_accepted"
    if verdict[0] == "ended":
        outcome = "ended"
    if entry.get("status") == STOPPED:  # another call may have confirmed it (#675)
        outcome = "stopped"
        # #696: a person's mark must not read as a confirmed stop.
        detail = "marked ended, not confirmed" if entry.get("marked_ended") else None
    return {
        "outcome": outcome,
        "reason": reason,
        "detail": detail,
        "marked": bool(entry.get("marked_ended")),
        "revision": entry.get("revision"),
        "service": entry.get("service"),
        "relay": relay,
    }


# ── Change a plan that waits for approval (#723) ──────────────────────────────

# How long a revise holds the attempt when nothing gives it back: an issue write and
# two calls to PFactory of at most 10 s each fit in it.
_REVISE_LEASE_S = 120


def _revising(entry: dict[str, Any], *, spare: int = 0) -> str | None:
    """The id of the revise that holds this attempt for ``spare`` more seconds."""
    marker = entry.get("revising")
    if not isinstance(marker, dict):
        return None
    try:
        since = datetime.fromisoformat(str(marker.get("at")))
    except ValueError:
        return None
    age = (datetime.now(UTC) - since).total_seconds()
    return str(marker.get("id")) if age < _REVISE_LEASE_S - spare else None


def holds_revise(card: Card, revise_id: str) -> bool:
    """Whether this revise still holds the plan, with time left for one send."""
    entry = _entry(_runs(card), Stage.PLAN.value)
    return entry.get("status") == DISPATCHED and _revising(entry, spare=15) == revise_id


def _revise_refusal(  # noqa: PLR0911 — one return per reason
    entry: dict[str, Any], run_id: object, expected_revision: object, repository_id: object
) -> str | None:
    """Why this attempt cannot be revised, or None. The identity rules of a stop."""
    found = _find(entry, repository_id, run_id)
    if found is None:
        return "run_not_found"
    status = entry.get("status")
    if not found[1] or status in (DONE, FAILED, STOPPED):
        return "already_terminal"
    if status == STOPPING:
        return "stop_in_progress"
    if _revising(entry):
        return "revise_in_progress"
    if type(expected_revision) is not int or entry.get("revision") != expected_revision:
        return "revision_mismatch"
    if status != DISPATCHED:
        return "not_waiting"
    return None if _session_id(entry) else "no_upstream_id"


def revise_blocker(card: Card, run_id: object, repository_id: object) -> str | None:
    """Why a revise of this attempt would be refused now, or None."""
    entry = _entry(_runs(card), Stage.PLAN.value)
    return _revise_refusal(entry, run_id, entry.get("revision"), repository_id)


def reserve_revise(
    store: CardStore,
    card: Card,
    *,
    run_id: object,
    expected_revision: object,
    repository_id: object,
) -> tuple[str | None, dict[str, Any] | None]:
    """Hold the plan attempt for one revise: ``(reason, None)`` or ``(None, entry)``.

    One locked write, so a stop and a second revise cannot run beside it. It raises
    the revision: a stop that names the plan as it was before cannot hit the new one.
    """
    reason: str | None = "run_not_found"
    marker = {"id": uuid4().hex, "at": datetime.now(UTC).isoformat()}

    def reserve(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        nonlocal reason
        entry = _entry(runs, Stage.PLAN.value)
        reason = _revise_refusal(entry, run_id, expected_revision, repository_id)
        if reason is not None:
            return None
        runs[Stage.PLAN.value] = _merge_run(entry, {"revising": marker})
        return runs, {}

    held = store.update_stage_runs(card.card_key, reserve)
    if held is None or reason is not None:
        return reason or "run_not_found", None
    return None, _entry(_runs(held), Stage.PLAN.value)


def release_revise(store: CardStore, card_key: str, revise_id: str) -> None:
    """Give the attempt back, whatever it became meanwhile. Not another revise's hold."""

    def release(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        entry = _entry(runs, Stage.PLAN.value)
        marker = entry.get("revising")
        if not isinstance(marker, dict) or marker.get("id") != revise_id:
            return None
        runs[Stage.PLAN.value] = {k: v for k, v in entry.items() if k != "revising"}
        return runs, {}

    store.update_stage_runs(card_key, release)


def card_plan_version(
    plan_version: object, description: str | None, issue_ref: str | None = None
) -> str | None:
    """An id of the plan, the card text and its linked issue, or None without the first."""
    if not (isinstance(plan_version, str) and plan_version):
        return None
    return hashlib.sha256(json.dumps([plan_version, description, issue_ref]).encode()).hexdigest()


def _plan_call(  # noqa: PLR0913 — one HTTP step and the transport settings
    card: Card,
    entry: dict[str, Any],
    method: str,
    endpoint: str,
    payload: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    action = PreparedAction(
        kind="revise_plan",
        correlation_key=card.correlation_key or card.card_key,
        target_service=Service.PFACTORY.value,
        method=method,
        endpoint=endpoint.format(sid=quote(str(_session_id(entry)), safe="")),
        payload=payload,
        rationale=f"Change the waiting plan of {card.card_key}",
    )
    return execute_action(action, settings=settings, transport=transport)


def read_plan(
    card: Card,
    entry: dict[str, Any],
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any] | None:
    """The PFactory session of this attempt, or None when it cannot be read."""
    probe = _plan_call(card, entry, "GET", PF_SESSION, {}, settings=settings, transport=transport)
    body = probe.get("body")
    if not (probe.get("ok") and isinstance(body, dict)):
        return None
    status = body.get("status")
    return body if isinstance(status, str) and status.strip() else None


def send_revision(
    card: Card,
    entry: dict[str, Any],
    plan_version: str,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    """Send the card's text over ``plan_version`` of its waiting plan, once.

    ``outcome`` is ``revised`` only when PFactory says so, ``card_only`` when it
    says the plan is another version, and ``unconfirmed`` for everything else.
    """
    payload = {"text": _brief(card), "expected_version": plan_version}
    relay = _plan_call(
        card, entry, "POST", PF_SESSION_PROCESS, payload, settings=settings, transport=transport
    )
    body = relay.get("body")
    body = body if isinstance(body, dict) else {}
    said, version = body.get("detail"), body.get("plan_version")
    outcome = "unconfirmed"
    if relay.get("ok") and body.get("status") == "processed" and isinstance(version, str):
        outcome = "revised" if version else outcome
    elif relay.get("status_code") == HTTPStatus.CONFLICT and isinstance(said, dict):
        outcome = "card_only" if said.get("code") == "plan_mismatch" else outcome
    return {
        "outcome": outcome,
        "plan_version": version if outcome == "revised" else None,
        "status_code": int(relay.get("status_code") or 0),
        "reason": "plan_mismatch" if outcome == "card_only" else None,
        "detail": said[:500] if isinstance(said, str) else None,
    }


def _confirm_stop(  # noqa: PLR0913 — the two extra values are one mark (#696)
    store: CardStore,
    card: Card,
    stage: Stage,
    reserved: dict[str, Any],
    detail: str | None,
    on_update: Callable[[Session, Card], None] | None = None,
    **extra: Any,
) -> None:
    """Write ``stopped`` for the reserved attempt in ONE locked call, re-checking
    that it is still that attempt and still ``stopping`` (a completion event may
    have settled it first, and then there is nothing to write)."""

    def confirm(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        entry = _entry(runs, stage.value)
        if entry.get("run_id") != reserved.get("run_id") or entry.get("status") != STOPPING:
            return None
        runs[stage.value] = _merge_run(entry, {"status": STOPPED, "detail": detail, **extra})
        return runs, {"status": "blocked"}

    store.update_stage_runs(card.card_key, confirm, on_update=on_update)


def _fields_after_stop(runs: dict[str, Any], status: str) -> dict[str, Any]:
    """The card status once one stage leaves a stop state as ``done``/``failed``."""
    runs = _answered(runs)
    if status == FAILED:
        return {"status": "blocked"}
    if status != DONE or any(_entry(runs, s.value).get("status") in _STOP_STATES for s in SEQUENCE):
        return {}  # with another stage stopping or stopped the card stays ``blocked``
    if _holds_refused(runs):
        return {"status": "blocked"}
    owed = any(_entry(runs, s.value).get("status") in _PENDING for s in SEQUENCE)
    return {"status": "in_progress" if owed else "done"}


def _release_stop(
    store: CardStore,
    card: Card,
    stage: Stage,
    reserved: dict[str, Any],
    before: dict[str, Any],
) -> None:
    """Take back a reservation the upstream refused (#675).

    Only when this call moved the attempt out of ``dispatched``: a retry of a stop
    already ``stopping`` stays so, as an earlier relay may have been accepted; only
    its first-request time is cleared (#696). A
    completion event that arrived meanwhile wrote ``stopped``; the attempt then
    takes the ``done``/``failed`` the work item reported. Written past
    :func:`_merge_run`, whose guard drops any move out of a stop state.
    """

    def release(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        entry = _entry(runs, stage.value)
        mine = ("run_id", "stop_relay_at")
        if any(entry.get(k) != reserved.get(k) for k in mine):
            return None
        ended = entry.get("ended")
        # #696: a refusal says the run is alive, so the 15 minutes start again.
        clock = {"stop_requested_at": None}
        if before.get("status") != DISPATCHED:
            runs[stage.value] = {**entry, **clock}
            return runs, {}
        if entry.get("status") == STOPPING:
            update = {"status": DISPATCHED, "detail": before.get("detail")}
        elif entry.get("status") == STOPPED and ended:
            status = FAILED if is_failure_or_stuck(ended) else DONE
            update = {"status": status, "detail": ended}
        else:
            return None  # another call's confirmed stop stands
        if entry.get("reran"):
            update["detail"] = _noted(entry, update["detail"])
        runs[stage.value] = {
            **entry,
            **update,
            **clock,
            "revision": int(entry.get("revision") or 0) + 1,
        }
        return runs, _fields_after_stop(runs, str(update["status"]))

    store.update_stage_runs(card.card_key, release)


# What an event's work-item slice says for a stage in each recorded state.
_RECORD_SLICE = {DISPATCHED: "running", DONE: "completed", FAILED: "failed"}


def _polled_status(runs: dict[str, Any]) -> dict[str, Any]:
    """The card status an event would leave, from every stage record (#673).

    The poll lists one stage, so the slices :func:`card_status_for` reads are made
    from the records. A dispatch the upstream refused has no task, so no slice.
    """
    slices: dict[str, ServiceState] = {}
    states: set[Any] = set()
    runs = _answered(runs)
    for stage in SEQUENCE:
        entry = _entry(runs, stage.value)
        state = entry.get("status")
        states.add(state)
        if state in _RECORD_SLICE and (state != FAILED or entry.get("dispatched_at")):
            slices[STAGE_SERVICE[stage].value] = ServiceState(
                task_id=stage.value, status=_RECORD_SLICE[state]
            )
    if states & set(_STOP_STATES):
        return {}  # a stop owns the card status
    item = WorkItem(correlation_key="records").model_copy(update=slices)
    status = card_status_for(
        item, remaining=bool(states & set(_PENDING)), refused=_holds_refused(runs)
    )
    return {"status": status} if status else {}


def _write_polled_status(store: CardStore, card: Card) -> None:
    """Set :func:`_polled_status` again, after an advance wrote its own (#673)."""

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        fields = _polled_status(runs)
        return (runs, fields) if fields else None

    store.update_stage_runs(card.card_key, mutate)


def _reported_since(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
    """Whether this stage's service reported after this attempt was sent (#700)."""
    try:
        sent = datetime.fromisoformat(str(entry.get("dispatched_at")))
    except ValueError:
        return False
    service = STAGE_SERVICE[stage]
    project = entry.get("upstream_project")
    if service is Service.AIFACTORY:  # its task id is ``project:spec``
        head, colon, _ = str(entry.get("upstream_id")).partition(":")
        project = head if colon else project
    return any(
        e.service == service
        and e.phase != "worker"  # a heartbeat leaves the old status standing
        and e.task_id == str(entry.get("upstream_id"))
        and e.project_id in (None, project)
        and e.updated_at
        and e.updated_at >= sent
        for e in item.timeline
    )


def _other_task(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
    """Whether the stage's slice is about a task this attempt never sent (#737).
    An attempt with no recorded id cannot be told apart, so it is not one."""
    slice_ = getattr(item, STAGE_SERVICE[stage].value)
    reported = getattr(slice_, "task_id", None)
    if _unnamed(entry):  # #763: its own report names it first, by the build's key
        return bool(reported)
    sent = {entry.get("upstream_id"), entry.get("listed_id")} - {None, ""}
    if not sent or not reported:
        return False
    # Only TFactory records a project; the list blanks it when two projects hold the id.
    project = entry.get("upstream_project")
    return reported not in sent or bool(
        project and slice_.extra.get("project_id") not in (None, "", project)
    )


def _still_waits(entry: dict[str, Any]) -> bool:
    """A queued stage nothing has sent (#737): no report about it is the card's.

    A press or a claim may have reached the factory: that report can be ours.
    """
    return entry.get("status") == QUEUED and not (entry.get("pressed") or entry.get("claimed_at"))


def _not_this_cards(item: WorkItem, runs: dict[str, Any], event: CompletionEvent) -> bool:
    """#737: whether an AIFactory or TFactory report is from another task than a
    finished stage's, or about a stage the card still waits to send."""
    stage = next((s for s in SEQUENCE if STAGE_SERVICE[s] is event.service), None)
    if stage is None:
        return False
    entry = _entry(runs, stage.value)
    if entry.get("status") == QUEUED:
        return _still_waits(entry)
    if entry.get("status") not in (DONE, FAILED):
        return False
    # The event names the task: a heartbeat leaves the slice's ids standing.
    name = event.service.value
    sent_by = getattr(item, name).model_copy(
        update={"task_id": event.task_id, "extra": {"project_id": event.project_id}}
    )
    return _other_task(item.model_copy(update={name: sent_by}), stage, entry)


def _ended_elsewhere(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
    """A finished run that reported on its own key, so ``item`` does not know of it
    (#763). A refused send has no run, so no ``dispatched_at``. A test with its own key
    always counts as one: the item may hold a verdict from before its late failure."""
    if entry.get("status") not in (DONE, FAILED) or not entry.get("dispatched_at"):
        return False
    if stage is Stage.TEST and entry.get("ref") not in (None, item.correlation_key):
        return True
    return not getattr(item, STAGE_SERVICE[stage].value).status


def _with_status(item: WorkItem, stage: Stage, status: str | None) -> WorkItem:
    """``item`` with the stage's slice reading ``status``."""
    name = STAGE_SERVICE[stage].value
    slice_ = getattr(item, name).model_copy(update={"status": status})
    return item.model_copy(update={name: slice_})


def _log_ignored(card_key: str, item: WorkItem, stage: Stage, entry: dict[str, Any]) -> None:
    """Say why a report left an attempt in flight (#737): nothing else shows it."""
    if entry.get("status") in (DISPATCHED, STOPPING) and _other_task(item, stage, entry):
        logger.info(
            "card %s %s: ignored a report from task %s, sent %s",
            sanitize_log(card_key),
            stage.value,
            sanitize_log(getattr(item, STAGE_SERVICE[stage].value).task_id or ""),
            sanitize_log(str(entry.get("upstream_id") or entry.get("listed_id"))),
        )


def _stale(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
    """Whether the stage's slice is about an earlier run, not this attempt (#700):
    a re-run keeps its task id, and a discarded plan session still reports."""
    if _other_task(item, stage, entry):
        return True
    if entry.get("reran") or entry.get("adopted") or entry.get("resumed"):
        return not _reported_since(item, stage, entry)
    if stage is not Stage.PLAN:
        return False
    # #704: a session this attempt never sent is not about it, whatever key it came on.
    sent = entry.get("upstream_id") or entry.get("listed_id")
    reported = getattr(item.pfactory, "task_id", None)
    if sent and reported:
        return str(reported) != str(sent)
    history = entry.get("history")
    earlier = {
        _session_id(old)
        for old in (history if isinstance(history, list) else [])
        if isinstance(old, dict)
    } - {_session_id(entry), None}
    return bool(earlier) and item.pfactory.task_id in earlier


def _late_result(event: CompletionEvent | None, entry: dict[str, Any]) -> bool:
    """TFactory's verdict about this attempt, after another one settled it.

    A failure may follow a poll that read ``done`` (#716), but not a success that is
    newer. A success may follow a failure when TFactory tests the same task again
    (#767): it names the project, because a task id repeats across projects, and is
    newer. A newer failure of a failed test moves the time a success has to beat.
    """
    if event is None or event.task_id not in (entry.get("upstream_id"), entry.get("listed_id")):
        return False
    status, timed = entry.get("status"), bool(entry.get("verdict_at"))
    if is_failure_or_stuck(event.status):
        if event.project_id not in (None, entry.get("upstream_project")):
            return False
        # #779: TFactory names no run, so the accepted counts are the run's name.
        answered = f"{event.status}: {event.halt_reason}, accepted by "
        if entry.get("accepted") and str(entry.get("detail")).startswith(answered):
            return False
        if status == DONE:
            return _verify_failed(event) and (not timed or _newer(event, entry))
        # A test that failed before the time was kept gets it from its next failure.
        return status == FAILED and (_newer if timed else _sent_since)(event, entry)
    return (
        status == FAILED
        and event.project_id is not None
        and event.project_id == entry.get("upstream_project")
        and _sent_since(event, entry)
        and not event.untimed  # the time of arrival is not the time of the test
        and _newer(event, entry)
    )


def _newer(event: CompletionEvent, entry: dict[str, Any]) -> bool:
    """Whether ``event`` is from after the verdict that settled the test."""
    try:
        settled = datetime.fromisoformat(str(entry.get("verdict_at")))
    except ValueError:
        return False
    return event.updated_at is not None and event.updated_at > settled


def _verdict_at(
    stage: Stage, status: str, late: CompletionEvent | None, polled_at: datetime | None
) -> dict[str, Any]:
    """The time of the verdict on a test, for :func:`_newer`.

    A polled success has none: the verdict itself may still correct it (#716).
    """
    if stage is Stage.PLAN or (stage is Stage.CODE and status != FAILED):
        return {}
    # Another service's report times no verdict but the one it is about.
    if late is not None and late.service is not STAGE_SERVICE[stage]:
        late = None
    at = late.updated_at if late is not None else None
    if status == FAILED:
        at = at or polled_at or datetime.now(UTC)
    elif late is not None and late.untimed:
        at = None
    # #779: a newer failure is a new question, whatever a person accepted before.
    answered = {"accepted": None} if status == FAILED else {}
    return {"verdict_at": at.isoformat() if at else None, **answered}


def _reported_later(event: CompletionEvent | None, entry: dict[str, Any]) -> bool:
    """A newer end of a failed build: finished after all, delivered by hand
    (AIFactory#2666), or failed again, which moves the time a completion must beat."""
    return (
        event is not None
        and entry.get("status") == FAILED
        and event.service is Service.AIFACTORY
        and event.phase not in ("worker", "worker_progress")
        and is_terminal(event.status)
        and event.task_id == entry.get("upstream_id")
        and not event.untimed
        and _newer(event, entry)
    )


def _test_stays_failed(item: WorkItem, entry: dict[str, Any]) -> bool:
    """The item reads done from a result that is older than the failure (#767)."""
    if entry.get("status") != FAILED or not is_done(item.tfactory.status or ""):
        return False
    results = [
        e
        for e in item.timeline
        if e.service is Service.TFACTORY
        and is_done(e.status)
        and e.phase not in ("worker", "worker_progress")
        and e.task_id == item.tfactory.task_id
    ]
    return bool(entry.get("verdict_at")) and not any(_newer(e, entry) for e in results)


def _other_tasks_test(item: WorkItem, entry: dict[str, Any]) -> bool:
    """#716: the TFactory slice is not about the finished test's task."""
    reported = item.tfactory.task_id
    sent = entry.get("upstream_id") or entry.get("listed_id")
    if entry.get("status") != DONE or not sent or not item.tfactory.status:
        return False
    # No project on the slice is not the record's: the list blanks it when two
    # projects hold the id.
    return (
        not reported
        or reported not in (entry.get("upstream_id"), entry.get("listed_id"))
        or item.tfactory.extra.get("project_id") != entry.get("upstream_project")
    )


def _foreign_to_finished(item: WorkItem, entry: dict[str, Any]) -> bool:
    """Whether the PFactory slice is not from the session of a finished plan (#715)."""
    if entry.get("status") not in (DONE, FAILED):
        return False
    # An empty id names no session.
    return not item.pfactory.task_id or _stale(item, Stage.PLAN, entry)


def _tested(event: CompletionEvent, entry: dict[str, Any]) -> bool:
    """Whether ``event`` is TFactory's verdict on this test attempt's task. A
    message that only says done is not one: the poll asks for the rejects."""
    if _verdict(event) is None:
        return False
    sent = {entry.get("upstream_id"), entry.get("listed_id")} - {None, ""}
    return is_done(event.status) and (not sent or event.task_id in sent)


def _settle(  # noqa: PLR0913 — independent write options
    store: CardStore,
    card: Card,
    item: WorkItem,
    applied: list[str] | None = None,
    *,
    polled: bool = False,
    correlation_key: str | None = None,
    late: CompletionEvent | None = None,
    polled_at: datetime | None = None,
    event: CompletionEvent | None = None,
) -> Card:
    """Move every in-flight stage record to its terminal state from the timeline.

    The work-item slice IS the truth about whether a stage finished; this only
    projects it onto the card's dispatch record so the sequence knows what is left.
    If supplied, ``applied`` is filled with the stages this write settled.
    ``polled`` sets the card status in the same write (:func:`_polled_status`).
    """
    seen = _runs(card)

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        # Decided on the row's CURRENT records, under the lock: a stop reserved
        # after this event read the card must still be settled by it, or the run
        # would stay ``stopping`` for good (the event is not delivered twice).
        # Only the attempt this event's handler saw: a replacement that appeared
        # since is not what the event is about (the revision may differ).
        changed, card_fields = False, {}
        if applied is not None:
            applied.clear()
        for stage in SEQUENCE:
            entry = runs.get(stage.value)
            status = getattr(item, STAGE_SERVICE[stage].value).status
            if not isinstance(entry, dict) or not status:
                continue
            # #700: the slice may also still hold an earlier run; a poll checks that itself.
            if entry.get("run_id") != seen.get(stage.value, {}).get("run_id") or (
                not polled and _stale(item, stage, entry)
            ):
                _log_ignored(card.card_key, item, stage, entry)
                continue
            update = None
            # #696: a marked run may report after all: keep it for a person to take.
            unheard = entry.get("marked_ended") and not entry.get("ended")
            if entry.get("status") == STOPPING or (entry.get("status") == STOPPED and unheard):
                # A stop in progress ends only when the upstream really ended (done
                # or failed); ``stuck`` is not an end, so it stays ``stopping``.
                if is_terminal(status):
                    detail = f"upstream ended: {status}"
                    update = {"status": STOPPED, "detail": detail, "ended": status}
                    card_fields = {"status": "blocked"}
            elif entry.get("status") != DISPATCHED and not (
                (stage is Stage.TEST and _late_result(late, entry))
                or (stage is Stage.CODE and _reported_later(event, entry))
            ):
                continue
            elif is_failure_or_stuck(status):
                extra = getattr(item, STAGE_SERVICE[stage].value).extra
                # AIFactory sends no ``outcome``; its reason is the only why there is.
                told = extra.get("outcome") or stage is Stage.CODE
                reason = extra.get("halt_reason") if told else None
                update = {"status": FAILED, "detail": f"{status}: {reason}" if reason else status}
            # #779: a listed or relayed "done" test has not had its rejects checked.
            elif is_done(status) and (
                stage is not Stage.TEST or polled or event is None or _tested(event, entry)
            ):
                update = {"status": DONE, "detail": status}
            if update:
                update |= _verdict_at(stage, update["status"], late or event, polled_at)
                runs[stage.value] = _merge_run(entry, update)
                changed = True
                if applied is not None:
                    applied.append(stage.value)
        if polled:
            card_fields.update(_polled_status(runs))
        return (runs, card_fields) if changed else None

    written = store.update_stage_runs(card.card_key, mutate, correlation_key=correlation_key)
    return written or card


def _advance(
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None,
    transport: httpx.BaseTransport | None,
    on_dispatch: Callable[[str, dict[str, Any]], None] | None,
) -> Card:
    """Dispatch the next queued stage once the previous one has landed.

    There is no new orchestrator: a sequence advances on the SAME completion event
    that already threads the work-item timeline, which is why this is called from
    :func:`apply_status` and nowhere else.
    """
    runs = _answered(_runs(card))  # a press with no answer is never sent from here (#713)
    states = {s: _entry(runs, s.value).get("status") for s in SEQUENCE}
    if DISPATCHED in states.values():
        return card  # a stage is still in flight — nothing to advance yet
    if any(state in _STOP_STATES for state in states.values()):
        return card  # a stopped card waits for a person; nothing dispatches itself
    if FAILED in states.values():
        # A failed stage stops the sequence and blocks the card. Remaining stages
        # stay QUEUED so re-running `run` resumes rather than restarting.
        written = store.update_stage_runs(
            card.card_key,
            lambda runs: (runs, {"status": "blocked"}),
            correlation_key=card.correlation_key,
        )
        return written or card
    nxt = next((s for s in SEQUENCE if states[s] == QUEUED), None)
    if nxt is None:
        return card
    result = dispatch_stage(
        store, card, nxt, settings=settings, transport=transport, advancing=True
    )
    if result.pop("unclaimed", False):
        return store.get(card.card_key) or card  # another caller has it
    if on_dispatch is not None:
        on_dispatch(card.card_key, {**result, "tenant_id": card.tenant_id})  # #679: its owner
    return store.get(card.card_key) or card


# A build is handed over within minutes of its end; after this the card says it was not.
_ADOPT_WAIT = timedelta(minutes=15)
_NOT_STARTED = (
    "AIFactory reported no test run for this build. Check the hand-over in AIFactory;"
    " to test it from here, stop this stage and press Test"
)
_ADOPTED = "started by AIFactory"


def _hands_over(stage: Stage, body: Any) -> bool:
    """Whether the build's intake answer says AIFactory starts its test (#763)."""
    return stage is Stage.CODE and isinstance(body, dict) and body.get("tfactory_handoff") is True


def _awaits_handed_over(runs: dict[str, Any]) -> bool:
    """Whether the test AIFactory starts for the current build is still to be adopted (#763).

    False once this build had a test attempt, an adopted one included: a person who
    stopped that one and presses Test gets a run of their own.
    """
    code, test = _entry(runs, Stage.CODE.value), _entry(runs, Stage.TEST.value)
    if code.get("status") != DONE or not code.get("hands_over"):
        return False
    if test.get("status") == QUEUED and not _still_waits(test):
        return False  # a send of it may be on its way
    built = str(code.get("dispatched_at"))
    attempts = [test, *(h for h in test.get("history") or [] if isinstance(h, dict))]
    return all(str(a.get("dispatched_at") or "") < built for a in attempts)


def _adopt_test(store: CardStore, card: Card) -> dict[str, Any]:
    """Take over the test AIFactory starts for the build it just finished (#763).

    A send of our own would be a second paid run. TFactory's project is not known yet,
    so there is no ``upstream_id``: a spec id alone may be another project's run, and a
    stop must not reach that. :func:`_name_adopted` fills both in.
    """
    adopted, seen = False, _entry(_runs(card), Stage.TEST.value)

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        nonlocal adopted
        code, test = _entry(runs, Stage.CODE.value), _entry(runs, Stage.TEST.value)
        spec_id = str(code.get("upstream_id") or "").rpartition(":")[2]
        same = all(test.get(k) == seen.get(k) for k in ("run_id", "status"))
        if not same or not _awaits_handed_over(runs) or not spec_id:
            return None  # stopped, sent or replaced since it was read
        queued = test.get("status") == QUEUED and test.get("run_id")
        fields = {
            "run_id": test["run_id"] if queued else str(uuid4()),
            "service": Service.TFACTORY.value,
            "status": DISPATCHED,
            "adopted": True,
            "adopted_at": datetime.now(UTC).isoformat(),
            # The run may have ended before the card learned of the build.
            "dispatched_at": code.get("dispatched_at"),
            "ref": code.get("ref"),
            "listed_id": spec_id,
            "upstream_id": None,
            "upstream_project": None,
            "repository_id": code.get("repository_id"),
            "detail": _ADOPTED,
        }
        merged = _merge_run(test, fields)
        if merged is None:
            return None  # a stop is on its way
        adopted = True
        runs[Stage.TEST.value] = merged
        return runs, {"status": "in_progress"}

    store.update_stage_runs(card.card_key, mutate)
    return {
        "dispatched": adopted,
        "ok": adopted,
        "stage": Stage.TEST.value,
        "target_service": Service.TFACTORY.value,
        "status_code": 0,  # nothing was sent
        "reason": _ADOPTED if adopted else "superseded: the stage changed; read the card again",
        "correlation_key": card.correlation_key,
        **({} if adopted else {"unclaimed": True}),  # read by _advance
    }


def _unnamed(entry: dict[str, Any]) -> bool:
    """An adopted test whose TFactory project is not known yet (#763)."""
    return bool(entry.get("adopted")) and not entry.get("upstream_project")


def _name_adopted(store: CardStore, card: Card, project: str) -> Card | None:
    """The card once its adopted test has the TFactory project its run was seen in
    (#763), or None when the attempt was replaced or named otherwise since it was read.

    The revision stays, as in :func:`_held`: a person's stop is not refused for it.
    """
    seen = _entry(_runs(card), Stage.TEST.value)

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        entry = _entry(runs, Stage.TEST.value)
        if not _unnamed(entry) or entry.get("run_id") != seen.get("run_id"):
            return None
        detail = _ADOPTED if entry.get("detail") == _NOT_STARTED else entry.get("detail")
        named = {"upstream_id": entry["listed_id"], "upstream_project": project}
        runs[Stage.TEST.value] = {**entry, **named, "detail": detail}
        return runs, {}

    after = store.update_stage_runs(card.card_key, mutate) or store.get(card.card_key)
    entry = _entry(_runs(after), Stage.TEST.value) if after else {}
    same = entry.get("run_id") == seen.get("run_id") and entry.get("upstream_project") == project
    return after if same else None


def _claim(
    store: CardStore, card: Card, stage: Stage, claim: dict[str, Any], advancing: bool
) -> Card | dict[str, Any]:
    """Reserve the send of ``stage``, or the result saying why not to send (#673).

    One locked write, taken by every send. The entry must be as ``card`` saw it,
    and is marked ``claimed_at``; the claim lapses like a stop relay's. A queued
    attempt keeps its revision. Any other send first records ``claim`` as a queued
    attempt, ``pressed`` so that no event sends it again (#713). An ``advancing``
    send also checks the rest of the sequence. Returns the card to send from.
    """
    seen = _entry(_runs(card), stage.value)
    queued = seen.get("status") == QUEUED and bool(seen.get("run_id"))
    refusal: dict[str, Any] | None = {
        "dispatched": False,
        "ok": False,
        "stage": stage.value,
        "status_code": 0,
        "reason": "superseded: the stage changed while it was being dispatched",
    }

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        nonlocal refusal
        entry = _entry(runs, stage.value)
        if _sending(entry):
            refusal = _refused(_being_sent(card, stage), stage)
            return None
        if any(entry.get(k) != seen.get(k) for k in ("status", "run_id", "revision")):
            return None
        if advancing and _sequence_blocks(_answered(runs), stage):
            return None
        if not queued:
            first = {**claim, "status": QUEUED, "detail": None, "pressed": True}
            merged = _merge_run(entry, first)
            if merged is None:  # a stop relay is in flight
                return None
            entry = {**merged, "revision": 0}  # the answer's write makes it 1
        refusal = None
        runs[stage.value] = {**entry, "claimed_at": datetime.now(UTC).isoformat()}
        return runs, {}

    # An advance comes from an event: a card re-keyed since it was read takes no send (#662).
    key = card.correlation_key if advancing else None
    written = store.update_stage_runs(card.card_key, mutate, correlation_key=key)
    if refusal is not None or written is None:
        return refusal or card
    return written


def _sequence_blocks(runs: dict[str, Any], stage: Stage) -> bool:
    """Whether the rest of the sequence forbids advancing into queued ``stage``:
    a stage in flight, failed or stopped, or an earlier one still queued."""
    states = [_entry(runs, s.value).get("status") for s in SEQUENCE]
    if QUEUED in states[: SEQUENCE.index(stage)]:
        return True
    return any(state in (DISPATCHED, FAILED, *_STOP_STATES) for state in states)


def _holds_refused(runs: dict[str, Any], item: WorkItem | None = None) -> bool:
    """Whether a stage's dispatch was refused and the card still waits on it (#689).

    A refused attempt is ``failed`` with no ``dispatched_at``. A later stage sent
    anyway means a person went past it, unless a queued stage is left with nothing
    running: that one never starts behind a failed stage.

    A send whose answer was lost looks the same. It is told apart in one case only:
    ``item`` has a status for the stage's service and no attempt of the stage was
    ever dispatched, so the report can be of no earlier attempt.
    """
    entries = [_entry(runs, s.value) for s in SEQUENCE]
    states = [e.get("status") for e in entries]
    stalled = QUEUED in states and DISPATCHED not in states
    return any(
        e.get("status") == FAILED
        and not e.get("dispatched_at")
        and (stalled or not any(x.get("dispatched_at") for x in entries[i + 1 :]))
        and not (item and _reported_unsent(item, stage, e))
        for i, (stage, e) in enumerate(zip(SEQUENCE, entries, strict=True))
    )


def _reported_unsent(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
    """Whether ``stage``'s service reports on a stage that no attempt ever dispatched."""
    if not getattr(item, STAGE_SERVICE[stage].value).status:
        return False
    # shortcut: history keeps five attempts; keep a flag if a stage is retried more.
    history = entry.get("history") or []
    return not any(isinstance(a, dict) and a.get("dispatched_at") for a in history)


def card_status_for(
    item: WorkItem, *, remaining: bool = False, refused: bool = False
) -> str | None:
    """Map a work item's live PARR state onto the card status enum.

    The card contract has five columns and gains none here, so PARR's richer
    lifecycle (planned -> building -> verifying -> verdict) collapses onto them
    honestly: anything in flight is ``in_progress``, a failed or stuck stage is
    ``blocked``, and only a *verdict* is ``done``. ``None`` when the item carries
    no stage state at all.

    ``remaining`` says the card still owes later stages (see
    :func:`pending_stages`). A finished stage is then NOT a verdict — a sequenced
    card that flashed ``done`` the moment planning finished and then walked itself
    back when coding started would simply be lying to the board. A finished PLAN
    is never a verdict either, sequence or no sequence: the build comes next.

    ``refused`` says a stage could not be sent (:func:`_holds_refused`). The card
    is ``blocked`` then, whatever the slices say.
    """
    if refused:
        return "blocked"
    for attr in _STAGE_ORDER:
        status = getattr(item, attr).status
        if not status:
            continue
        if is_failure_or_stuck(status):
            return "blocked"
        if is_done(status):
            return "in_progress" if remaining or attr == "pfactory" else "done"
        return "in_progress"
    return None


def _card_for_event(cards: CardStore, key: str, event: CompletionEvent | None) -> Card | None:
    """The card an event settles (#583 D4), or None when it cannot be told.

    Cards in different repositories can share one key. A live card that owns the
    event (its dispatch ref matches and no claimant elsewhere matches too) wins;
    with no live match the oldest live card is chosen only when every claimant
    sits in one verifiable repository (or is alone), as before.
    """
    live = cards.list_by_correlation_key(key)
    if not live:
        return None
    every = card_scope.claimants(cards, key)
    # The two reads are separate queries: a card re-keyed between them is still judged.
    seen = set(map(card_scope.card_id, every))
    every += [c for c in live if card_scope.card_id(c) not in seen]
    repos = {card_scope.card_id(c): card_scope.effective_repository_id(cards, c) for c in every}
    if event is not None and any(card_scope.matches_event(c, event) for c in live):
        for card in live:
            mine = card_scope.card_id(card)
            others = [(o, repos[i]) for o in every if (i := card_scope.card_id(o)) != mine]
            if card_scope.owns_event(card, event, others, repos[mine]):
                return card
    else:
        shared = set(repos.values())
        if len(every) == 1 or (len(shared) == 1 and None not in shared):
            return live[0]
    logger.warning("no card settled for shared correlation key %s", sanitize_log(key))
    return None


def _run_holders(
    cards: CardStore, event: CompletionEvent | None, settings: Settings | None
) -> list[Card]:
    """The cards of the event's tenant that hold its run (#704, #763)."""
    stage = STAGE_FOR_SERVICE.get(event.service.value) if event else None
    if event is None or stage is None or not event.task_id:
        return []
    # The relay socket without an org binding passes an unscoped store: never search
    # across tenants. It becomes ``default``; a scoped store is unchanged.
    if (settings or get_settings()).multi_tenant:
        cards = cards.scoped(cards.tenant)
    holders = cards.list_by_stage_run(stage.value, event.task_id)
    if stage is not Stage.TEST:
        return holders
    return [card for card in holders if _holds_test(_entry(_runs(card), stage.value), event)]


def _holds_test(entry: dict[str, Any], event: CompletionEvent) -> bool:
    """Whether a test attempt with the event's id is the event's run.

    A TFactory id repeats across its projects: the project decides, or the build's key
    until the project of an adopted test is known (#763).
    """
    if not event.project_id or (entry.get("adopted") and entry["listed_id"] != event.task_id):
        return False
    if _unnamed(entry):
        return bool(entry["ref"] == event.correlation_key) and _sent_since(event, entry)
    return bool(entry.get("upstream_project") == event.project_id)


def _sent_since(event: CompletionEvent, entry: dict[str, Any]) -> bool:
    """Whether this very report is from after the attempt was sent, not a late one
    of an earlier run with the same id (#700, #763)."""
    try:
        sent = datetime.fromisoformat(str(entry.get("dispatched_at")))
    except ValueError:
        return False
    return event.updated_at is not None and event.updated_at >= sent


def _settle_by_run(  # noqa: PLR0913 — apply_status's own collaborators
    cards: CardStore,
    card: Card,
    item: WorkItem,
    event: CompletionEvent,
    *,
    settings: Settings | None,
    transport: httpx.BaseTransport | None,
    on_dispatch: Callable[[str, dict[str, Any]], None] | None,
) -> None:
    """Settle the stage of the card that sent the event's run (#704, #763).

    For a card not joined on the event's key: every service names a run by its own.
    """
    if event.phase in ("worker", "worker_progress"):
        return
    if event.service is Service.TFACTORY and is_done(event.status) and not event.outcome:
        return  # #763: a live message without the verdict; the event or the poll has it
    store = cards.scoped(card.tenant_id)
    stage, name = STAGE_FOR_SERVICE[event.service.value], event.service.value
    extra = {"outcome": event.outcome, "halt_reason": event.halt_reason}
    state = ServiceState(task_id=event.task_id, status=event.status, extra=extra)
    view = WorkItem(correlation_key=item.correlation_key).model_copy(update={name: state})
    entry = _entry(_runs(card), stage.value)
    again = entry.get("reran") or entry.get("adopted") or entry.get("resumed")
    if again and not _sent_since(event, entry):
        return
    applied: list[str] = []
    # ``polled``: the view holds one stage, so the status comes from the records.
    settled = _settle(store, card, view, applied, polled=True, late=_verdict(event), event=event)
    if stage.value not in applied:
        return
    _advance(store, settled, settings=settings, transport=transport, on_dispatch=on_dispatch)
    _write_polled_status(store, settled)


def _verify_failed(event: CompletionEvent) -> bool:
    return event.service is Service.TFACTORY and event.status.startswith("verify_failed")


def _verdict(event: CompletionEvent | None) -> CompletionEvent | None:
    """``event`` when it is TFactory's result: a failure, or an outcome ``success``."""
    if event is None or event.service is not Service.TFACTORY:
        return None
    if event.phase in ("worker", "worker_progress"):
        return None  # one worker's end is no verdict
    passed = is_done(event.status) and event.outcome == "success"
    return event if passed or is_failure_or_stuck(event.status) else None


def _event_card(  # noqa: PLR0913 — apply_status's own collaborators
    cards: CardStore,
    item: WorkItem,
    event: CompletionEvent | None,
    *,
    settings: Settings | None,
    transport: httpx.BaseTransport | None,
    on_dispatch: Callable[[str, dict[str, Any]], None] | None,
) -> Card | None:
    """The card :func:`apply_status` settles against the key's item, or None.

    A card that sent the run but is joined on another key is settled here.
    """
    holders = _run_holders(cards, event, settings)
    if event is not None and event.service is Service.TFACTORY and len(holders) == 1:
        [held] = holders
        if _unnamed(_entry(_runs(held), Stage.TEST.value)):
            named = _name_adopted(cards.scoped(held.tenant_id), held, str(event.project_id))
            if named is None:
                return None  # another attempt now; the poll settles what is left
            holders = [named]
    # With a holder on another key too, the key does not break the tie.
    keyed = bool(holders) and all(c.correlation_key == item.correlation_key for c in holders)
    if event is None or not holders or (keyed and event.service is not Service.PFACTORY):
        return _card_for_event(cards, item.correlation_key, event)
    # #704: the run alone decides, never the key. Two holders: nobody's. A
    # deleted holder counts, and the store refuses to write it.
    card = holders[0] if len(holders) == 1 else None
    if card is not None and card.correlation_key != item.correlation_key:
        _settle_by_run(
            cards,
            card,
            item,
            event,
            settings=settings,
            transport=transport,
            on_dispatch=on_dispatch,
        )
        return None  # settled from its own view; the key's item is not its
    return card


def apply_status(  # noqa: PLR0913
    cards: CardStore,
    item: WorkItem,
    *,
    event: CompletionEvent | None = None,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    on_dispatch: Callable[[str, dict[str, Any]], None] | None = None,
) -> Card | None:
    """Write a work item's live state back onto the card joined to it.

    Called from every completion-event ingress after the work item is updated.
    Settles the in-flight stage's dispatch record, advances an explicitly-driven
    sequence to its next stage, and then maps the status — which is why the status
    write-back keeps working across a sequence instead of only for a single stage.

    A no-op when no card is joined to this correlation key (the ordinary
    GitHub-issue case) and nothing changed. ``event`` picks the card when several
    share the key (``_card_for_event``); the card is then settled against its own
    scoped view of the item, never the runs of another repository's card.
    """
    card = _event_card(
        cards, item, event, settings=settings, transport=transport, on_dispatch=on_dispatch
    )
    if card is None or card.is_investigation:
        return None
    item = card_scope.scoped_item(cards, card, item)[0]  # unscoped: every claimant
    # #684: card keys repeat across tenants. Every read and write below is the card's tenant's.
    cards = cards.scoped(card.tenant_id)
    key = item.correlation_key
    settled = _settle(cards, card, item, correlation_key=key, late=_verdict(event), event=event)
    if settled.correlation_key != key:
        return None  # re-keyed since it was read: the event is no longer about it (#662)
    if event is not None:
        if event.service is Service.PFACTORY:
            # #715: a foreign session on a finished plan that settled nothing moves
            # nothing, not even through ``_advance``. The event names the session: a
            # heartbeat leaves the slice's id standing.
            sent_by = item.pfactory.model_copy(update={"task_id": event.task_id})
            view = item.model_copy(update={"pfactory": sent_by})
            foreign = _foreign_to_finished(view, _entry(_runs(settled), Stage.PLAN.value))
        else:
            foreign = _not_this_cards(item, _runs(settled), event)  # #737: the same
        if foreign and _runs(settled) == _runs(card):
            return None
    advanced = _advance(
        cards, settled, settings=settings, transport=transport, on_dispatch=on_dispatch
    )

    def status_for(runs: dict[str, Any]) -> str | None:
        runs = _answered(runs)
        owed = any(_entry(runs, s.value).get("status") in _PENDING for s in SEQUENCE)
        seen = item
        for stage in SEQUENCE:
            entry = _entry(runs, stage.value)
            # #715: a finished plan is not moved by a session it never sent either.
            # #737: and a stage still waiting to be sent has no result of its own.
            ended = (
                _foreign_to_finished(item, entry) if stage is Stage.PLAN else _still_waits(entry)
            )
            if ended or (entry.get("status") == DISPATCHED and _stale(item, stage, entry)):
                # #700: an earlier run's result must not block or finish the card.
                seen = _with_status(seen, stage, None if ended else "running")
            elif entry.get("accepted"):  # #779: the item still says rejected
                seen = _with_status(seen, stage, _RECORD_SLICE[DONE])
            elif (
                stage is Stage.TEST
                and entry.get("status") == DISPATCHED
                and is_done(item.tfactory.status or "")
            ):
                seen = _with_status(seen, stage, "running")  # #779: not checked yet
            elif (stage is Stage.TEST and _test_stays_failed(item, entry)) or (
                # An older "done" does not clear a build that failed since.
                stage is Stage.CODE
                and entry.get("status") == FAILED
                and is_done(item.aifactory.status or "")
            ):
                seen = _with_status(seen, stage, _RECORD_SLICE[FAILED])
            elif stage is Stage.TEST and _other_tasks_test(item, entry):
                # #716: another task on the key does not move a done test.
                seen = _with_status(seen, stage, _RECORD_SLICE[DONE])
            elif entry.get("status") in (DONE, FAILED) and _other_task(item, stage, entry):
                # #737: nor does it move a finished stage; the record stands.
                seen = _with_status(seen, stage, _RECORD_SLICE[entry["status"]])
            elif _ended_elsewhere(item, stage, entry):
                seen = _with_status(seen, stage, _RECORD_SLICE[entry["status"]])
        return card_status_for(seen, remaining=owed, refused=_holds_refused(runs, seen))

    status = status_for(_runs(advanced))
    if status is None or status == advanced.status:
        return advanced if advanced != card else None
    wrote = False

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        # Checked in the same locked call that writes the status, so a stop that
        # lands while this event is handled is not overwritten with ``done`` (#584).
        nonlocal wrote
        read = _answered(runs)
        if any(_entry(read, s.value).get("status") in _STOP_STATES for s in SEQUENCE):
            return None
        fresh = status_for(runs)  # the records may have changed since the read above
        if fresh is None:
            return None
        wrote = True
        return runs, {"status": fresh}

    updated = cards.update_stage_runs(card.card_key, mutate, correlation_key=key)
    if not wrote:
        return advanced if advanced != card else None
    return updated


# ── Settle from a poll (#673) ─────────────────────────────────────────────────

# How long a listed result must stand before polling acts on it. The event gets
# there first, and AIFactory lists a build as finished before its completion gate
# has decided.
# shortcut: a fixed wait; settle at once if the list ever says completion is decided.
_POLL_GRACE = timedelta(minutes=10)


def _listed_ids(card: Card, stage: Stage, entry: dict[str, Any]) -> set[str]:
    """Every id the upstream list may show this attempt under."""
    ids = {entry.get(k) for k in ("listed_id", "upstream_id", "ref")}
    if entry.get("adopted"):  # #763: its ``ref`` is the build's key, not a test's id
        return {str(entry["listed_id"])}
    # Attempts older than ``listed_id``: their key is ``af-``/``pf-`` plus the id.
    ref = str(entry.get("ref") or "")
    ids |= {ref.removeprefix("af-"), ref.removeprefix("pf-")}
    if STAGE_SERVICE[stage] is Service.TFACTORY:
        ids.add(card.card_key)  # sent as the ``spec_id``
    return {str(i) for i in ids if i}


def _fresh(entry: dict[str, Any], item: AdapterItem) -> bool:
    """Whether the listed result is from this attempt, not an earlier run of the id."""
    if item.service is Service.PFACTORY:
        return True  # every ingest is a new session id
    at = _result_time(item)
    try:
        sent = datetime.fromisoformat(str(entry.get("dispatched_at")))
    except ValueError:
        return False
    return at is not None and at > sent


def _result_time(item: AdapterItem) -> datetime | None:
    try:
        at = datetime.fromisoformat(item.result_at or "")
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _in_flight(cards: list[Card]) -> list[tuple[Card, Stage, dict[str, Any], set[str]]]:
    """``(card, stage, entry, listed ids)`` for every attempt in flight."""
    return [
        (card, stage, entry, _listed_ids(card, stage, entry))
        for card in cards
        for stage in SEQUENCE
        if (entry := _entry(_runs(card), stage.value)).get("status") in (DISPATCHED, STOPPING)
    ]


def _never_sent(attempt: dict[str, Any]) -> bool:
    """Whether no send of this attempt can have reached its upstream."""
    if attempt.get("status") not in (QUEUED, STOPPED):
        return False
    return not attempt.get("claimed_at") and not attempt.get("dispatched_at")


def _by_key(entry: dict[str, Any]) -> str:
    """What stands in :func:`_claims` for the project of an unnamed adopted test (#763)."""
    return f"build {entry.get('ref')}"


def _claims(
    rows: list[tuple[Card, bool]],
) -> dict[tuple[Service, str, str | None], set[tuple[str, str, Stage]]]:
    """Who may own a listed id: ``(service, id, project)`` -> the card stages.

    Every attempt on record counts, in flight or not: an old one can claim the id.
    A TFactory id repeats across its projects, so its claim is for one project
    (``None``: not recorded), and earlier sent attempts claim theirs too.
    """
    claims: dict[tuple[Service, str, str | None], set[tuple[str, str, Stage]]] = {}
    for card, _ in rows:
        for stage in SEQUENCE:
            if not (entry := _entry(_runs(card), stage.value)):
                continue
            service = STAGE_SERVICE[stage]
            attempts = [entry]
            if service is Service.TFACTORY:
                history = entry.get("history") or []
                # A test that was never sent owns nothing: keys repeat across tenants,
                # so it would block every project. Kept if an earlier send may have landed.
                if _never_sent(entry) and all(
                    a.get("dispatched_at") or _never_sent(a) for a in history
                ):
                    attempts = []
                attempts += [a for a in history if a.get("dispatched_at")]
            for attempt in attempts:
                project = attempt.get("upstream_project") if service is Service.TFACTORY else None
                if _unnamed(attempt):
                    project = _by_key(attempt)
                for i in _listed_ids(card, stage, attempt):
                    owners = claims.setdefault((service, i, project), set())
                    owners.add((card.tenant_id, card.card_key, stage))
    return claims


def _held(
    store: CardStore, card: Card, stage: Stage, entry: dict[str, Any], result: str | None
) -> bool:
    """Whether this attempt has listed ``result`` for all of ``_POLL_GRACE``.

    The first sighting is kept on the entry (``polled``); another result, or none,
    starts the wait again. The revision stays, so a person's stop is not refused.
    """
    if not result and not entry.get("polled"):
        return False
    now = datetime.now(UTC)
    since = now

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        nonlocal since
        current = _entry(runs, stage.value)
        if current.get("status") not in (DISPATCHED, STOPPING):
            return None
        if current.get("run_id") != entry.get("run_id"):
            return None
        seen = current.get("polled") or {}
        if result and (seen.get("run_id"), seen.get("result")) == (entry.get("run_id"), result):
            since = datetime.fromisoformat(seen["since"])
            return None
        if not result and not seen:
            return None
        polled = {"run_id": entry.get("run_id"), "result": result, "since": now.isoformat()}
        runs[stage.value] = {**current, "polled": polled if result else None}
        return runs, {}

    store.update_stage_runs(card.card_key, mutate)
    return bool(result) and now - since >= _POLL_GRACE


_WAITS_APPROVAL = "waits for you: read and approve the plan"
_WAITS_REVISION = "waits for you: the review found problems in the plan"
_WAITS_ANSWER = "waits for you: answer the coder's question in AIFactory"


def _plan_ended(store: CardStore, card: Card, entry: dict[str, Any], item: AdapterItem) -> bool:
    """Whether the plan is approved: that sends no event, so there is none to wait for (#762)."""
    _note_waiting(store, card, entry, item)
    return is_done(item.result)


def _note_waiting(store: CardStore, card: Card, entry: dict[str, Any], item: AdapterItem) -> None:
    """Say on the plan stage that it waits for a person, and for what (#762)."""
    note = None
    if item.status == "human_review" and not item.result:
        blocked = (item.review or {}).get("gates_passed") is False
        note = _WAITS_REVISION if blocked else _WAITS_APPROVAL
    if entry.get("detail") == note or entry.get("detail") not in (
        None,
        _WAITS_APPROVAL,
        _WAITS_REVISION,
    ):
        return

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        current = _entry(runs, Stage.PLAN.value)
        same = all(current.get(k) == entry.get(k) for k in ("run_id", "status", "detail"))
        if not same:
            return None
        runs[Stage.PLAN.value] = {**current, "detail": note}
        return runs, {}

    store.update_stage_runs(card.card_key, mutate)


def _note_question(
    store: CardStore, card: Card, stage: Stage, entry: dict[str, Any], item: AdapterItem
) -> None:
    """Say on the code stage that its build waits for an answer (#771)."""
    if stage is not Stage.CODE or not _fresh(entry, item):
        return
    paused = item.status == "human_review" and item.review_reason == "needs_input"
    # Its own field: the detail may hold a warning about the dispatch.
    note = _WAITS_ANSWER if paused else None
    if entry.get("waits_for") == note:
        return

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        current = _entry(runs, stage.value)
        if any(current.get(k) != entry.get(k) for k in ("run_id", "status")):
            return None
        runs[stage.value] = {**current, "waits_for": note}
        return runs, {}

    store.update_stage_runs(card.card_key, mutate)


def _find_adopted(
    cards: CardStore,
    card: Card,
    entry: dict[str, Any],
    found: list[AdapterItem],
    claims: dict[tuple[Service, str, str | None], set[tuple[str, str, Stage]]],
) -> Card:
    """The card, with the project of an adopted test once the list shows its run (#763)."""
    if not _unnamed(entry):
        return card
    store, spec_id = cards.scoped(card.tenant_id), str(entry["listed_id"])
    projects = {
        i.listed_project
        for i in found
        if i.correlation_key == entry.get("ref") and i.listed_project and _fresh(entry, i)
    }
    if projects:
        owners: set[tuple[str, str, Stage]] = set()
        for project in (*projects, None, _by_key(entry)):
            owners |= claims.get((Service.TFACTORY, spec_id, project), set())
        if len(projects) > 1 or owners - {(card.tenant_id, card.card_key, Stage.TEST)}:
            return card  # another card's attempt may own it
        return _name_adopted(store, card, str(projects.pop())) or card
    waited = datetime.now(UTC) - datetime.fromisoformat(entry["adopted_at"])
    if waited < _ADOPT_WAIT or entry.get("detail") == _NOT_STARTED:
        return card

    def mutate(runs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        current = _entry(runs, Stage.TEST.value)
        if current.get("status") != DISPATCHED or not _unnamed(current):
            return None
        runs[Stage.TEST.value] = {**current, "detail": _NOT_STARTED}
        return runs, {}

    return store.update_stage_runs(card.card_key, mutate) or card


def _with_rejects(
    view: WorkItem,
    card: Card,
    project: str | None,
    rejected: Callable[[Card, str, str], str | None] | None,
) -> WorkItem:
    """``view`` with a passed test reading as rejected (#779), when TFactory says so."""
    task_id, status = view.tfactory.task_id, view.tfactory.status
    if not (rejected and project and task_id and status and is_done(status)):
        return view
    reason = rejected(card, task_id, project)
    if not reason:
        return view
    extra = {"outcome": "success", "halt_reason": reason}
    slice_ = view.tfactory.model_copy(update={"status": TESTS_REJECTED, "extra": extra})
    return view.model_copy(update={"tfactory": slice_})


def accepted_runs(seen: Card, card: Card, actor: str) -> dict[str, Any] | None:
    """The stage records of a move to Done: a card with rejected tests is accepted (#779).

    ``seen`` is the card the person answered and ``card`` the locked one. None when
    there is nothing to accept; refused when the verdict changed in between.
    """
    before, entry = (_entry(_runs(c), Stage.TEST.value) for c in (seen, card))
    detail = str(entry.get("detail"))
    # Either one: a retry may have replaced the rejection the person answered.
    if not any(
        e.get("status") == FAILED and str(e.get("detail")).startswith(TESTS_REJECTED)
        for e in (before, entry)
    ):
        return None
    if any(before.get(k) != entry.get(k) for k in ("run_id", "status", "detail", "verdict_at")):
        raise DescriptionNotSavedError(
            "verdict_changed", "the test verdict changed; reload the card and retry"
        )
    said = {"status": DONE, "accepted": True, "detail": f"{detail}, accepted by {actor}"}
    return {**_runs(card), Stage.TEST.value: _merge_run(entry, said)}


def apply_polled(  # noqa: PLR0913 — the poll's collaborators, as apply_status
    cards: CardStore,
    items: list[AdapterItem],
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    on_dispatch: Callable[[str, dict[str, Any]], None] | None = None,
    rejected: Callable[[Card, str, str], str | None] | None = None,
) -> None:
    """:func:`apply_status` for results seen only in an upstream's task list.

    For when the completion event was lost. Only a card with a stage in flight is
    touched, and only by one unambiguous, final, fresh result for that stage that
    has stood for ``_POLL_GRACE``. An attempt dispatched before ``listed_id`` existed
    is settled, but nothing is dispatched after it. ``rejected`` asks TFactory about a
    passed test's rejects (#779); when it raises, the stage waits for the next poll.
    """
    settings = settings or get_settings()
    listed: dict[tuple[Service, str], list[AdapterItem]] = {}
    for item in items:
        listed.setdefault((item.service, item.task_id), []).append(item)
    if not listed:
        return
    rows = cards.stage_run_cards()  # soft-deleted too: their attempts still claim ids
    claims = _claims(rows)
    for card, stage, entry, ids in _in_flight([c for c, deleted in rows if not deleted]):
        service = STAGE_SERVICE[stage]
        found = [item for i in ids for item in listed.get((service, i), [])]
        project = None
        if service is Service.TFACTORY:
            # Only the row of the project the attempt was sent to can be its result.
            card = _find_adopted(cards, card, entry, found, claims)  # noqa: PLW2901
            entry = _entry(_runs(card), stage.value)  # noqa: PLW2901
            project = entry.get("upstream_project")
            if not project:
                continue
            found = [item for item in found if item.listed_project == project]
        if len(found) != 1:
            continue
        owners = claims.get((service, found[0].task_id, project), set())
        if project:  # an attempt with no recorded project could own the row too
            owners = owners | claims.get((service, found[0].task_id, None), set())
        if len(owners) > 1:
            continue
        store = cards.scoped(card.tenant_id)
        state = ServiceState(task_id=found[0].task_id, status=found[0].result)
        key = card.correlation_key or card.card_key
        view = WorkItem(correlation_key=key).model_copy(update={service.value: state})
        try:
            _note_question(store, card, stage, entry, found[0])
            result = found[0].result if _fresh(entry, found[0]) else None
            planned = stage is Stage.PLAN and _plan_ended(store, card, entry, found[0])
            if not planned and not _held(store, card, stage, entry, result):
                continue
            view = _with_rejects(view, card, project, rejected)
            applied: list[str] = []
            settled = _settle(
                store, card, view, applied, polled=True, polled_at=_result_time(found[0])
            )
            if stage.value not in applied:
                continue  # an event or a stop got there first; its verdict stands
            if "listed_id" in entry:
                _advance(
                    store,
                    settled,
                    settings=settings,
                    transport=transport,
                    on_dispatch=on_dispatch,
                )
            _write_polled_status(store, settled)
        except Exception:  # noqa: BLE001 — one card must not stop the poll
            logger.warning(
                "polled result not applied to %s", sanitize_log(card.card_key), exc_info=True
            )
