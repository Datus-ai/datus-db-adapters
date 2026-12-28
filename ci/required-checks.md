# Required Checks

This repository owns the primary correctness signal for Datus database adapter
packages. Datus-agent nightly consumes this repository as a cross-repository
integration signal, but it does not replace this repository's own required
checks.

The status context names below are GitHub ruleset contracts. Keep workflow names
and job names stable, or update the ruleset and this document in the same change.

## PR Required Checks

- `Title Check / title-check`
- `Python Format Check / format-check`
- `Adapter CI / unit-tests`

On `pull_request`, Adapter CI runs only `unit-tests`. It has no Spot admin
token or AWS OIDC permission and starts no database services. The shared
impact selector computes transitive workspace dependents, runs their unit tests,
and builds/imports packages whose runtime code or package metadata changed.
Documentation, release tooling, and unit-test-only changes do not select live
database targets.

## Merge Queue Required Checks

- `Adapter CI / unit-tests`
- `Adapter CI / integration-tests`

`Adapter CI / integration-tests` is a stable aggregate gate. Merge queue runs
select only affected Compose and cloud targets from the transitive package graph:

- Runtime package changes select that package and its transitive dependents.
- Integration tests, Compose files, readiness probes, and target definitions
  select only their owning target.
- Version-only and internal lower-bound-only package changes use package smoke
  checks instead of database tests.
- Shared unit and package-smoke infrastructure changes exercise every workspace
  package without starting databases.
- Shared selection, dependency-lock, and common workflow changes expand to all
  relevant targets.
- Changes to the Spot action definition or runner script select all enabled
  Compose targets.

## Integration runners and manual pilots

The Monday schedule runs every enabled integration target. A manual dispatch
does the same when `adapters` is empty. Set `adapters` to a comma-separated list
such as `postgresql,oracle` to limit integration coverage for a pilot. Unknown
or disabled targets fail selection. Each dispatch has its own concurrency group
so it cannot cancel the weekly run or another pilot.

- `runner_mode=auto` (default) uses Spot when the repository variable
  `ADAPTER_SPOT_RUNNERS` is `true`. Merge queue and weekly runs also follow
  this variable. Unset it or set it to `false` to return to shared runners.
- `runner_mode=self-hosted` forces shared runners for this dispatch. Oracle
  runs after the parallel Compose matrix to isolate its heavy 19c cold DBCA
  initialization. MSSQL requires Linux x64.
- `runner_mode=spot` forces a single-use EC2 runner per Compose target. Oracle
  runs in parallel on its own VM. The action tries on-demand capacity if Spot
  capacity runs out. A failed pool start fails the gate. Cloud jobs and the
  separate, disabled HANA job never consume a pool slot.

Only `spot-pool-start` and `spot-pool-stop` use the `SPOT_RUNNER_ADMIN_TOKEN`
secret and OIDC role configured by `SPOT_CI_AWS_ROLE_ARN` in `us-east-1`.
The [db-adapters-runners inline policy](../.github/actions/spot-runner/iam-policy.json)
records the repository-specific permissions for the shared runner infrastructure.
Control jobs default to `ubuntu-latest`. To override them set
`ADAPTER_SPOT_CONTROL_RUNNER` to a JSON runner string or array of labels.

The gate requires pool startup to succeed only for a nonempty Spot matrix
and requires it to be skipped otherwise. Cleanup runs independently after
Compose, including on failed starts. It discovers instances and launch templates
by repository, run URL and group tags and removes GitHub registrations by
the matching run-attempt label even if startup published no IDs. VMs shut down
after the job or at the 120-minute limit. Use **Re-run all jobs** or dispatch
again to get a fresh pool. A partial rerun with an old label fails before checkout.

## Shared runner and cache behavior

Shared runners may already host unrelated services. The Doris CI target lets
Docker allocate its loopback HTTP management port instead of reserving `48030`;
the suite uses its separate SQL endpoint. An explicit `DORIS_HTTP_HOST_PORT`
override is still honored. Do not stop unrelated containers to free a CI port.

Validation workflows use `.github/actions/setup-uv` to restore complete uv cache
snapshots into `.cache/uv` in each runner's own checkout. Jobs write to their own
copies; GitHub's immutable snapshot is the only shared state. The archive uses a
relative path so runners with different workspace roots can reuse it. Cache keys
include OS, architecture, Python compatibility version, exact uv version, package
metadata and the cache implementation; no fallback keys restore older snapshots.
When its event has cache-write access, a successful job on a cache miss saves
the snapshot for subsequent jobs within the same cache scope. The first cold
run still pays setup costs. PR-triggered snapshots belong to the PR merge ref;
they do not populate the default branch's cache.

Coverage runs on `pull_request_target`, with read-only access to default-branch
caches. A coverage miss stays cold until a trusted default-branch job saves the
matching key: the scheduled Adapter CI run or a manual dispatch of Adapter CI
on `main` is the cache writer. Do not grant coverage a write-capable cache mode
for PR code. See [GitHub's cache access rules](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#cache-access-for-low-trust-workflow-triggers).

Snapshots retain both sources and wheels: merge-group run `39930406280` restored
an incomplete PyHive source cache and failed before pytest because `setup.py` and
`pyproject.toml` were missing. The cache action does not prune source files before
saving. Before installation, `ci/uv_cache.py` invalidates incomplete PyPI source
entries through `uv cache clean <package>` while preserving healthy packages.
Repair failures fail the job; dependency installation and tests are not retried.
The pinned uv version and namespace can be advanced together after validation.

MaxCompute is explicitly disabled in
`ci/integration-targets.toml` until a live CI instance and repository secrets
are available. Its standalone workflow remains available for explicit
validation after credentials are provisioned. Packages without a configured
live target, including ClickZetta, Redshift, and Snowflake, continue to run
unit and package-smoke checks without blocking the merge queue on a database
that CI cannot access.

## Bypass Policy

Bypass should be reserved for CI bootstrap or incident recovery. A bypass merge
should explain the reason in the PR or a follow-up issue, then restore the
required checks as soon as the repository can validate normally again.
