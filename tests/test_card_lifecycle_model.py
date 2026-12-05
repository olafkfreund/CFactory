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
from pathlib import Path

import factory_cli.model_checker as engine
import model_check_cfactory_card as runner
import pytest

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
