#!/usr/bin/env bash
# Adapted from datus-db-testkit's single-use EC2 runner action.
# Each Compose job gets a JIT runner with the same run-attempt-specific label.
# Stop rediscovers resources by ownership even if start never published IDs.
set -euo pipefail

die() { echo "::error::$*" >&2; exit 1; }

[[ "$SPOT_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$ ]] || die "invalid runner group name"
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]] || die "invalid run identity"
LABEL="adapter-spot-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}-${SPOT_NAME}"
RUN_URL="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"

api() { # api METHOD PATH [JSON]
  curl -sS --fail-with-body --retry 3 -X "$1" \
    -H "Authorization: Bearer $GH_TOKEN" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/$GITHUB_REPOSITORY$2" ${3:+-d "$3"}
}

# A fine-grained PAT expires, and then no runner registers. GitHub states the
# date on every response; warn a month ahead. Never fails the start.
token_expiry() {
  local exp ts left
  exp="$(curl -sS -o /dev/null -D - -H "Authorization: Bearer $GH_TOKEN" \
    "https://api.github.com/repos/$GITHUB_REPOSITORY" |
    tr -d '\r' |
    awk -F': ' 'tolower($1) == "github-authentication-token-expiration" { print $2 }')" || return 0
  [[ -n "$exp" ]] || return 0
  ts="$(date -d "$exp" +%s 2>/dev/null)" || return 0
  left=$(( (ts - $(date +%s)) / 86400 ))
  echo "github-token expires $exp, in $left days"
  (( left > 30 )) || echo "::warning::the github-token expires in $left days ($exp); renew it before runners stop registering"
}

# Cloud-init starts the runner as the image's runner user. Poweroff terminates
# the VM after the job or at the lifetime limit if the stop job never runs.
user_data() {
  cat <<EOF
#!/bin/bash
set -euo pipefail
systemd-run --unit=dosi-max-lifetime --on-active=${MAX_LIFETIME_MINUTES}min /usr/bin/systemctl poweroff
systemd-run --unit=actions-runner --working-directory=/opt/actions-runner \\
  --setenv=JIT_CONFIG='$1' \\
  /bin/bash -c 'runuser -u runner -- ./run.sh --jitconfig "\$JIT_CONFIG"; systemctl poweroff'
EOF
}

tags() { # tags NAME -> the tags every resource of this runner carries, as JSON
  jq -nc --arg n "$1" --arg run "$RUN_URL" --arg repo "$GITHUB_REPOSITORY" --arg group "$LABEL" \
    '[{Key: "Name", Value: $n}, {Key: "dosi-ci:run", Value: $run},
      {Key: "dosi-ci:source-repo", Value: $repo}, {Key: "adapter-ci:group", Value: $group}]'
}

# A fleet reads the user data from a launch template, and the user data is
# the one thing the runners of a label do not share: it carries each one's
# registration. So each runner gets a template of its own, deleted once its
# fleet returns; `stop` deletes any that a failed start left behind.
create_template() { # create_template NAME -> template id on stdout
  local tags
  tags="$(tags "$1")"
  aws ec2 create-launch-template --output text --query LaunchTemplate.LaunchTemplateId \
    --launch-template-name "$1" \
    --tag-specifications "$(jq -nc --argjson t "$tags" '[{ResourceType: "launch-template", Tags: $t}]')" \
    --launch-template-data "$(jq -nc --arg ami "$AMI" --arg sg "$SG" \
      --argjson size "$VOLUME_SIZE" --arg ud "$(base64 <"$USER_DATA" | tr -d '\n')" --argjson t "$tags" '{
        ImageId: $ami,
        SecurityGroupIds: [$sg],
        InstanceInitiatedShutdownBehavior: "terminate",
        BlockDeviceMappings: [{DeviceName: "/dev/sda1",
          Ebs: {VolumeSize: $size, VolumeType: "gp3", Encrypted: true, DeleteOnTermination: true}}],
        UserData: $ud,
        TagSpecifications: [{ResourceType: "instance", Tags: $t},
                            {ResourceType: "volume", Tags: $t}]
      }')"
}

# One instance from every type in every zone: spot by price-capacity-optimized,
# on demand by the order of instance-types.
fleet_request() { # fleet_request TEMPLATE MARKET -> CreateFleet input JSON
  jq -nc --arg t "$1" --arg m "$2" --arg types "$INSTANCE_TYPES" --arg subnets "${subnets[*]}" '
    ($types | split(" ") | map(select(. != ""))) as $types
    | {
        Type: "instant",
        TargetCapacitySpecification: {TotalTargetCapacity: 1, DefaultTargetCapacityType: $m},
        SpotOptions: {AllocationStrategy: "price-capacity-optimized"},
        OnDemandOptions: {AllocationStrategy: "prioritized"},
        LaunchTemplateConfigs: [{
          LaunchTemplateSpecification: {LaunchTemplateId: $t, Version: "$Latest"},
          Overrides: [range($types | length) as $i | ($subnets | split(" "))[]
            | {InstanceType: $types[$i], SubnetId: ., Priority: $i}]
        }]
      }'
}

delete_template() { # delete_template ID
  aws ec2 delete-launch-template --launch-template-id "$1" >/dev/null 2>&1 || true
}

# Spot first; then, if allowed, the same on demand. A fleet reports the pools
# it could not use, one error each.
launch_anywhere() { # launch_anywhere NAME -> appends to instances
  local template market out id
  template="$(create_template "$1")"
  templates+=("$template")
  for market in $MARKETS; do
    if ! out="$(aws ec2 create-fleet --output json \
      --cli-input-json "$(fleet_request "$template" "$market")" 2>&1)"; then
      echo "::warning::$market fleet for $1: ${out##*$'\n'}"
      continue
    fi
    id="$(jq -r '.Instances[0].InstanceIds[0] // empty' <<<"$out")"
    if [[ -n "$id" ]]; then
      instances+=("$id")
      delete_template "$template"
      jq -r --arg id "$id" --arg n "$1" --arg m "$market" '.Instances[0]
        | "launched \($id) for \($n): \(.InstanceType) \($m) in \(.LaunchTemplateAndOverrides.Overrides.SubnetId)"' <<<"$out"
      return
    fi
    jq -r --arg m "$market" '.Errors[]? | .LaunchTemplateAndOverrides.Overrides as $o
      | "::warning::\($o.InstanceType // "any type") \($m) in \($o.SubnetId // "any zone"): \(.ErrorCode): \(.ErrorMessage)"' \
      <<<"$out" | sort -u
  done
  die "no instance could be launched for $1"
}

start() {
  [[ "$SPOT_COUNT" =~ ^[1-9][0-9]*$ ]] || die "count must be a positive integer, not '$SPOT_COUNT'"
  # The label also names each runner, and a name takes letters, digits, '.',
  # '-' and '_' only.
  for value in "$VOLUME_SIZE" "$MAX_LIFETIME_MINUTES" "$STARTUP_TIMEOUT_SECONDS"; do
    [[ "$value" =~ ^[1-9][0-9]*$ ]] || die "invalid resource limit"
  done
  token_expiry

  AMI="$(aws ec2 describe-images --owners self \
    --filters "Name=name,Values=${IMAGE_PREFIX}*" Name=state,Values=available \
    --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)"
  [[ "$AMI" == ami-* ]] || die "no available image named ${IMAGE_PREFIX}* in this account"
  SG="$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$SECURITY_GROUP" \
    --query 'SecurityGroups[0].GroupId' --output text)"
  [[ "$SG" == sg-* ]] || die "no security group named $SECURITY_GROUP"
  vpc="$(aws ec2 describe-security-groups --group-ids "$SG" --query 'SecurityGroups[0].VpcId' --output text)"
  read -r -a subnets <<<"$(aws ec2 describe-subnets \
    --filters "Name=vpc-id,Values=$vpc" Name=map-public-ip-on-launch,Values=true \
    --query 'Subnets[].SubnetId' --output text)"
  (( ${#subnets[@]} )) || die "no public subnet in $vpc"
  echo "image $AMI, security group $SG, ${#subnets[@]} subnets"

  case "$SPOT_MARKET" in
    spot) MARKETS=spot; [[ "$ON_DEMAND_FALLBACK" == true ]] && MARKETS+=" on-demand" ;;
    on-demand) MARKETS=on-demand ;;
    *) die "market must be spot or on-demand, not '$SPOT_MARKET'" ;;
  esac

  instances=()
  runner_ids=()
  templates=()
  # It holds the JIT registrations. The runner empties RUNNER_TEMP after
  # every job; /tmp on the CI machine keeps whatever a killed job left.
  USER_DATA="$(mktemp -p "${RUNNER_TEMP:-/tmp}")"
  # Anything that fails from here on must not leave a registration or an
  # instance behind.
  trap 'cleanup_failed_start' EXIT

  local i runner jit id encoded
  for (( i = 1; i <= SPOT_COUNT; i++ )); do
    runner="$LABEL"
    (( SPOT_COUNT == 1 )) || runner="$LABEL-$i"
    jit="$(api POST /actions/runners/generate-jitconfig \
      "$(jq -nc --arg n "$runner" --arg l "$LABEL" \
        '{name: $n, runner_group_id: 1, labels: [$l], work_folder: "_work"}')")"
    id="$(jq -r .runner.id <<<"$jit")"
    runner_ids+=("$id")
    encoded="$(jq -r .encoded_jit_config <<<"$jit")"
    echo "::add-mask::$encoded"
    user_data "$encoded" >"$USER_DATA"
    launch_anywhere "$runner"
  done
  rm -f "$USER_DATA"

  local t0=$SECONDS status online
  while :; do
    online=0
    for id in "${runner_ids[@]}"; do
      status="$(api GET "/actions/runners/$id" | jq -r .status)" || status=unknown
      if [[ "$status" == online ]]; then online=$((online + 1)); fi
    done
    (( online == SPOT_COUNT )) && break
    (( SECONDS - t0 < STARTUP_TIMEOUT_SECONDS )) ||
      die "$(( SPOT_COUNT - online )) of $SPOT_COUNT runners labelled $LABEL not online after ${STARTUP_TIMEOUT_SECONDS}s"
    sleep 5
  done
  echo "$SPOT_COUNT runners labelled $LABEL online $((SECONDS - t0))s after the last launch"

  {
    echo "label=$LABEL"
    echo "instance-ids=${instances[*]}"
    echo "runner-ids=${runner_ids[*]}"
  } >>"$GITHUB_OUTPUT"
  trap - EXIT
}

cleanup_failed_start() {
  local code=$? id
  (( code == 0 )) && return
  rm -f "$USER_DATA"
  for id in "${templates[@]-}"; do
    [[ -n "$id" ]] || continue
    delete_template "$id"
  done
  for id in "${instances[@]-}"; do
    [[ -n "$id" ]] || continue
    echo "--- console of $id"
    aws ec2 get-console-output --instance-id "$id" --latest --output text 2>/dev/null | tail -40 || true
  done
  if (( ${#instances[@]} )); then
    aws ec2 terminate-instances --instance-ids "${instances[@]}" >/dev/null || echo "::error::instance rollback failed" >&2
  fi
  for id in "${runner_ids[@]-}"; do
    [[ -n "$id" ]] || continue
    api DELETE "/actions/runners/$id" >/dev/null 2>&1 || true
  done
  exit "$code"
}

stop() {
  # Re-running failed jobs increments the attempt even when start is not re-run.
  # Discover this group's exact labels through the current attempt, even without start outputs.
  local labels group_values
  labels="$(jq -nc --arg run "$GITHUB_RUN_ID" --arg group "$SPOT_NAME" --argjson attempt "$GITHUB_RUN_ATTEMPT" \
    '[range(1; $attempt + 1) | "adapter-spot-\($run)-\(.)-\($group)"]')"
  group_values="$(jq -r 'join(",")' <<<"$labels")"
  local STOP_OWNERSHIP_FILTERS=(
    "Name=tag:dosi-ci:source-repo,Values=$GITHUB_REPOSITORY"
    "Name=tag:dosi-ci:run,Values=$RUN_URL"
    "Name=tag:adapter-ci:group,Values=$group_values"
  )

  # A failed lookup must not prevent cleanup of the other resource types.
  local live left id page=1 response count failures=0
  if ! live="$(aws ec2 describe-instances --output text \
    --filters "${STOP_OWNERSHIP_FILTERS[@]}" \
    Name=instance-state-name,Values=pending,running,stopping,stopped \
    --query 'Reservations[].Instances[].InstanceId')"; then
    failures=1
  elif [[ -n "$live" && "$live" != None ]]; then
    # shellcheck disable=SC2086
    aws ec2 terminate-instances --instance-ids $live >/dev/null || failures=1
  fi
  if left="$(aws ec2 describe-launch-templates --output text \
    --filters "${STOP_OWNERSHIP_FILTERS[@]}" --query 'LaunchTemplates[].LaunchTemplateId')"; then
    for id in $left; do
      [[ "$id" == None ]] && continue
      aws ec2 delete-launch-template --launch-template-id "$id" >/dev/null || failures=1
    done
  else
    failures=1
  fi
  # Collect before deleting, otherwise pagination shifts while walking it.
  local ids=()
  while :; do
    response="$(api GET "/actions/runners?per_page=100&page=$page")"
    while read -r id; do
      [[ -z "$id" ]] || ids+=("$id")
    done < <(jq -r --argjson labels "$labels" '.runners[] | select(any(.labels[].name; IN($labels[]))) | .id' <<<"$response")
    count="$(jq '.runners | length' <<<"$response")"
    (( count < 100 )) && break
    page=$((page + 1))
  done
  for id in "${ids[@]-}"; do
    [[ -n "$id" ]] || continue
    local code
    code="$(curl -sS --retry 3 -o /dev/null -w '%{http_code}' -X DELETE \
      -H "Authorization: Bearer $GH_TOKEN" \
      -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/$GITHUB_REPOSITORY/actions/runners/$id")" || code=000
    if [[ "$code" != 204 && "$code" != 404 ]]; then
      echo "::error::Could not remove runner $id (HTTP $code)" >&2
      failures=1
    fi
  done
  (( failures == 0 )) || die "runner cleanup failed; retry this group's stop"
  echo "runner group $LABEL cleaned"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  *) die "usage: $0 start|stop" ;;
esac
