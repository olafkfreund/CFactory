"""The card lifecycle model runner (CFactory#617).

scripts/model_check_cfactory_card.py explores card stage admission and board
status with the Factory model checker pinned in
scripts/models/requirements-model-check.txt. These tests cover what the runner
refuses to trust, and each piece of the model directly. They never explore the
whole model: that runs locally through ``factory verify``, and CI only reads the
recorded result.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from importlib import metadata
from itertools import product
from pathlib import Path

import factory_cli.model_checker as engine
import model_check_cfactory_card as runner
import pytest
from cfactory import card_intake

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/model_check_cfactory_card.py"


class _Distribution:
    """The installed factory-cli files behind a different PEP 610 record."""

    def __init__(self, direct_url: dict[str, object] | None) -> None:
        self._direct_url = direct_url
        self._real = metadata.distribution("factory-cli")

    def read_text(self, _name: str) -> str | None:
        return None if self._direct_url is None else json.dumps(self._direct_url)

    def locate_file(self, path: str) -> object:
        return self._real.locate_file(path)


def _origin(**changes: object) -> dict[str, object]:
    pin = runner.read_pin()
    return {
        "url": runner.ENGINE_URL,
        "subdirectory": runner.ENGINE_SUBDIRECTORY,
        "vcs_info": {"vcs": "git", "commit_id": pin["engine_commit"]},
        **changes,
    }


def _run(root: Path, *args: str, isolated: bool = True) -> subprocess.CompletedProcess[str]:
    flags = ["-I"] if isolated else []
    return subprocess.run(  # noqa: S603 - this interpreter, a script from this repository
        [sys.executable, *flags, str(root / SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _copy_scripts(tmp_path: Path) -> Path:
    """The runner and its pin with no apps/backend beside them."""
    (tmp_path / "scripts/models").mkdir(parents=True)
    shutil.copy(REPO / SCRIPT, tmp_path / SCRIPT)
    shutil.copy(REPO / runner.DESCRIPTOR, tmp_path / runner.DESCRIPTOR)
    return tmp_path


# -- step 1: engine identity and the snapshot boundary -------------------------


def test_installed_engine_matches_the_pin() -> None:
    pin = runner.read_pin()
    assert runner.verify_engine(pin) == pin["engine_commit"]
    assert runner.verify_engine(pin, _Distribution(_origin())) == pin["engine_commit"]


def test_engine_refuses_another_commit() -> None:
    with pytest.raises(runner.PinError, match="pinned Factory commit"):
        runner.verify_engine({**runner.read_pin(), "engine_commit": "0" * 40})


@pytest.mark.parametrize("name", ["model_checker.py", "model_report.py"])
def test_engine_refuses_changed_module_bytes(name: str) -> None:
    pin = runner.read_pin()
    pin["engine_sha256"] = {**pin["engine_sha256"], name: "0" * 64}
    with pytest.raises(runner.PinError, match=name):
        runner.verify_engine(pin)


def test_engine_refuses_an_unlisted_module_set() -> None:
    pin = runner.read_pin()
    pin["engine_sha256"] = {"model_checker.py": pin["engine_sha256"]["model_checker.py"]}
    with pytest.raises(runner.PinError, match="both engine modules"):
        runner.verify_engine(pin)


@pytest.mark.parametrize(
    "direct_url",
    [
        None,
        _origin(url="https://github.com/someone-else/Factory.git"),
        _origin(subdirectory="shared/other"),
        _origin(vcs_info={"vcs": "git", "commit_id": "0" * 40}),
        {"url": "file:///src/Factory/shared/factory-cli", "dir_info": {"editable": True}},
    ],
    ids=["no-record", "other-url", "other-subdirectory", "other-commit", "editable"],
)
def test_engine_refuses_another_distribution_origin(direct_url: dict[str, object] | None) -> None:
    with pytest.raises(runner.PinError, match="pinned Factory commit"):
        runner.verify_engine(runner.read_pin(), _Distribution(direct_url))


def test_engine_refuses_a_module_imported_from_elsewhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(engine, "__file__", str(tmp_path / "model_checker.py"))
    with pytest.raises(runner.PinError, match="not the checked file"):
        runner.verify_engine(runner.read_pin())


def test_snapshot_accepts_this_checkout_and_refuses_another(tmp_path: Path) -> None:
    runner.verify_snapshot(REPO)
    with pytest.raises(runner.PinError, match="outside this checkout"):
        runner.verify_snapshot(tmp_path)


def test_check_engine_reports_the_pin_without_cfactory(tmp_path: Path) -> None:
    # No apps/backend beside the copy: the check cannot be importing CFactory.
    result = _run(_copy_scripts(tmp_path), "--check-engine")
    assert (result.returncode, result.stderr) == (0, "")
    assert json.loads(result.stdout) == {
        "model": runner.MODEL,
        "engine": "verified",
        "engine_commit": runner.read_pin()["engine_commit"],
    }


def test_check_engine_fails_on_another_commit(tmp_path: Path) -> None:
    root = _copy_scripts(tmp_path)
    pin = {**runner.read_pin(), "engine_commit": "0" * 40}
    (root / runner.DESCRIPTOR).write_text(json.dumps(pin))
    result = _run(root, "--check-engine")
    assert (result.returncode, result.stdout) == (2, "")
    assert "pinned Factory commit" in result.stderr


def test_run_refuses_cfactory_from_outside_the_snapshot(tmp_path: Path) -> None:
    # Without -I the copy picks up this checkout's cfactory from PYTHONPATH.
    result = _run(_copy_scripts(tmp_path), isolated=False)
    assert (result.returncode, result.stdout) == (2, "")
    assert "outside this checkout" in result.stderr


# -- step 2: the model, one piece at a time ------------------------------------

FULL = runner.INITIAL["full sequence"]
RECORDS = (None, "queued", "dispatched", "done", "failed")
SLICES = (None, "running", "completed", "failed", "stuck")


def _attempt(name: str, state: runner.State, parameter: str | None = None) -> runner.State | None:
    """The state after one model action, or None when the action is refused."""
    action = next(a for a in runner.card_model().actions if a.name == name)
    change = engine.attempt(action, state, parameter)
    return change.state if change.accepted else None


def _observed_refusal(state: runner.State, stage: int) -> str | None:
    refusal = card_intake.refuse_reason(
        runner.card_of(state),
        card_intake.SEQUENCE[stage],
        project_id=runner.PROJECT if state[1] else None,
    )
    return refusal.code if refusal else None


def test_named_initial_cases_are_distinct_engine_states() -> None:
    assert len(runner.INITIAL) == 15
    assert len(set(runner.INITIAL.values())) == len(runner.INITIAL)
    assert all(engine.canonical(state) for state in runner.INITIAL.values())
    assert (
        runner.card_model().initial[0] == FULL == (True, True, False, ("queued",) * 3, (None,) * 3)
    )


@pytest.mark.parametrize(
    ("start", "stage", "code"),
    [
        ("overlap: dispatched plan, no tier", 0, "no_tier"),
        ("overlap: dispatched test, no build", 2, "stage_already_running"),
        ("overlap: queued test, no build, no project", 2, "no_build_to_verify"),
        ("full sequence, no project", 1, "no_intake_project"),
        ("build done, not correlated", 2, "no_build_to_verify"),
        ("correlated, no build", 2, "no_build_to_verify"),
        ("build only", 1, None),
    ],
)
def test_the_winning_refusal_of_each_named_case(start: str, stage: int, code: str | None) -> None:
    state = runner.INITIAL[start]
    assert runner.expected_refusal(state, stage) == code
    assert _observed_refusal(state, stage) == code
    # A read-only probe: admitted or refused, the state does not change.
    assert _attempt("probe", state, runner.STAGES[stage]) == (state if code is None else None)


def test_expected_refusals_agree_with_production_for_every_record_combination() -> None:
    for tier, project, correlation in product((True, False), repeat=3):
        for records in product(RECORDS, repeat=3):
            state = (tier, project, correlation, records, (None,) * 3)
            for stage in range(3):
                assert runner.expected_refusal(state, stage) == _observed_refusal(state, stage)


def test_expected_pending_and_status_agree_with_production() -> None:
    model = runner.card_model()
    for records in product(RECORDS, repeat=3):
        for slices in product(SLICES, repeat=3):
            state = (True, True, True, records, slices)
            assert all(check(state) for _, check in model.invariants), state


def test_board_status_precedence_is_test_then_code_then_plan() -> None:
    def status(records: tuple[str | None, ...], slices: tuple[str | None, ...]) -> str | None:
        return runner.expected_status((True, True, True, records, slices))

    done = ("done", "done", "done")
    assert status(done, (None, None, None)) is None
    assert status(done, ("failed", "completed", "running")) == "in_progress"
    assert status(done, ("completed", "stuck", None)) == "blocked"
    assert status(done, ("failed", "completed", "completed")) == "done"
    assert status(("done", "done", "queued"), ("completed", "completed", None)) == "in_progress"
    assert status((None, "done", None), (None, "completed", None)) == "done"
    # A finished plan is never a verdict, with or without later stages.
    assert status(("done", None, None), ("completed", None, None)) == "in_progress"


def test_a_missing_build_guard_fails_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(card_intake, "refuse_reason", lambda *_args, **_kwargs: None)
    with pytest.raises(engine.ModelError, match="acceptance: probe"):
        _attempt("probe", FULL, "test")


def test_a_different_refusal_code_fails_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = card_intake.StageRefusal("no_intake_project", "wrong rule first")
    monkeypatch.setattr(card_intake, "refuse_reason", lambda *_args, **_kwargs: wrong)
    with pytest.raises(
        engine.ModelError, match="test expected no_build_to_verify, observed no_intake_project"
    ):
        _attempt("probe", FULL, "test")


def test_dispatch_takes_only_the_first_queued_stage_and_correlates_the_card() -> None:
    dispatched = _attempt("dispatch", FULL)
    assert dispatched == (True, True, True, ("dispatched", "queued", "queued"), (None,) * 3)
    assert _attempt("dispatch", dispatched) is None  # one stage in flight at a time
    failed = _attempt("plan fails", dispatched)
    assert failed is not None
    assert _attempt("dispatch", failed) is None  # a failed stage stops the sequence
    # A refused candidate stays queued.
    assert (
        _attempt("dispatch", runner.INITIAL["overlap: queued test, no build, no project"]) is None
    )
    assert _attempt("dispatch", runner.INITIAL["full sequence, no tier"]) is None


def test_upstream_events_reach_only_a_dispatched_stage() -> None:
    dispatched = _attempt("dispatch", FULL)
    assert dispatched is not None
    records, slices = ("queued", "queued"), (None, None)

    def after(record: str, upstream: str) -> runner.State:
        return (True, True, True, (record, *records), (upstream, *slices))

    assert _attempt("plan reports running", dispatched) == after("dispatched", "running")
    assert _attempt("plan succeeds", dispatched) == after("done", "completed")
    assert _attempt("plan fails", dispatched) == after("failed", "failed")
    assert _attempt("plan is stuck", dispatched) == after("failed", "stuck")
    assert _attempt("wait", dispatched) == dispatched
    for event in ("reports running", "succeeds", "fails", "is stuck"):
        assert _attempt(f"plan {event}", FULL) is None
        assert _attempt(f"code {event}", dispatched) is None


def test_only_terminal_events_share_the_stage_fairness_group() -> None:
    model = runner.card_model()
    groups = {action.name: action.group for action in model.actions}
    for stage in runner.STAGES:
        group = f"settle {stage}"
        assert {name for name, value in groups.items() if value == group} == {
            f"{stage} succeeds",
            f"{stage} fails",
            f"{stage} is stuck",
        }
        assert groups[f"{stage} reports running"] is None
    assert groups["wait"] is groups["probe"] is groups["dispatch"] is None
    assert [duty.fairness for duty in model.progress] == [
        (f"settle {stage}",) for stage in runner.STAGES
    ]


def test_the_report_states_its_fairness_assumption() -> None:
    report = runner.report_metadata("0" * 40)
    assert report["fairness"] == runner.FAIRNESS
    assert "weak fairness per stage" in runner.FAIRNESS
    assert "nothing is assumed about when a queued stage is dispatched" in runner.FAIRNESS
