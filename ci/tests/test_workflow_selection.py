import re
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "test.yml"
PUBLISH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "publish-package-release.yml"


def test_publish_workflow_offers_every_workspace_package() -> None:
    source = PUBLISH_WORKFLOW.read_text(encoding="utf-8")
    options = source.partition("        options:\n")[2].partition("      version:\n")[0]
    published_packages = {
        line.removeprefix("          - ").strip() for line in options.splitlines() if line.startswith("          - ")
    }
    workspace = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    workspace_packages = set(workspace["tool"]["uv"]["workspace"]["members"])

    assert published_packages == workspace_packages


def test_publish_workflow_defaults_open_source_adapter_checkboxes_to_off() -> None:
    source = PUBLISH_WORKFLOW.read_text(encoding="utf-8")
    checkboxes = dict(re.findall(r"^      (datus-[a-z0-9-]+):\n((?: {8}.*\n)+)", source, re.MULTILINE))

    assert set(checkboxes) == {
        "datus-clickhouse",
        "datus-doris",
        "datus-duckdb",
        "datus-gaussdb",
        "datus-greenplum",
        "datus-hive",
        "datus-mysql",
        "datus-postgresql",
        "datus-spark",
        "datus-sqlite",
        "datus-starrocks",
        "datus-tidb",
        "datus-trino",
    }
    assert all(
        "        type: boolean\n" in block and "        default: false\n" in block for block in checkboxes.values()
    )


def test_publish_workflow_isolates_build_from_release_credentials() -> None:
    workflow = yaml.safe_load(PUBLISH_WORKFLOW.read_text(encoding="utf-8"))
    prepare = workflow["jobs"]["prepare"]
    publish = workflow["jobs"]["publish"]
    permissions = prepare.get("permissions", workflow.get("permissions"))

    assert permissions == "read-all" or (
        isinstance(permissions, dict) and set(permissions.values()) <= {"read", "none"}
    )
    assert any(step.get("with", {}).get("persist-credentials") is False for step in prepare["steps"])
    assert any("ci.publish_package_release prepare " in step.get("run", "") for step in prepare["steps"])
    assert any(step.get("uses", "").startswith("actions/upload-artifact@") for step in prepare["steps"])
    assert "secrets." not in yaml.safe_dump(prepare)
    assert publish["needs"] == "prepare"
    assert any(step.get("uses", "").startswith("actions/download-artifact@") for step in publish["steps"])
    assert any(
        "ci.publish_package_release publish " in step.get("run", "")
        and step.get("env", {}).get("PYPI_API_TOKEN") == "${{ secrets.PYPI_API_TOKEN }}"
        for step in publish["steps"]
    )


def test_publish_workflow_builds_mongodb_manylinux_artifacts_before_handoff() -> None:
    workflow = yaml.safe_load(PUBLISH_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["prepare"]["steps"]
    native_build = next(step for step in steps if step.get("uses") == "PyO3/maturin-action@v1")
    artifact_upload = next(step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@"))

    assert native_build["with"]["manylinux"] == "2_28"
    assert "--sdist" in native_build["with"]["args"]
    assert "--auditwheel repair" in native_build["with"]["args"]
    assert steps.index(native_build) < steps.index(artifact_upload)


def test_aggregate_gate_requires_selected_jobs_to_succeed() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")

    assert "success|skipped" not in source
    assert 'if [ "$COMPOSE_TARGETS" = "[]" ]' in source
    assert 'require_result "compose-integration-tests" "$COMPOSE_RESULT" "success"' in source
    assert 'require_result "oracle-integration-tests" "$ORACLE_RESULT" "success"' in source
    assert 'require_result "hologres-cloud-tests" "$HOLOGRES_RESULT" "success"' in source
    assert 'require_result "maxcompute-cloud-tests" "$MAXCOMPUTE_RESULT" "success"' in source
    assert 'require_result "bigquery-cloud-tests" "$BIGQUERY_RESULT" "success"' in source


def test_oracle_runs_after_the_parallel_compose_matrix() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")

    assert "target for target in compose_targets if target != 'oracle'" in source
    assert "print(f\"oracle={str('oracle' in compose_targets).lower()}\")" in source
    oracle_job = source.index("  oracle-integration-tests:")
    oracle_run = source.index("run: ci/run-integration-tests.sh oracle", oracle_job)
    aggregate_job = source.index("  integration-tests:")

    assert oracle_job < oracle_run < aggregate_job
    assert "      - compose-integration-tests" in source[oracle_job:oracle_run]


def test_hana_is_serialized_and_requires_selected_job_success() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "target != 'oracle' and target != 'hana'" in source
    hana_job = source.index("  hana-integration-tests:")
    hana_run = source.index("run: ci/run-integration-tests.sh hana", hana_job)
    assert "      - compose-integration-tests" in source[hana_job:hana_run]
    assert "      - oracle-integration-tests" in source[hana_job:hana_run]
    assert "HANA_REQUIRE_INTEGRATION" in source[hana_job:hana_run]
    assert 'require_result "hana-integration-tests" "$HANA_RESULT" "success"' in source


def _declared_secrets(workflow: Path) -> set[str]:
    """Secret names a reusable workflow declares under `on.workflow_call.secrets`."""
    block = workflow.read_text(encoding="utf-8").partition("    secrets:\n")[2]
    names = set()
    for line in block.splitlines():
        if line.strip() and not line.startswith("      "):
            break
        if line.startswith("      ") and not line.startswith("        ") and line.strip().endswith(":"):
            names.add(line.strip().removesuffix(":"))
    return names


def _passed_secrets(caller_source: str, job_name: str) -> set[str]:
    """Secret names test.yml maps into a reusable workflow invocation.

    Returns an empty set for `secrets: inherit`, which passes no names at all —
    that is what makes the equality assertion below reject it.
    """
    job = caller_source.partition(f"  {job_name}:\n")[2]
    block = job.partition("    secrets:\n")[2]
    names = set()
    for line in block.splitlines():
        if not line.startswith("      "):
            break
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        names.add(stripped.partition(":")[0])
    return names


def test_cloud_workflows_receive_exactly_the_secrets_they_declare() -> None:
    """Every reusable cloud workflow declares its secrets, and the caller maps
    exactly those.

    `secrets: inherit` would hand each workflow every credential in the
    repository — the Hologres job would receive the BigQuery service account key
    and vice versa. Declaring names on both sides keeps a workflow's blast radius
    to its own provider, and equality catches the half-update where a new secret
    is added to one side only.
    """
    caller_source = WORKFLOW.read_text(encoding="utf-8")
    cloud_workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*-cloud-tests.yml"))

    assert cloud_workflows, "no cloud workflows found"

    for workflow in cloud_workflows:
        job_name = workflow.stem
        declared = _declared_secrets(workflow)
        passed = _passed_secrets(caller_source, job_name)

        assert declared, f"{workflow.name} declares no workflow_call secrets"
        assert declared == passed, f"{workflow.name} declares {sorted(declared)} but test.yml passes {sorted(passed)}"
