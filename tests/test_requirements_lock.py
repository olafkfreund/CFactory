"""Image, CI and shell install the one committed lock (Factory#4091)."""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_LOCK = "apps/backend/requirements.lock"
_INSTALL = f"--require-hashes -r {_LOCK}"


def _read(path: str) -> str:
    return (_ROOT / path).read_text(encoding="utf-8")


def test_every_declared_package_is_locked_with_hashes():
    lock = _read(_LOCK)
    locked = set(re.findall(r"^([a-z0-9-]+)==", lock, re.M))
    declared = re.findall(r"^([A-Za-z0-9._-]+)", _read("apps/backend/requirements.txt"), re.M)
    assert {re.sub(r"[-_.]+", "-", name).lower() for name in declared} <= locked
    for entry in re.split(r"^(?=[a-z0-9-]+==)", lock, flags=re.M)[1:]:
        assert "--hash=sha256:" in entry, entry


def test_the_image_installs_the_lock_and_nothing_else():
    steps = re.findall(
        r"pip install ([^\\\n]*)", re.sub(r"^#.*$", "", _read("Dockerfile"), flags=re.M)
    )
    assert [step.strip() for step in steps] == [f"--only-binary=:all: {_INSTALL}"]


def test_ci_and_shell_use_the_same_lock_and_python():
    for path in (".github/workflows/test.yml", ".github/workflows/code-quality.yml"):
        text = _read(path)
        assert _INSTALL in text, path
        assert "-r apps/backend/requirements.txt" not in text, path
        assert set(re.findall(r'python-version: "([^"]+)"', text)) == {"3.15"}, path
    image = re.search(r"^FROM python:(\d+\.\d+)", _read("Dockerfile"), re.M)
    assert image and image[1] == "3.15"
    flake = _read("flake.nix")
    assert "python315" in flake and "python313" not in flake
    assert f"nodejs_{_read('.nvmrc').strip()}" in flake
