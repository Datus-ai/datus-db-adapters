"""Exercise container scripts against process/SQL boundaries without Docker."""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def run_shell(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, timeout=10, check=False)


def executable(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\nset -e\n" + body)
    path.chmod(0o755)


@pytest.fixture
def database_env(tmp_path: Path) -> dict[str, str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    (data / "pg_hba.conf").write_text("")
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PGDATA": str(data),
    }
    return env


def healthcheck_command(adapter: str) -> str:
    compose = (ROOT / f"datus-{adapter}" / "docker-compose.yml").read_text()
    match = re.search(r"^\s+test: (\[.*\])$", compose, re.MULTILINE)
    assert match is not None
    probe = json.loads(match[1])
    if probe[0] == "CMD-SHELL":
        return probe[1].replace("$$", "$")
    return shlex.join(probe[1:])


@pytest.mark.parametrize("adapter", ["postgresql", "clickhouse", "greenplum", "mongodb"])
@pytest.mark.parametrize("final_ready", [False, True])
def test_healthcheck_rejects_init_only_listener(database_env: dict[str, str], adapter: str, final_ready: bool) -> None:
    # Match each image's temporary-listener boundary: PostgreSQL has only a
    # Unix socket; ClickHouse binds loopback. The final listener may be down
    # while either local query still succeeds.
    fake_bin = Path(database_env["PATH"].split(":")[0])
    # Greenplum accepts local SQL even before its configuration restart. Its
    # final init hook supplies the additional readiness boundary.
    executable(fake_bin / "su", "exit 0\n")
    if adapter == "greenplum" and final_ready:
        marked = run_shell(
            f"bash {shlex.quote(str(ROOT / 'datus-greenplum/scripts/mark-initialized.sh'))}",
            {**database_env, "GREENPLUM_DATA_DIRECTORY": database_env["PGDATA"]},
        )
        assert marked.returncode == 0, marked.stderr
    executable(
        fake_bin / "psql",
        r"""
case "$*" in
  *"-h "*) [ "$FINAL_READY" = 1 ] && [ "$PGPASSWORD" = "$POSTGRES_PASSWORD" ] ;;
  *) exit 0 ;;
esac
""",
    )
    executable(
        fake_bin / "clickhouse-client",
        r"""
host=localhost
while [ "$#" -gt 0 ]; do
    if [ "$1" = --host ]; then host=$2; shift; fi
    shift
done
case "$host" in
  localhost|127.0.0.1|::1) exit 0 ;;
  *) [ "$FINAL_READY" = 1 ] ;;
esac
""",
    )
    executable(
        fake_bin / "mongosh",
        r"""
host=localhost
while [ "$#" -gt 0 ]; do
    case "$1" in
        --host) host=$2; shift ;;
        --username) username=$2; shift ;;
        --password) password=$2; shift ;;
        --authenticationDatabase) auth_database=$2; shift ;;
    esac
    shift
done
case "$host" in
  localhost|127.0.0.1|::1) exit 0 ;;
  *) [ "$host" = "$HOSTNAME" ] && [ "$FINAL_READY" = 1 ] &&
     [ "$username" = "$MONGO_INITDB_ROOT_USERNAME" ] &&
     [ "$password" = "$MONGO_INITDB_ROOT_PASSWORD" ] && [ "$auth_database" = admin ] ;;
esac
""",
    )
    result = run_shell(
        healthcheck_command(adapter),
        {
            **database_env,
            "FINAL_READY": str(int(final_ready)),
            "POSTGRES_USER": "test_user",
            "POSTGRES_PASSWORD": "test_password",
            "POSTGRES_DB": "test",
            "CLICKHOUSE_USER": "default_user",
            "CLICKHOUSE_PASSWORD": "default_test",
            "CLICKHOUSE_DB": "default_test",
            "GREENPLUM_DATA_DIRECTORY": database_env["PGDATA"],
            "HOSTNAME": "test-mongodb",
            "MONGO_INITDB_ROOT_USERNAME": "test_admin",
            "MONGO_INITDB_ROOT_PASSWORD": "test_password",
        },
    )
    assert (result.returncode == 0) is final_ready
