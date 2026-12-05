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
from importlib import metadata
from pathlib import Path
from typing import Any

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
    report_metadata(commit)
    sys.stderr.write("the card model is added in plan step 2\n")
    return INVALID


if __name__ == "__main__":
    raise SystemExit(main())
