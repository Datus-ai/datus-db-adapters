"""Exercise the runner action against fake AWS and GitHub CLIs, never the cloud."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ACTION = Path(__file__).resolve().parents[2] / ".github/actions/spot-runner"
LABEL = "adapter-spot-123-2-integration"
REPO = "Datus-ai/datus-db-adapters"
STUB = r"""
import json
import os
import sys
from pathlib import Path

path = Path(os.environ["SPOT_STUB_STATE"])
state = json.loads(path.read_text())
args = sys.argv[1:]
kind = Path(sys.argv[0]).name
state["calls"].append([kind, args])


def flag(name):
    return args[args.index(name) + 1]


def matches(resource):
    for arg in args:
        if arg.startswith("Name=tag:"):
            key, value = arg.removeprefix("Name=tag:").split(",Values=")
            if resource["tags"].get(key) not in value.split(","):
                return False
    return True


if kind == "aws":
    op = args[1]
    if op == "describe-images":
        print("ami-test")
    elif op == "describe-security-groups":
        print("vpc-test" if "VpcId" in flag("--query") else "sg-test")
    elif op == "describe-subnets":
        print("subnet-test")
    elif op == "create-launch-template":
        tags = json.loads(flag("--tag-specifications"))[0]["Tags"]
        state["templates"].append({"id": "lt-test", "tags": {t["Key"]: t["Value"] for t in tags}})
        print("lt-test")
    elif op == "create-fleet":
        request = json.loads(flag("--cli-input-json"))
        market = request["TargetCapacitySpecification"]["DefaultTargetCapacityType"]
        if (market == "spot" and os.environ.get("SPOT_STUB_NO_SPOT")) or (
            len(state["instances"]) >= int(os.environ.get("SPOT_STUB_FAIL_AFTER", "999"))
        ):
            print(json.dumps({"Errors": [{"ErrorCode": "InsufficientInstanceCapacity"}]}))
        else:
            instance_id = "i-test-" + str(len(state["instances"]) + 1)
            state["instances"].append({"id": instance_id, "tags": state["templates"][-1]["tags"]})
            print(json.dumps({"Instances": [{"InstanceIds": [instance_id], "InstanceType": "m7i.2xlarge",
                  "LaunchTemplateAndOverrides": {"Overrides": {"SubnetId": "subnet-test"}}}]}))
    elif op in ("describe-instances", "describe-launch-templates"):
        if op == "describe-instances" and os.environ.get("SPOT_STUB_LOOKUP_DENIED"):
            sys.exit("UnauthorizedOperation: DescribeInstances")
        family = "instances" if op == "describe-instances" else "templates"
        print(" ".join(r["id"] for r in state[family] if matches(r)))
    elif op == "terminate-instances":
        ids = args[args.index("--instance-ids") + 1:]
        state["instances"] = [r for r in state["instances"] if r["id"] not in ids]
    elif op == "delete-launch-template":
        if os.environ.get("SPOT_STUB_TEMPLATE_DELETE_DENIED"):
            sys.exit("UnauthorizedOperation: DeleteLaunchTemplate")
        state["templates"] = [r for r in state["templates"] if r["id"] != flag("--launch-template-id")]
    elif op != "get-console-output":
        raise AssertionError(args)
else:
    url = next(a for a in args if a.startswith("https://"))
    repo_url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}"
    assert url == repo_url or url.startswith(repo_url + "/")
    method = flag("-X") if "-X" in args else "GET"
    if "generate-jitconfig" in url:
        body = json.loads(flag("-d"))
        runner = {"id": len(state["runners"]) + 1, "name": body["name"],
                  "labels": [{"name": x} for x in body["labels"]], "status": "online"}
        state["runners"].append(runner)
        print(json.dumps({"runner": runner, "encoded_jit_config": "test-only-jit"}))
    elif method == "DELETE":
        if os.environ.get("SPOT_STUB_DELETE_DENIED"):
            print("403")
        else:
            state["runners"] = [r for r in state["runners"] if str(r["id"]) != url.rsplit("/", 1)[-1]]
            if "-w" in args:
                print("204")
    elif "/actions/runners?" in url:
        page = int(url.split("page=")[-1])
        print(json.dumps({"runners": state["runners"][(page-1)*100:page*100]}))
    elif "/actions/runners/" in url:
        print(json.dumps({"status": "online"}))
path.write_text(json.dumps(state))
"""


@pytest.fixture
def fake_cloud(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"calls": [], "instances": [], "templates": [], "runners": []}))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("aws", "curl"):
        path = bin_dir / name
        path.write_text("#!" + sys.executable + "\n" + STUB)
        path.chmod(0o755)
    action = yaml.safe_load((ACTION / "action.yml").read_text())
    env = {
        "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
        "SPOT_STUB_STATE": str(state),
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "RUNNER_TEMP": str(tmp_path),
        "SPOT_NAME": "integration",
        "GH_TOKEN": "test-only-token",
    }
    for key, expression in action["runs"]["steps"][0]["env"].items():
        source = action["inputs"][expression.removeprefix("${{ inputs.").removesuffix(" }}")]
        if "default" in source:
            env[key] = source["default"]
    return state, env


def invoke(env, mode):
    return subprocess.run([ACTION / "spot-runner.sh", mode], env=env, capture_output=True, text=True, timeout=20)


def fleet_requests(state):
    return [
        json.loads(args[args.index("--cli-input-json") + 1])
        for kind, args in state["calls"]
        if kind == "aws" and args[1] == "create-fleet"
    ]


def test_batch_pool_has_one_ephemeral_registration_per_worker(fake_cloud):
    path, env = fake_cloud
    result = invoke({**env, "SPOT_COUNT": "3"}, "start")
    assert result.returncode == 0, result.stderr
    state = json.loads(path.read_text())
    assert len(state["instances"]) == len(state["runners"]) == 3
    assert not state["templates"]
    assert {r["name"] for r in state["runners"]} == {f"{LABEL}-{i}" for i in range(1, 4)}
    assert all(r["labels"] == [{"name": LABEL}] for r in state["runners"])
    assert Path(env["GITHUB_OUTPUT"]).read_text().splitlines() == [
        f"label={LABEL}",
        "instance-ids=i-test-1 i-test-2 i-test-3",
        "runner-ids=1 2 3",
    ]
    assert invoke(env, "stop").returncode == 0
    state = json.loads(path.read_text())
    assert not state["instances"] and not state["runners"]


def test_launch_defaults_and_ownership(fake_cloud):
    path, env = fake_cloud
    assert invoke(env, "start").returncode == 0
    state = json.loads(path.read_text())
    calls = {args[1]: args for kind, args in state["calls"] if kind == "aws"}
    assert "Name=name,Values=dosi-ci-ubuntu24-x64-*" in calls["describe-images"]
    assert env["SECURITY_GROUP"] == "dosi-ci-runner"
    assert env["MAX_LIFETIME_MINUTES"] == "120"
    assert env["STARTUP_TIMEOUT_SECONDS"] == "300"
    args = calls["create-launch-template"]
    spec = json.loads(args[args.index("--launch-template-data") + 1])
    assert spec["InstanceInitiatedShutdownBehavior"] == "terminate"
    assert spec["BlockDeviceMappings"][0]["Ebs"] == {
        "VolumeSize": 100,
        "VolumeType": "gp3",
        "Encrypted": True,
        "DeleteOnTermination": True,
    }
    tags = state["instances"][0]["tags"]
    assert tags == {
        "Name": LABEL,
        "dosi-ci:run": f"https://github.com/{REPO}/actions/runs/123",
        "dosi-ci:source-repo": REPO,
        "adapter-ci:group": LABEL,
    }
    assert {s["ResourceType"]: {t["Key"]: t["Value"] for t in s["Tags"]} for s in spec["TagSpecifications"]} == {
        "instance": tags,
        "volume": tags,
    }
    overrides = fleet_requests(state)[0]["LaunchTemplateConfigs"][0]["Overrides"]
    assert [item["InstanceType"] for item in overrides] == [
        "m7i.2xlarge",
        "m6i.2xlarge",
        "m7a.2xlarge",
        "m6a.2xlarge",
        "m5.2xlarge",
        "m5a.2xlarge",
    ]


def test_retried_stop_cleans_all_resources_leaked_by_previous_attempt(fake_cloud):
    path, env = fake_cloud
    first = {**env, "GITHUB_RUN_ATTEMPT": "1", "SPOT_STUB_TEMPLATE_DELETE_DENIED": "1"}
    assert invoke(first, "start").returncode == 0
    result = invoke({**first, "SPOT_STUB_LOOKUP_DENIED": "1", "SPOT_STUB_DELETE_DENIED": "1"}, "stop")
    assert result.returncode != 0
    assert "cleanup failed" in result.stderr
    state = json.loads(path.read_text())
    assert len(state["instances"]) == len(state["templates"]) == len(state["runners"]) == 1

    result = invoke({**env, "GITHUB_RUN_ATTEMPT": "2"}, "stop")
    assert result.returncode == 0, result.stderr
    state = json.loads(path.read_text())
    assert not state["instances"] and not state["templates"] and not state["runners"]


def test_stop_without_outputs_is_repeatable_and_scoped_to_repo_run_group_and_attempt(fake_cloud):
    path, env = fake_cloud
    assert invoke(env, "start").returncode == 0
    Path(env["GITHUB_OUTPUT"]).unlink()
    state = json.loads(path.read_text())
    owned = state["instances"][0]["tags"]
    state["templates"].append({"id": "left-behind", "tags": owned})
    other_labels = ["adapter-spot-123-1-other", "adapter-spot-123-3-integration", "adapter-spot-456-2-integration"]
    for label in other_labels:
        state["runners"].append({"id": label, "labels": [{"name": label}]})
    others = [
        {"id": value, "tags": {**owned, key: value}}
        for key, value in [
            *(("adapter-ci:group", label) for label in other_labels),
            ("dosi-ci:run", "other-run"),
            ("dosi-ci:source-repo", "other-repo"),
        ]
    ]
    state["instances"].extend(others)
    state["templates"].extend(others)
    path.write_text(json.dumps(state))
    for _ in range(2):
        result = invoke(env, "stop")
        assert result.returncode == 0, result.stderr
        final = json.loads(path.read_text())
        assert final["instances"] == final["templates"] == others
        assert [r["id"] for r in final["runners"]] == other_labels


def test_no_spot_capacity_falls_back_to_on_demand(fake_cloud):
    path, env = fake_cloud
    result = invoke({**env, "SPOT_STUB_NO_SPOT": "1"}, "start")
    assert result.returncode == 0, result.stderr
    state = json.loads(path.read_text())
    assert [r["TargetCapacitySpecification"]["DefaultTargetCapacityType"] for r in fleet_requests(state)] == [
        "spot",
        "on-demand",
    ]
    assert len(state["instances"]) == len(state["runners"]) == 1


@pytest.mark.parametrize("launched", [0, 1])
def test_no_capacity_rolls_back_every_owned_resource(fake_cloud, launched):
    path, env = fake_cloud
    result = invoke({**env, "SPOT_COUNT": "3", "SPOT_STUB_FAIL_AFTER": str(launched)}, "start")
    assert result.returncode != 0
    assert "no instance could be launched" in result.stderr
    state = json.loads(path.read_text())
    assert not state["instances"] and not state["templates"] and not state["runners"]
    assert len(fleet_requests(state)) == launched + 2


@pytest.mark.parametrize(
    ("fault", "error", "remaining"),
    [
        ("SPOT_STUB_DELETE_DENIED", "HTTP 403", "runners"),
        ("SPOT_STUB_LOOKUP_DENIED", "UnauthorizedOperation: DescribeInstances", "instances"),
    ],
)
def test_stop_reports_permission_failure_and_can_retry(fake_cloud, fault, error, remaining):
    path, env = fake_cloud
    assert invoke(env, "start").returncode == 0
    result = invoke({**env, fault: "1"}, "stop")
    assert result.returncode != 0
    assert "cleanup failed" in result.stderr
    assert error in result.stderr
    state = json.loads(path.read_text())
    assert {key for key in ("instances", "templates", "runners") if state[key]} == {remaining}
    assert invoke(env, "stop").returncode == 0
    state = json.loads(path.read_text())
    assert not state["instances"] and not state["runners"]


def test_invalid_identity_does_not_call_cloud(fake_cloud):
    path, env = fake_cloud
    assert invoke({**env, "SPOT_NAME": "bad/name"}, "start").returncode != 0
    assert not json.loads(path.read_text())["calls"]
