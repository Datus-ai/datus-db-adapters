import os
import subprocess
from pathlib import Path

from ci.select_affected import REPO_ROOT, load_workspace_packages

RUNNER = Path(REPO_ROOT) / "ci" / "run-unit-tests.sh"


def test_runner_target_list_matches_workspace_packages() -> None:
    result = subprocess.run(
        [RUNNER, "--list"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    actual = {line.split("\t", 1)[0] for line in result.stdout.splitlines() if line}

    assert actual == set(load_workspace_packages(REPO_ROOT))


def test_runner_rejects_unknown_package() -> None:
    result = subprocess.run(
        [RUNNER, "--dry-run", "datus-does-not-exist"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "Unknown package 'datus-does-not-exist'" in result.stderr


def test_runner_installs_mongodb_non_editably_and_reinstalls_only_for_its_tests(tmp_path: Path) -> None:
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >>"$UV_CALLS"\n', encoding="utf-8")
    uv.chmod(0o755)
    calls = tmp_path / "uv-calls"
    subprocess.run(
        [RUNNER, "datus-mongodb", "datus-gaussdb"],
        cwd=REPO_ROOT,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "UV_CALLS": str(calls)},
        check=True,
        timeout=10,
    )

    options_by_target = {}
    for call in calls.read_text(encoding="utf-8").splitlines():
        options, args = call.rsplit(" pytest ", 1)
        assert "--no-editable-package datus-mongodb" in options
        options_by_target[args.split()[0]] = options
    assert "--reinstall-package datus-mongodb" in options_by_target["datus-mongodb/tests/unit"]
    assert "--reinstall-package" not in options_by_target["datus-gaussdb/tests/unit"]
