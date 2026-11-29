import os
import re
import shlex
import subprocess
import tomllib
from pathlib import Path

import pytest

CI_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = CI_ROOT.parent
RUNNER = CI_ROOT / "run-integration-tests.sh"
GAUSSDB_DEFINITION = CI_ROOT / "integration" / "adapters" / "gaussdb.sh"
DORIS_DEFINITION = CI_ROOT / "integration" / "adapters" / "doris.sh"


@pytest.mark.parametrize("http_port", [None, "127.0.0.1:18030"])
def test_doris_ci_does_not_reserve_a_fixed_management_port(http_port: str | None) -> None:
    env = dict(os.environ)
    env.pop("DORIS_HTTP_HOST_PORT", None)
    env.pop("DORIS_QUERY_HOST_PORT", None)
    if http_port is not None:
        env["DORIS_HTTP_HOST_PORT"] = http_port
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; export_adapter_env; printf "%s\\n" "$DORIS_HTTP_HOST_PORT" "$DORIS_QUERY_HOST_PORT" "$DORIS_PORT"',
            "doris-port-check",
            str(DORIS_DEFINITION),
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.stdout.splitlines() == [http_port or "127.0.0.1:0", "49030", "49030"]


def test_mongodb_compose_uses_the_same_credentials_for_container_and_client() -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; export_adapter_env; printf "%s\\n" "$MONGODB_TEST_USER" "$MONGODB_TEST_PASSWORD"',
            "mongodb-credential-check",
            str(CI_ROOT / "integration" / "adapters" / "mongodb.sh"),
        ],
        env={
            **os.environ,
            "DATUS_TEST_MONGODB_USER": "compose_user",
            "DATUS_TEST_MONGODB_PASSWORD": "compose_password",
            "MONGODB_TEST_USER": "external_user",
            "MONGODB_TEST_PASSWORD": "external_password",
        },
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.stdout.splitlines() == ["compose_user", "compose_password"]


def test_gaussdb_client_ca_files_are_private_before_export() -> None:
    source = GAUSSDB_DEFINITION.read_text(encoding="utf-8")

    trusted_copy = source.index(
        'docker_compose -f "$ADAPTER_COMPOSE" cp gaussdb:/gaussdb-tls/ca.crt "$GAUSSDB_TLS_HOST_DIR/ca.crt"'
    )
    untrusted_copy = source.index(
        'docker_compose -f "$ADAPTER_COMPOSE" cp gaussdb:/gaussdb-tls/wrong-ca.crt "$GAUSSDB_TLS_HOST_DIR/wrong-ca.crt"'
    )
    private_permissions = source.index('chmod 0600 "$GAUSSDB_TLS_HOST_DIR/ca.crt" "$GAUSSDB_TLS_HOST_DIR/wrong-ca.crt"')
    trusted_export = source.index('export GAUSSDB_SSLROOTCERT="$GAUSSDB_TLS_HOST_DIR/ca.crt"')

    assert max(trusted_copy, untrusted_copy) < private_permissions < trusted_export


def test_runner_target_list_matches_impact_manifest() -> None:
    target_data = tomllib.loads((CI_ROOT / "integration-targets.toml").read_text(encoding="utf-8"))["targets"]
    expected = {name for name, config in target_data.items() if config["kind"] == "compose"}

    result = subprocess.run(
        [RUNNER, "--list"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    actual = {line.split("\t", 1)[0] for line in result.stdout.splitlines() if line}

    assert actual == expected


def test_each_adapter_definition_supports_dry_run() -> None:
    definitions = sorted(
        path for path in (CI_ROOT / "integration" / "adapters").glob("*.sh") if not path.stem.startswith("_")
    )

    for definition in definitions:
        adapter = definition.stem
        package_match = re.search(
            r'^ADAPTER_PACKAGE="([^"]+)"$',
            definition.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        assert package_match is not None, f"Missing ADAPTER_PACKAGE in {definition}"

        result = subprocess.run(
            [RUNNER, "--dry-run", adapter],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert f"=== Integration tests: {adapter} ===" in result.stdout
        assert f"package: {package_match.group(1)}" in result.stdout


def test_default_dry_run_selects_only_enabled_compose_targets() -> None:
    targets = tomllib.loads((CI_ROOT / "integration-targets.toml").read_text())["targets"]
    expected = {name for name, config in targets.items() if config["kind"] == "compose" and config.get("enabled", True)}
    result = subprocess.run([RUNNER, "--dry-run"], cwd=REPO_ROOT, capture_output=True, text=True, check=True)

    assert set(re.findall(r"=== Integration tests: (\w+) ===", result.stdout)) == expected


def test_default_cleanup_uses_enabled_selection_and_keeps_explicit_disabled_target(tmp_path: Path) -> None:
    runner = tmp_path / "ci/run-integration-tests.sh"
    runner.parent.mkdir()
    runner.write_bytes(RUNNER.read_bytes())
    runner.chmod(0o755)
    (runner.parent / "select_affected.py").write_text(
        "import sys\n"
        "assert sys.argv[1:] == ['--all', '--suite', 'integration', '--kind', 'compose']\n"
        "print('postgresql')\n"
    )
    definitions = runner.parent / "integration/adapters"
    definitions.mkdir(parents=True)
    for adapter in ("postgresql", "hana"):
        compose = tmp_path / f"{adapter}.yml"
        compose.touch()
        (definitions / f"{adapter}.sh").write_text(
            f'ADAPTER_NAME="{adapter}"\nADAPTER_PACKAGE="datus-{adapter}"\nADAPTER_COMPOSE="{compose}"\n'
            'ADAPTER_TEST_PATH="tests"\nADAPTER_SERVICES=(db:10)\n'
            "export_adapter_env() { :; }\nadapter_env_summary() { :; }\nwait_for_adapter_client_readiness() { :; }\n"
        )
    binaries = tmp_path / "bin"
    binaries.mkdir()
    docker = binaries / "docker"
    docker.write_text('#!/bin/bash\necho "$*" >> "$CLEANUP_CALLS"\n')
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    env = os.environ | {"PATH": str(binaries) + os.pathsep + os.environ["PATH"], "CLEANUP_CALLS": str(calls)}

    subprocess.run([runner, "--cleanup-only"], env=env, check=True, capture_output=True)
    default_calls = calls.read_text()
    assert str(tmp_path / "postgresql.yml") in default_calls
    assert str(tmp_path / "hana.yml") not in default_calls

    calls.write_text("")
    subprocess.run([runner, "--cleanup-only", "hana"], env=env, check=True, capture_output=True)
    assert str(tmp_path / "hana.yml") in calls.read_text()


def test_cleanup_only_tolerates_a_missing_adapter_definition(tmp_path: Path) -> None:
    ci_root = tmp_path / "ci"
    runner = ci_root / "run-integration-tests.sh"
    runner.parent.mkdir(parents=True)
    runner.write_bytes(RUNNER.read_bytes())
    runner.chmod(0o755)

    result = subprocess.run(
        [runner, "--cleanup-only", "postgresql"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "Missing integration adapter definition" in result.stderr


@pytest.mark.parametrize("recreate", [False, True])
def test_oracle_cleanup_scopes_volume_removal_to_selected_compose_project(tmp_path: Path, recreate: bool) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    calls = tmp_path / "docker-calls"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$*" >>"$DOCKER_CALLS"\n'
        'if [ "$1 $2" = "volume ls" ]; then\n'
        "  echo datus-oracle-data-previous-image\n"
        "fi\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    result = subprocess.run(
        [RUNNER, "--cleanup-only", "oracle"],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "DOCKER_CALLS": str(calls),
            "ORACLE_DATA_VOLUME_KEY": "selected-image",
            "DATUS_RECREATE_VOLUMES": "1" if recreate else "0",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    down = "compose -f datus-oracle/docker-compose.yml down --remove-orphans"
    if recreate:
        down += " -v"
    assert calls.read_text(encoding="utf-8").splitlines() == ["compose version", down]


def test_mongodb_integration_reuses_one_wheel_install(tmp_path: Path) -> None:
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '  "compose version"|info|*" up -d --build"|*" down --remove-orphans -v") exit 0 ;;\n'
        '  *" ps -q mongodb") echo mongodb-container ;;\n'
        "  inspect*) echo healthy ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    uv = tmp_path / "uv"
    uv.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>"$UV_CALLS"\n', encoding="utf-8")
    docker.chmod(0o755)
    uv.chmod(0o755)
    calls = tmp_path / "uv-calls"
    result = subprocess.run(
        [RUNNER, "mongodb"],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "UV_CALLS": str(calls),
        },
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )

    prefix = "run --package datus-mongodb --extra sql --no-editable-package datus-mongodb"
    assert calls.read_text(encoding="utf-8").splitlines() == [
        f"{prefix} --reinstall-package datus-mongodb python -c import datus_mongodb._mongosql",
        f"{prefix} python -m ci.integration.readiness.mongodb",
        f"{prefix} --with pytest pytest datus-mongodb/tests/integration -m integration --tb=short --verbose",
    ], result.stdout


def test_readiness_probes_run_as_modules_to_avoid_driver_shadowing() -> None:
    source = RUNNER.read_text(encoding="utf-8")

    assert 'probe_module="ci.integration.readiness.$adapter"' in source
    assert 'python -m "$probe_module"' in source
    assert 'python "$probe"' not in source

    for probe in (CI_ROOT / "integration" / "readiness").glob("*.py"):
        if probe.stem == "_common":
            continue
        assert "from ._common import require_connection" in probe.read_text(encoding="utf-8")


def _shell_functions(*names: str) -> str:
    source = RUNNER.read_text(encoding="utf-8")
    chunks = []
    for name in names:
        match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", source, flags=re.MULTILINE | re.DOTALL)
        assert match is not None, f"Missing shell function {name}"
        chunks.append(match.group(0))
    return "\n".join(chunks)


def _run_readiness_wait(tmp_path: Path, fake_uv: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uv = fake_bin / "uv"
    uv.write_text(fake_uv, encoding="utf-8")
    uv.chmod(0o755)
    calls = tmp_path / "uv-calls"

    harness = "\n".join(
        [
            "set -euo pipefail",
            f"ROOT_DIR={shlex.quote(str(REPO_ROOT))}",
            "sleep() { :; }",
            _shell_functions(
                "run_adapter_uv", "prepare_python_connector_environment", "wait_for_python_connector_readiness"
            ),
            "wait_for_python_connector_readiness spark datus-spark",
        ]
    )
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "SPARK_READY_TIMEOUT": "300",
        "UV_CALLS": str(calls),
    }
    result = subprocess.run(
        ["bash", "-c", harness],
        cwd=REPO_ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    recorded = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return result, recorded


def test_readiness_wait_fails_fast_when_the_client_environment_cannot_be_prepared(tmp_path: Path) -> None:
    result, calls = _run_readiness_wait(
        tmp_path,
        "#!/usr/bin/env bash\n"
        'echo "$*" >>"$UV_CALLS"\n'
        "echo '  × Failed to download and build `pyhive==0.7.0`' >&2\n"
        "exit 1\n",
    )

    assert result.returncode == 1
    assert "Failed to prepare spark client environment:" in result.stderr
    assert "Failed to download and build `pyhive==0.7.0`" in result.stderr
    assert "Timed out" not in result.stderr
    assert "Waiting for spark client readiness" not in result.stdout
    assert len(calls) == 1
    assert calls[0] == "run --package datus-spark --with pandas --with pyarrow python -c "


def test_readiness_wait_still_retries_the_probe_after_the_environment_is_ready(tmp_path: Path) -> None:
    result, calls = _run_readiness_wait(
        tmp_path,
        "#!/usr/bin/env bash\n"
        'echo "$*" >>"$UV_CALLS"\n'
        'case "$*" in *"python -c"*) exit 0 ;; esac\n'
        'if [ "$(grep -c "python -m" "$UV_CALLS")" -lt 2 ]; then\n'
        "  echo 'spark connector readiness test returned false' >&2\n"
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )

    assert result.returncode == 0, result.stderr
    assert "Preparing spark client environment" in result.stdout
    assert "spark client readiness probe succeeded" in result.stdout
    assert calls == [
        "run --package datus-spark --with pandas --with pyarrow python -c ",
        "run --package datus-spark --with pandas --with pyarrow python -m ci.integration.readiness.spark",
        "run --package datus-spark --with pandas --with pyarrow python -m ci.integration.readiness.spark",
    ]
