"""Check card stage admission and board status with the pinned Factory model checker.

Run from a trusted local checkout, through ``factory verify`` (see
docs/guides/planning-board.md). The runner refuses to explore unless the
installed ``factory-cli`` is the exact Factory commit in
scripts/models/cfactory-card-lifecycle.json and the CFactory helpers it calls
come from this checkout. It has no live services, database or retries.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import platform
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from functools import cache
from importlib import metadata
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cfactory.cards import Card
    from cfactory.models import WorkItem
    from factory_cli.model_checker import Action, Model, Parameter, Transition
    from factory_cli.model_report import Limits

ROOT = Path(__file__).resolve().parents[1]
MODEL = "cfactory-card-lifecycle"
DESCRIPTOR = f"scripts/models/{MODEL}.json"
ENGINE_URL = "https://github.com/olafkfreund/Factory.git"
ENGINE_SUBDIRECTORY = "shared/factory-cli"
ENGINE_MODULES = ("model_checker.py", "model_report.py")
SNAPSHOT_MODULES = (
    "cfactory.card_intake",
    "cfactory.cards",
    "cfactory.models",
    "cfactory.status_taxonomy",
    "cfactory._contracts.factory_contracts",
)
REPORTED_VERSIONS = ("pydantic", "pydantic-settings", "httpx", "sqlalchemy")
INVALID = 2
FAIRNESS = (
    "The model covers sequences without stops and does not check stop handling. "
    "Each dispatched stage eventually receives a success, failure or stuck event "
    "(weak fairness per stage); nothing is assumed about when a queued stage is dispatched."
)

# Model state: has a tier, has an intake project, has a correlation key, then one
# dispatch record and one upstream slice status per stage, in STAGES order.
Slots = tuple[str | None, ...]
State = tuple[bool, bool, bool, Slots, Slots]
STAGES = ("plan", "code", "test")
CODE, TEST = 1, 2
EMPTY: Slots = (None, None, None)
PROJECT = "model-project"
KEY = "model-work-item"
MOMENT = datetime(2026, 1, 1, tzinfo=UTC)
# Upstream events for a dispatched stage: name, record after, slice status after,
# and whether the event settles the stage (the stage's fairness group).
EVENTS = (
    ("reports running", "dispatched", "running", False),
    ("succeeds", "done", "completed", True),
    ("fails", "failed", "failed", True),
    ("is stuck", "failed", "stuck", True),
)


def _start(
    records: Slots,
    slices: Slots = EMPTY,
    *,
    tier: bool = True,
    project: bool = True,
    correlation: bool = False,
) -> State:
    return (tier, project, correlation, records, slices)


def _full_name(tier: bool, project: bool, correlation: bool) -> str:
    notes = (("no tier", not tier), ("no project", not project), ("correlated", correlation))
    return ", ".join(["full sequence", *(note for note, applies in notes if applies)])


# Declared inputs, not a product of arbitrary records. The overlap cases start
# where two refusals apply at once, because no modelled event removes a tier,
# project or correlation key after a dispatch.
INITIAL: dict[str, State] = {
    **{
        _full_name(tier, project, correlation): _start(
            ("queued", "queued", "queued"), tier=tier, project=project, correlation=correlation
        )
        for tier, project, correlation in product((True, False), (True, False), (False, True))
    },
    "build only": _start((None, "queued", None)),
    "plan done, no build verdict": _start(
        ("done", None, None), ("completed", None, None), correlation=True
    ),
    "build done, not correlated": _start((None, "done", None), (None, "completed", None)),
    "correlated, no build": _start((None, "queued", None), correlation=True),
    "overlap: dispatched plan, no tier": _start(
        ("dispatched", None, None), tier=False, correlation=True
    ),
    "overlap: dispatched test, no build": _start((None, None, "dispatched"), correlation=True),
    "overlap: queued test, no build, no project": _start((None, None, "queued"), project=False),
    # Isolates the project guard for TEST: the build is done and correlated.
    "build done and correlated, no project": _start(
        (None, "done", "queued"), (None, "completed", None), project=False, correlation=True
    ),
}


# The expected decisions, written from the documented rules and never from the
# production helpers they are compared with.


def expected_refusal(state: State, stage: int) -> str | None:
    tier, project, correlation, records, _ = state
    if not tier:
        return "no_tier"
    if records[stage] == "dispatched":
        return "stage_already_running"
    if stage == TEST and not (correlation and records[CODE] == "done"):
        return "no_build_to_verify"
    if stage != 0 and not project:
        return "no_intake_project"
    return None


def expected_pending(state: State) -> list[str]:
    return [
        name
        for name, record in zip(STAGES, state[3], strict=True)
        if record in ("queued", "dispatched")
    ]


def expected_status(state: State) -> str | None:
    """The board column of the furthest stage that has reported: test, code, plan."""
    for stage in (TEST, CODE, 0):
        upstream = state[4][stage]
        if upstream is None:
            continue
        if upstream in ("failed", "stuck"):
            return "blocked"
        if upstream == "completed" and stage and not expected_pending(state):
            return "done"
        return "in_progress"
    return None


def dispatch_candidate(state: State) -> int | None:
    """The stage a sequence sends next: the first queued one, and only while
    nothing is in flight or failed (card_intake._advance)."""
    records = state[3]
    if "dispatched" in records or "failed" in records:
        return None
    return next((stage for stage, record in enumerate(records) if record == "queued"), None)


def _put(slots: Slots, stage: int, value: str) -> Slots:
    return (*slots[:stage], value, *slots[stage + 1 :])


@cache
def card_of(state: State) -> Card:
    """A real card carrying the state's tier, correlation key and dispatch records."""
    from cfactory import card_intake  # noqa: PLC0415
    from cfactory.cards import Card  # noqa: PLC0415

    recorded = {
        "queued": card_intake.QUEUED,
        "dispatched": card_intake.DISPATCHED,
        "done": card_intake.DONE,
        "failed": card_intake.FAILED,
    }
    return Card(
        card_key="MODEL-1",
        tenant_id="model",
        title="Model card",
        acceptance_criteria=[],
        status="ready",
        priority=0,
        tier="medium" if state[0] else None,
        assignee=None,
        milestone=None,
        correlation_key=KEY if state[2] else None,
        issue_ref=None,
        issue_state=None,
        labels=[],
        github_sync_error=None,
        stage_runs={
            stage.value: {
                "service": card_intake.STAGE_SERVICE[stage].value,
                "status": recorded[record],
            }
            for stage, record in zip(card_intake.SEQUENCE, state[3], strict=True)
            if record is not None
        },
        created_at=MOMENT,
        updated_at=MOMENT,
    )


@cache
def item_of(slices: Slots) -> WorkItem:
    """A real work item whose stage slices carry the modelled upstream statuses."""
    from cfactory.card_intake import SEQUENCE, STAGE_SERVICE  # noqa: PLC0415
    from cfactory.models import ServiceState, WorkItem  # noqa: PLC0415

    return WorkItem(
        correlation_key=KEY,
        created_at=MOMENT,
        updated_at=MOMENT,
        **{
            STAGE_SERVICE[stage].value: ServiceState(status=status)
            for stage, status in zip(SEQUENCE, slices, strict=True)
        },
    )


def card_model() -> Model[State]:
    from cfactory import card_intake  # noqa: PLC0415
    from factory_cli.model_checker import (  # noqa: PLC0415
        Action,
        Model,
        ModelError,
        Progress,
        Transition,
    )

    def admitted(state: State, stage: int) -> bool:
        """Production's answer. A refusal for the wrong reason is a model failure;
        a missing or extra refusal is left to the engine's acceptance check."""
        refusal = card_intake.refuse_reason(
            card_of(state), card_intake.SEQUENCE[stage], project_id=PROJECT if state[1] else None
        )
        expected = expected_refusal(state, stage)
        if refusal is not None and expected is not None and refusal.code != expected:
            raise ModelError(
                f"refusal: {STAGES[stage]} expected {expected}, observed {refusal.code}"
            )
        return refusal is None

    def stage_of(parameter: Parameter) -> int:
        return STAGES.index(str(parameter))

    # Read-only: asks the admission question for every stage in every state,
    # including ones the sequence below would never request.
    probe: Action[State] = Action(
        "probe",
        STAGES,
        lambda state, stage: expected_refusal(state, stage_of(stage)) is None,
        lambda state, stage: Transition(state, admitted(state, stage_of(stage))),
    )

    def may_dispatch(state: State, _: Parameter) -> bool:
        stage = dispatch_candidate(state)
        return stage is not None and expected_refusal(state, stage) is None

    def dispatch(state: State, _: Parameter) -> Transition[State]:
        stage = dispatch_candidate(state)
        if stage is None or not admitted(state, stage):
            return Transition(state, False)  # a refused candidate stays queued
        tier, project, _, records, slices = state
        return Transition((tier, project, True, _put(records, stage, "dispatched"), slices), True)

    def event(stage: int, name: str, record: str, upstream: str, settles: bool) -> Action[State]:
        def apply(state: State, _: Parameter) -> Transition[State]:
            if state[3][stage] != "dispatched":
                return Transition(state, False)
            after = (*state[:3], _put(state[3], stage, record), _put(state[4], stage, upstream))
            return Transition(after, True)

        return Action(
            f"{STAGES[stage]} {name}",
            (None,),
            lambda state, _: state[3][stage] == "dispatched",
            apply,
            group=f"settle {STAGES[stage]}" if settles else None,
        )

    def pending_matches(state: State) -> bool:
        return card_intake.pending_stages(card_of(state)) == expected_pending(state)

    def status_matches(state: State) -> bool:
        # As apply_status does: `remaining` comes from the card after the event.
        remaining = bool(card_intake.pending_stages(card_of(state)))
        observed = card_intake.card_status_for(item_of(state[4]), remaining=remaining)
        return observed == expected_status(state)

    def settles(stage: int, name: str) -> Progress[State]:
        return Progress(
            f"a dispatched {name} stage settles",
            lambda state: state[3][stage] == "dispatched",
            lambda state: state[3][stage] in ("done", "failed"),
            (f"settle {name}",),
        )

    return Model(
        tuple(INITIAL.values()),
        (
            probe,
            Action(
                "dispatch",
                (None,),
                may_dispatch,
                dispatch,
                lambda _before, _, after: after[2] and after[3].count("dispatched") == 1,
            ),
            *(event(stage, *fields) for stage in range(len(STAGES)) for fields in EVENTS),
            Action(
                "wait", (None,), lambda _state, _: True, lambda state, _: Transition(state, True)
            ),
        ),
        invariants=(
            ("pending stages are the queued and dispatched records", pending_matches),
            ("board status follows the furthest reported stage", status_matches),
        ),
        progress=tuple(settles(stage, name) for stage, name in enumerate(STAGES)),
    )


def run(limits: Limits) -> dict[str, Any]:
    from factory_cli.model_checker import explore  # noqa: PLC0415

    return asdict(explore(card_model(), limits))


class PinError(RuntimeError):
    """The engine or the CFactory code is not what the committed pin names."""


def read_pin(root: Path = ROOT) -> dict[str, Any]:
    pin = json.loads((root / DESCRIPTOR).read_bytes())
    if not isinstance(pin, dict):
        raise PinError("the model descriptor is not an object")
    return pin


def _source(module: object) -> Path:
    origin = getattr(module, "__file__", None)
    if not origin:
        raise PinError(f"{getattr(module, '__name__', module)} has no source file")
    return Path(origin).resolve()


def verify_engine(pin: dict[str, Any], distribution: Any = None) -> str:
    """Return the pinned commit once the installed engine is proven to be it.

    The origin and the bytes are checked before any Factory module is imported.
    """
    dist = distribution or metadata.distribution("factory-cli")
    commit, digests = pin["engine_commit"], pin["engine_sha256"]
    origin = json.loads(dist.read_text("direct_url.json") or "{}")
    vcs = origin.get("vcs_info") or {}
    if (origin.get("url"), origin.get("subdirectory"), vcs.get("vcs"), vcs.get("commit_id")) != (
        ENGINE_URL,
        ENGINE_SUBDIRECTORY,
        "git",
        commit,
    ):
        raise PinError("the installed factory-cli is not the pinned Factory commit")
    if set(digests) != set(ENGINE_MODULES):
        raise PinError("the descriptor must pin both engine modules")
    checked = {}
    for name in ENGINE_MODULES:
        path = Path(str(dist.locate_file(f"factory_cli/{name}"))).resolve()
        if hashlib.sha256(path.read_bytes()).hexdigest() != digests[name]:
            raise PinError(f"installed {name} does not match the pinned bytes")
        checked[name] = path
    for name, path in checked.items():
        module = importlib.import_module(f"factory_cli.{name.removesuffix('.py')}")
        if _source(module) != path:
            raise PinError(f"imported {name} is not the checked file")
    from factory_cli.model_report import BY_DESCRIPTOR, read_descriptor  # noqa: PLC0415

    read_descriptor(BY_DESCRIPTOR[DESCRIPTOR], json.dumps(pin).encode())
    return str(commit)


def verify_snapshot(root: Path = ROOT) -> None:
    """Refuse CFactory helpers that were imported from anywhere but ``root``."""
    package = (root / "apps/backend/cfactory").resolve()
    for name in SNAPSHOT_MODULES:
        if not _source(importlib.import_module(name)).is_relative_to(package):
            raise PinError(f"{name} was imported from outside this checkout")


def report_metadata(commit: str) -> dict[str, object]:
    return {
        "engine_commit": commit,
        "python": platform.python_version(),
        "dependencies": {name: metadata.version(name) for name in REPORTED_VERSIONS},
        "fairness": FAIRNESS,
    }


def main() -> int:
    try:
        commit = verify_engine(read_pin())
        if sys.argv[1:] == ["--check-engine"]:
            report = {"model": MODEL, "engine": "verified", "engine_commit": commit}
            sys.stdout.write(json.dumps(report) + "\n")
            return 0
        sys.path.insert(0, str(ROOT / "apps/backend"))
        verify_snapshot()
    except (PinError, ImportError, LookupError, ValueError, OSError) as exc:
        sys.stderr.write(f"refusing to run the card model: {exc}\n")
        return INVALID
    from factory_cli.model_report import runner_main  # noqa: PLC0415

    return int(runner_main(MODEL, run, report_metadata(commit)))


if __name__ == "__main__":
    raise SystemExit(main())
