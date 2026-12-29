"""Exercise the MSSQL ODBC client extraction without Docker."""

import os
import subprocess
from pathlib import Path

TESTKIT = Path(__file__).resolve().parents[2] / "datus-mssql" / "testkit"


def executable(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + body)
    path.chmod(0o755)


def test_prepare_odbc_extracts_driver_and_runtime_libraries(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    client_dir = tmp_path / "client"
    env_file = tmp_path / "github_env"
    calls = tmp_path / "calls"
    executable(fake_bin / "uname", 'test "$*" = "-sm"\necho "Linux x86_64"\n')
    executable(
        fake_bin / "docker",
        r"""
case "$*" in
    "compose -f $COMPOSE_FILE config --images") echo test-image ;;
    "pull --platform linux/amd64 test-image") ;;
    "create --platform linux/amd64 test-image") echo test-container ;;
    "rm test-container") ;;
    "cp test-container:/opt/microsoft/msodbcsql18 $CLIENT_DIR/")
        mkdir -p "$3/msodbcsql18/lib64"
        touch "$3/msodbcsql18/lib64/libmsodbcsql-18.5.so.1.1"
        ;;
    "cp -L "*)
        lib=${3##*/}
        case "$lib" in
            libodbc.so.2|libodbcinst.so.2|libltdl.so.7) ;;
            *) exit 1 ;;
        esac
        [[ $# == 4 && $2 == -L && $3 == "test-container:/usr/lib/x86_64-linux-gnu/$lib" ]]
        [[ $4 == "$CLIENT_DIR/lib/$lib" ]]
        touch "$4"
        ;;
    *) echo "Unexpected docker arguments: $*" >&2; exit 1 ;;
esac
echo "$1" >> "$CALLS"
""",
    )
    result = subprocess.run(
        ["bash", TESTKIT / "prepare-odbc.sh", client_dir, env_file],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "COMPOSE_FILE": str(TESTKIT / "compose.yml"),
            "CLIENT_DIR": str(client_dir),
            "CALLS": str(calls),
            "LD_LIBRARY_PATH": "/existing/lib:/other/lib",
        },
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for lib in ("libodbc.so.2", "libodbcinst.so.2", "libltdl.so.7"):
        assert (client_dir / "lib" / lib).is_file()
    assert calls.read_text().splitlines() == ["compose", "pull", "create", "cp", "cp", "cp", "cp", "rm"]
    driver = client_dir / "msodbcsql18/lib64/libmsodbcsql-18.5.so.1.1"
    assert (client_dir / "odbcinst.ini").read_text() == f"[ODBC Driver 18 for SQL Server]\nDriver={driver}\n"
    assert (
        env_file.read_text() == f"ODBCSYSINI={client_dir}\nLD_LIBRARY_PATH={client_dir}/lib:/existing/lib:/other/lib\n"
    )
