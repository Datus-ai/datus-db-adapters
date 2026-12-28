import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "test.yml"
PUBLISH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "publish-package-release.yml"


@pytest.fixture
def workflow():
    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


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


def test_manual_runs_have_independent_concurrency_and_optional_target_and_mode_inputs(workflow):
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["adapters"]["required"] == "false"
    assert inputs["runner_mode"]["type"] == "choice"
    assert inputs["runner_mode"]["options"] == ["auto", "spot", "self-hosted"]
    assert inputs["runner_mode"]["default"] == "auto"
    group = workflow["concurrency"]["group"]
    assert "${{ github.event_name }}" in group
    assert "github.event_name == 'workflow_dispatch' && github.run_id" in group


@pytest.mark.parametrize(
    ("mode", "flag", "spot"),
    [("auto", "", False), ("auto", "true", True), ("spot", "false", True), ("self-hosted", "true", False)],
)
def test_oracle_joins_spot_matrix_but_runs_after_shared_compose(workflow, tmp_path, mode, flag, spot):
    jobs = workflow["jobs"]
    selection = jobs["select-integration-tests"]
    assert selection["runs-on"] == "ubuntu-latest"
    step = next(s for s in selection["steps"] if s.get("id") == "select")
    assert step["env"]["RUNNER_MODE"] == "${{ inputs.runner_mode || 'auto' }}"
    assert step["env"]["ADAPTER_SPOT_RUNNERS"] == "${{ vars.ADAPTER_SPOT_RUNNERS }}"
    assert step["env"]["ADAPTERS"] == "${{ inputs.adapters }}"
    outputs = _run_selection(tmp_path, step, adapters="postgresql,oracle,bigquery", mode=mode, flag=flag)
    assert outputs == {
        "compose": ["oracle", "postgresql"] if spot else ["postgresql"],
        "oracle": not spot,
        "hana": False,
        "cloud": ["bigquery"],
        "use_spot": spot,
        "spot_count": 2 if spot else 0,
    }
    assert selection["outputs"] == {name: "${{ steps.select.outputs." + name + " }}" for name in outputs}
    oracle = jobs["oracle-integration-tests"]
    assert "compose-integration-tests" in oracle["needs"]
    assert "needs.select-integration-tests.outputs.oracle == 'true'" in oracle["if"]
    assert any(s.get("run") == "ci/run-integration-tests.sh oracle" for s in oracle["steps"])


def _run_selection(tmp_path, step, *, adapters, mode="spot", flag="", event="workflow_dispatch"):
    output = tmp_path / "output"
    env = {
        **os.environ,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "ADAPTERS": adapters,
        "RUNNER_MODE": mode,
        "ADAPTER_SPOT_RUNNERS": flag,
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], env=env, cwd=REPO_ROOT, check=True)
    return {key: json.loads(value) for key, value in (line.split("=", 1) for line in output.read_text().splitlines())}


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_full_sweep_allocates_one_spot_runner_per_enabled_compose_target(workflow, tmp_path, event):
    step = next(s for s in workflow["jobs"]["select-integration-tests"]["steps"] if s.get("id") == "select")
    outputs = _run_selection(tmp_path, step, adapters="", event=event, mode="auto", flag="true")
    targets = tomllib.loads((REPO_ROOT / "ci/integration-targets.toml").read_text())["targets"]
    enabled = sorted(k for k, v in targets.items() if v["kind"] == "compose" and v.get("enabled", True))
    assert outputs["compose"] == enabled
    assert outputs["spot_count"] == len(enabled)
    assert outputs["hana"] is False
    assert outputs["oracle"] is False


def test_cloud_only_pilot_does_not_allocate_spot(workflow, tmp_path):
    step = next(s for s in workflow["jobs"]["select-integration-tests"]["steps"] if s.get("id") == "select")
    outputs = _run_selection(tmp_path, step, adapters="bigquery")
    assert outputs["use_spot"] is True
    assert outputs["spot_count"] == 0
    assert outputs["compose"] == []
    assert outputs["cloud"] == ["bigquery"]


def test_spot_pool_lifecycle_and_credential_isolation(workflow):
    jobs = workflow["jobs"]
    events = "github.event_name == 'merge_group' || github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    assert jobs["select-integration-tests"]["if"] == events
    assert workflow["permissions"] == {"contents": "read"}
    assert "if" not in jobs["unit-tests"]
    start, stop = jobs["spot-pool-start"], jobs["spot-pool-stop"]
    assert set(start["needs"]) == {"unit-tests", "select-integration-tests"}
    assert set(stop["needs"]) == {"select-integration-tests", "spot-pool-start", "compose-integration-tests"}
    requires_pool = (
        "needs.select-integration-tests.outputs.use_spot == 'true' && "
        "needs.select-integration-tests.outputs.spot_count != '0'"
    )
    assert start["if"] == (
        "needs.unit-tests.result == 'success' && needs.select-integration-tests.result == 'success' && " + requires_pool
    )
    assert stop["if"] == f"always() && ({events}) && {requires_pool} && needs.spot-pool-start.result != 'skipped'"
    for name, job in jobs.items():
        if name not in {"spot-pool-start", "spot-pool-stop"}:
            assert "SPOT_RUNNER_ADMIN_TOKEN" not in str(job)
            assert "SPOT_CI_AWS_ROLE_ARN" not in str(job)
            assert job.get("permissions", {}).get("id-token") != "write"
            continue
        assert job["permissions"] == {"contents": "read", "id-token": "write"}
        assert job["runs-on"] == """${{ fromJSON(vars.ADAPTER_SPOT_CONTROL_RUNNER || '"ubuntu-latest"') }}"""
        checkout, credentials, action = job["steps"]
        assert checkout["uses"].startswith("actions/checkout@")
        assert credentials["uses"].startswith("aws-actions/configure-aws-credentials@")
        assert credentials["with"]["role-to-assume"] == "${{ vars.SPOT_CI_AWS_ROLE_ARN }}"
        assert credentials["with"]["aws-region"] == "us-east-1"
        assert action["uses"] == "./.github/actions/spot-runner"
        assert action["with"]["github-token"] == "${{ secrets.SPOT_RUNNER_ADMIN_TOKEN }}"
        assert action["with"]["name"] == "integration"
        assert action["with"]["mode"] == name.removeprefix("spot-pool-")
    assert start["steps"][-1]["with"]["count"] == "${{ needs.select-integration-tests.outputs.spot_count }}"
    assert start["outputs"] == {
        "label": "${{ steps.pool.outputs.label }}",
        "instance_ids": "${{ steps.pool.outputs.instance-ids }}",
        "runner_ids": "${{ steps.pool.outputs.runner-ids }}",
    }
    assert stop["steps"][-1]["with"]["instance-ids"] == "${{ needs.spot-pool-start.outputs.instance_ids }}"
    assert stop["steps"][-1]["with"]["runner-ids"] == "${{ needs.spot-pool-start.outputs.runner_ids }}"


def test_compose_handles_skipped_pool_only_for_shared_hosts(workflow):
    compose = workflow["jobs"]["compose-integration-tests"]
    assert set(compose["needs"]) == {"unit-tests", "select-integration-tests", "spot-pool-start"}
    assert " ".join(compose["if"].split()) == (
        "always() && needs.unit-tests.result == 'success' && needs.select-integration-tests.result == 'success' && "
        "needs.select-integration-tests.outputs.compose != '[]' && "
        "((needs.select-integration-tests.outputs.use_spot == 'true' && needs.spot-pool-start.result == 'success') || "
        "(needs.select-integration-tests.outputs.use_spot != 'true' && needs.spot-pool-start.result == 'skipped'))"
    )
    runner = compose["runs-on"]
    assert "needs.select-integration-tests.outputs.use_spot == 'true'" in runner
    assert """fromJSON(format('["{0}"]', needs.spot-pool-start.outputs.label))""" in runner
    assert """matrix.adapter == 'mssql' && '["self-hosted","Linux","X64"]' || '["self-hosted"]'""" in runner


@pytest.mark.parametrize("label", ["adapter-spot-123-2-integration", "adapter-spot-123-1-integration", ""])
def test_stale_pool_fails_before_checkout_instead_of_waiting_on_a_dead_runner(workflow, label):
    compose = workflow["jobs"]["compose-integration-tests"]
    assert "format('adapter-spot-{0}-{1}-', github.run_id, github.run_attempt)" in compose["runs-on"]
    assert "|| 'ubuntu-latest'" in compose["runs-on"]
    guard = compose["steps"][0]
    assert guard["if"] == "needs.select-integration-tests.outputs.use_spot == 'true'"
    assert guard["env"]["POOL_LABEL"] == "${{ needs.spot-pool-start.outputs.label }}"
    env = {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "POOL_LABEL": label}
    result = subprocess.run(["bash", "-e", "-c", guard["run"]], env=env, capture_output=True, text=True)
    if label == "adapter-spot-123-2-integration":
        assert result.returncode == 0
    else:
        assert result.returncode != 0
        assert "Re-run all jobs" in result.stdout


@pytest.mark.parametrize(
    ("use_spot", "compose", "count", "expected"),
    [("true", "[]", "0", "skipped"), ("false", '["mysql"]', "0", "skipped"), ("true", '["oracle"]', "1", "success")],
)
def test_gate_requires_pool_success_only_for_allocated_spot_jobs(workflow, use_spot, compose, count, expected):
    gate = workflow["jobs"]["integration-tests"]
    assert "spot-pool-start" in gate["needs"]
    step = gate["steps"][0]
    assert step["env"]["SPOT_RESULT"] == "${{ needs.spot-pool-start.result }}"
    env = {key: "skipped" for key in step["env"] if key.endswith("_RESULT")}
    env.update(
        UNIT_RESULT="success",
        SELECT_RESULT="success",
        USE_SPOT=use_spot,
        SPOT_COUNT=count,
        COMPOSE_TARGETS=compose,
        COMPOSE_RESULT="skipped" if compose == "[]" else "success",
        HANA_SELECTED="false",
        ORACLE_SELECTED="false",
        CLOUD_TARGETS="[]",
    )
    for status in ("success", "skipped", "failure", "cancelled"):
        result = subprocess.run(
            ["bash", "-e", "-c", step["run"]], env={**env, "SPOT_RESULT": status}, capture_output=True, text=True
        )
        assert (result.returncode == 0) == (status == expected), result.stderr
        if status != expected:
            assert "spot-pool-start result" in result.stderr


def test_hana_is_serialized_and_requires_selected_job_success() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert 'compose.remove("hana")' in source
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
