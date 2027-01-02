"""The signature checks wait for a late registry and stay as strict as before."""

# Runs the repository's own scripts with fake tools.
# ruff: noqa: S603, S607

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / ".github" / "scripts"
WORKFLOWS = ROOT / ".github" / "workflows"
DIGEST = "sha256:" + "a" * 64
SIG = "sha256-" + "a" * 64 + ".sig"

# Fails until call FAKE_OK_FROM (0 = always), like a registry that is late.
FAKE_COSIGN = f"""#!/usr/bin/env bash
echo x >> "$FAKE_LOG/cosign"
n=$(wc -l < "$FAKE_LOG/cosign")
if [ "$FAKE_OK_FROM" -gt 0 ] && [ "$n" -ge "$FAKE_OK_FROM" ]; then
  echo "Signatures for an image tag: repo:{SIG}"
  exit 0
fi
echo "${{FAKE_MISS:-no signatures found}}"
exit "${{FAKE_MISS_RC:-10}}"
"""
FAKE_SLEEP = '#!/usr/bin/env bash\necho "$1" >> "$FAKE_LOG/sleep"\n'


def _env(tmp_path: Path, **fakes: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in fakes.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_LOG": str(tmp_path),
    }


def _calls(tmp_path: Path, name: str) -> int:
    log = tmp_path / name
    return len(log.read_text().splitlines()) if log.exists() else 0


def _signature(tmp_path: Path, script: str, *args: str, ok_from: int, **extra: str):
    env = _env(tmp_path, cosign=FAKE_COSIGN, sleep=FAKE_SLEEP)
    env.update(FAKE_OK_FROM=str(ok_from), **extra)
    return subprocess.run(
        ["bash", str(SCRIPTS / script), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _assert_location(tmp_path: Path, **kwargs):
    return _signature(tmp_path, "assert-signature-location.sh", "repo", DIGEST, **kwargs)


@pytest.mark.parametrize(("ok_from", "sleeps"), [(1, 0), (3, 2), (7, 6)])
def test_signature_location_passes_when_the_tag_appears(tmp_path, ok_from, sleeps):
    run = _assert_location(tmp_path, ok_from=ok_from)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (_calls(tmp_path, "cosign"), _calls(tmp_path, "sleep")) == (ok_from, sleeps)


@pytest.mark.parametrize(
    ("miss", "rc"),
    [
        ("No Supply Chain Security Related Artifacts found", "0"),
        (f"GET .../manifests/{SIG}: MANIFEST_UNKNOWN", "1"),
        ("Signatures for an image tag: repo:sha256-" + "b" * 64 + ".sig", "0"),
    ],
    ids=["never-appears", "error-naming-the-tag", "another-digest"],
)
def test_signature_location_still_fails(tmp_path, miss, rc):
    run = _assert_location(tmp_path, ok_from=0, FAKE_MISS=miss, FAKE_MISS_RC=rc)
    assert run.returncode == 1
    assert "NOT at the legacy tag" in run.stdout and miss in run.stdout
    assert (_calls(tmp_path, "cosign"), _calls(tmp_path, "sleep")) == (7, 6)


def test_retry_passes_a_late_verify(tmp_path):
    run = _signature(tmp_path, "retry-signature-check.sh", "cosign", "verify", ok_from=4)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (_calls(tmp_path, "cosign"), _calls(tmp_path, "sleep")) == (4, 3)


def test_retry_keeps_the_failure_of_a_wrong_signature(tmp_path):
    run = _signature(
        tmp_path,
        "retry-signature-check.sh",
        "cosign",
        "verify",
        ok_from=0,
        FAKE_MISS="no matching signatures",
        FAKE_MISS_RC="12",
    )
    assert run.returncode == 12
    assert (_calls(tmp_path, "cosign"), _calls(tmp_path, "sleep")) == (7, 6)
    assert run.stdout.count("no matching signatures") == 7


def test_retry_refuses_no_command(tmp_path):
    assert _signature(tmp_path, "retry-signature-check.sh", ok_from=1).returncode == 2


def test_wired_every_cosign_verify_is_retried():
    lines = [
        line.strip()
        for wf in sorted(WORKFLOWS.glob("*.yml"))
        for line in wf.read_text().splitlines()
        if re.search(r"cosign verify(?![-\w])", line) and not line.strip().startswith("#")
    ]
    assert lines
    for line in lines:
        assert line.startswith("./.github/scripts/retry-signature-check.sh cosign verify"), line
    for name in ("assert-signature-location.sh", "retry-signature-check.sh"):
        assert os.access(SCRIPTS / name, os.X_OK), name
