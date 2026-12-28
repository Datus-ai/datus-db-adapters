#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PACKAGE_SPECS=(
  "datus-sqlite:datus-sqlite/tests/unit"
  "datus-duckdb:datus-duckdb/tests/unit"
  "datus-athena:datus-athena/tests/unit"
  "datus-db-core:datus-db-core/tests/unit"
  "datus-sqlalchemy:datus-sqlalchemy/tests/unit"
  "datus-mssql:datus-mssql/tests/unit"
  "datus-mysql:datus-mysql/tests/unit"
  "datus-postgresql:datus-postgresql/tests/unit"
  "datus-clickhouse:datus-clickhouse/tests/unit"
  "datus-starrocks:datus-starrocks/tests/unit"
  "datus-doris:datus-doris/tests/unit"
  "datus-tidb:datus-tidb/tests/unit"
  "datus-trino:datus-trino/tests/unit"
  "datus-greenplum:datus-greenplum/tests/unit"
  "datus-hive:datus-hive/tests/unit"
  "datus-spark:datus-spark/tests/unit"
  "datus-redshift:datus-redshift/tests/unit"
  "datus-snowflake:datus-snowflake/tests/unit"
  "datus-clickzetta:datus-clickzetta/tests/unit"
  "datus-maxcompute:datus-maxcompute/tests/unit"
  "datus-hologres:datus-hologres/tests/unit"
  "datus-oracle:datus-oracle/tests/unit"
  "datus-hana:datus-hana/tests/unit"
  "datus-mongodb:datus-mongodb/tests/unit"
  "datus-gaussdb:datus-gaussdb/tests/unit"
  "datus-bigquery:datus-bigquery/tests/unit"
  "datus-dws:datus-dws/tests/unit"
  "datus-databricks:datus-databricks/tests/unit"
)

usage() {
  cat <<'USAGE'
Usage: ci/run-unit-tests.sh [--list] [--dry-run] [--changed base-ref] [package ...]

Runs deterministic unit tests for DB adapter workspace packages.

Options:
  --changed REF    Select impacted package targets from git diff REF...HEAD.
  --list      List configured package targets.
  --dry-run   Print selected package targets without running pytest.
  -h, --help  Show this help.
USAGE
}

require_command() {
  local command_name="$1"
  if ! command -v "$command_name" >/dev/null 2>&1; then
    echo "Missing required command: $command_name" >&2
    exit 127
  fi
}

list_packages() {
  local spec package test_path
  for spec in "${PACKAGE_SPECS[@]}"; do
    package="${spec%%:*}"
    test_path="${spec#*:}"
    printf '%s\t%s\n' "$package" "$test_path"
  done
}

is_known_package() {
  local requested="$1"
  local spec
  for spec in "${PACKAGE_SPECS[@]}"; do
    if [ "${spec%%:*}" = "$requested" ]; then
      return 0
    fi
  done
  return 1
}

requested_packages=()
selected_packages=()
changed_mode=0
changed_base=""
dry_run=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --changed)
      if [ "$#" -lt 2 ]; then
        echo "--changed requires a base ref" >&2
        usage >&2
        exit 2
      fi
      changed_mode=1
      changed_base="$2"
      shift 2
      ;;
    --list)
      list_packages
      exit 0
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      while [ "$#" -gt 0 ]; do
        requested_packages+=("$1")
        shift
      done
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      requested_packages+=("$1")
      shift
      ;;
  esac
done

if [ "$changed_mode" -eq 1 ]; then
  changed_packages=""
  if ! changed_packages="$(python3 ci/select_affected.py --base "$changed_base" --suite unit)"; then
    exit 1
  fi
  while IFS= read -r package; do
    [ -n "$package" ] && selected_packages+=("$package")
  done < <(printf '%s\n' "$changed_packages" | awk '!seen[$0]++')
else
  if [ "${#requested_packages[@]}" -gt 0 ]; then
    selected_packages=("${requested_packages[@]}")
  fi
fi

if [ "${#selected_packages[@]}" -eq 0 ] && [ "$changed_mode" -eq 1 ]; then
  echo "No package changes detected; skipping unit tests."
  exit 0
fi

# ${arr[@]+"${arr[@]}"} expands to nothing for an empty array instead of
# tripping `set -u`, which bash 3.2 — still the system bash on macOS — does.
for package in ${selected_packages[@]+"${selected_packages[@]}"}; do
  if ! is_known_package "$package"; then
    echo "Unknown package '$package'. Use --list to see valid package names." >&2
    exit 2
  fi
done

should_run_package() {
  local package="$1"
  if [ "${#selected_packages[@]}" -eq 0 ]; then
    return 0
  fi

  local requested
  for requested in ${selected_packages[@]+"${selected_packages[@]}"}; do
    if [ "$requested" = "$package" ]; then
      return 0
    fi
  done
  return 1
}

require_command uv

for spec in "${PACKAGE_SPECS[@]}"; do
  package="${spec%%:*}"
  test_path="${spec#*:}"

  if ! should_run_package "$package"; then
    continue
  fi

  if [ ! -e "$test_path" ]; then
    echo "Missing unit test path for $package: $test_path" >&2
    exit 1
  fi

  echo ""
  echo "=== Unit tests: $package ==="
  if [ "$dry_run" -eq 1 ]; then
    echo "pytest target: $test_path"
    continue
  fi

  # Keep _mongosql in site-packages so git clean cannot remove it. Rebuild
  # for MongoDB's own tests to pick up source-only changes.
  install_args=(--no-editable-package datus-mongodb)
  if [ "$package" = "datus-mongodb" ]; then
    install_args+=(--reinstall-package "$package")
  fi

  # --strict-markers turns an undeclared marker into an error instead of a
  # warning, so a typo cannot silently deselect a test. Coverage is deliberately
  # not measured here: ci/run_pr_coverage.py does that once, for the whole
  # workspace, and reports it on the pull request.
  uv run --all-packages "${install_args[@]}" --with pytest --with pandas --with pyarrow \
    pytest "$test_path" -m "not integration" --strict-markers --tb=short --verbose
done
