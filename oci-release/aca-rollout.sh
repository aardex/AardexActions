#!/usr/bin/env bash
# Roll an exact image out to Azure Container Apps, qualifying each candidate revision before it serves traffic, and
# restore the previous healthy revision automatically when deployment, startup or health qualification fails.
#
# - Single revision mode: ACA keeps the previous ready revision serving until the candidate passes its readiness
#   and startup probes.
# - Multiple revision mode: supported only with the Golden Path traffic contract, all traffic on the latest revision
#   (one latestRevision entry at weight 100). Traffic is pinned to the previous ready revision while the candidate
#   qualifies, then returned to latest. Weighted splits, labels and pinned revisions are rejected before any change;
#   canary deployment is out of scope.
# - Failure: any failed command or qualification after the first mutation enters restoration. Every app this run
#   changed is restored from its previous ready revision's own template (revision copy), so image, environment and
#   probes all come back. Restoration is application-only: database changes are never rolled back. Restoration is
#   reported as successful only if the restored revision passes the same health qualification. A previous release
#   that refuses the forward schema therefore yields outcome "failed" (applications must use expand/contract).
# - The script still exits non-zero after a successful restoration, so the deployment stays failed.
#
# Environment: IMAGE_REF, RESOURCE_GROUP, APPS (newline separated), WAIT_FOR_REPLICAS (true/false),
#              HEALTH_TIMEOUT (seconds, default 600), POLL (seconds, default 10), RESULTS (output JSON file),
#              REGISTRY_CHECK (default true; qualification harnesses using public images set false).
set -euo pipefail

: "${IMAGE_REF:?}" "${RESOURCE_GROUP:?}" "${APPS:?}" "${RESULTS:?}"
WAIT_FOR_REPLICAS="${WAIT_FOR_REPLICAS:-true}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-600}"
POLL="${POLL:-10}"

apps=()
while IFS= read -r app; do [[ -n "$app" ]] && apps+=("$app"); done < <(printf '%s\n' "$APPS" | sed -e 's/[[:space:]]*$//' -e 's/^[[:space:]]*//')
[[ "${#apps[@]}" -gt 0 ]] || { echo 'No Container Apps given.' >&2; exit 1; }

results='[]'
save() { printf '%s\n' "$results" > "$RESULTS"; }
set_field() { results="$(jq -c --argjson i "$1" --arg k "$2" --arg v "$3" '.[$i][$k] = $v' <<<"$results")"; save; }
show() { az containerapp show -n "$1" -g "$RESOURCE_GROUP" --query "$2" -o tsv --only-show-errors; }
rev() { az containerapp revision show -n "$1" -g "$RESOURCE_GROUP" --revision "$2" --query "$3" -o tsv --only-show-errors; }

# Wait until revision $2 of app $1 is provisioned, healthy and (optionally) running a replica.
qualify() {
  local app=$1 revision=$2 index=$3 attempt provisioning health running replicas
  for ((attempt = 0; attempt < HEALTH_TIMEOUT / POLL; attempt++)); do
    provisioning="$(rev "$app" "$revision" properties.provisioningState)"
    health="$(rev "$app" "$revision" properties.healthState)"
    running="$(rev "$app" "$revision" properties.runningState)"
    replicas="$(az containerapp replica count -n "$app" -g "$RESOURCE_GROUP" --revision "$revision" -o tsv --only-show-errors 2>/dev/null || echo 0)"
    results="$(jq -c --argjson i "$index" --arg p "$provisioning" --arg h "$health" --arg r "$replicas" --arg s "$running" \
      '.[$i].provisioning = $p | .[$i].health = $h | .[$i].replicas = $r | .[$i].running = $s' <<<"$results")"; save
    case "$provisioning/$health/$running" in
      Failed/*|*/Unhealthy/*|*/*/Failed|*/*/ActivationFailed|*/*/Degraded)
        echo "$app revision $revision failed: provisioning=$provisioning health=$health running=$running" >&2; return 1 ;;
    esac
    if [[ "$provisioning" == Provisioned && "$health" == Healthy ]] &&
       { [[ "$WAIT_FOR_REPLICAS" != true ]] || [[ "$replicas" =~ ^[1-9][0-9]*$ ]]; }; then
      return 0
    fi
    sleep "$POLL"
  done
  echo "$app revision $revision was not healthy within ${HEALTH_TIMEOUT}s." >&2
  return 1
}

route() { # Send all ingress traffic of a Multiple-mode app to one revision.
  az containerapp ingress traffic set -n "$1" -g "$RESOURCE_GROUP" --revision-weight "$2=100" --only-show-errors --output none
}
# Snapshot every app and validate the supported routing contract before any mutation.
for app in "${apps[@]}"; do
  servers="$(show "$app" 'properties.configuration.registries[].server')"
  [[ "${REGISTRY_CHECK:-true}" != true ]] || grep -qxF "${IMAGE_REF%%/*}" <<<"$servers" || {
    echo "$app has no registry entry for ${IMAGE_REF%%/*}. Apply the workload Terraform that grants AcrPull first." >&2; exit 1; }
  snapshot="$(az containerapp show -n "$app" -g "$RESOURCE_GROUP" --only-show-errors -o json | jq -c '{
    mode: .properties.configuration.activeRevisionsMode,
    traffic: (.properties.configuration.ingress.traffic // []),
    ready: .properties.latestReadyRevisionName,
    probes: ([.properties.template.containers[0].probes[]?.type] | map(ascii_downcase))}')"
  previous="$(jq -r .ready <<<"$snapshot")"
  [[ -n "$previous" && "$previous" != null ]] || { echo "$app has no ready revision to preserve." >&2; exit 1; }
  if [[ "$(jq -r .mode <<<"$snapshot")" == Multiple ]] && ! jq -e '.traffic | length == 0 or
       (length == 1 and .[0].latestRevision == true and .[0].weight == 100 and (.[0].label // "") == "")' \
       <<<"$snapshot" >/dev/null; then
    echo "$app uses Multiple revision mode with traffic $(jq -c .traffic <<<"$snapshot"). The Golden Path promoter" \
      'supports only all traffic on the latest revision; weighted splits, labels and pinned revisions are rejected.' >&2
    exit 1
  fi
  # The image that the previous ready revision actually runs, not the current (possibly newer) app template.
  image="$(rev "$app" "$previous" 'properties.template.containers[0].image')"
  [[ -n "$image" ]] || { echo "$app: cannot read the image of $previous." >&2; exit 1; }
  results="$(jq -c --arg app "$app" --arg image "$image" --argjson s "$snapshot" '. + [{app: $app, revision_mode: $s.mode,
    previous_revision: $s.ready, previous_image: $image, previous_traffic: $s.traffic,
    readiness_probe: ($s.probes | index("readiness") != null or index("startup") != null),
    revision: "", status: "pending", restoration: null}]' <<<"$results")"; save
  jq -e '.[-1].readiness_probe' <<<"$results" >/dev/null ||
    echo "::warning::$app has no readiness or startup probe; ACA can only qualify the candidate by container start."
done

multiple() { # The app's ingress uses Multiple revision mode (with the supported latest-revision contract).
  jq -e --argjson i "$1" '.[$i].revision_mode == "Multiple" and (.[$i].previous_traffic | length > 0)' <<<"$results" >/dev/null
}

# Deploy and qualify one app. Every command returns into the caller, so any failure after mutation reaches restoration.
deploy() {
  local app=$1 index=$2 previous candidate
  previous="$(jq -r --argjson i "$index" '.[$i].previous_revision' <<<"$results")"
  set_field "$index" status updating
  if multiple "$index"; then route "$app" "$previous" || return 1; fi
  az containerapp update -n "$app" -g "$RESOURCE_GROUP" --image "$IMAGE_REF" --only-show-errors --output none || return 1
  candidate="$(show "$app" properties.latestRevisionName)" || return 1
  set_field "$index" revision "$candidate"
  [[ "$(rev "$app" "$candidate" 'properties.template.containers[0].image')" == "$IMAGE_REF" ]] || {
    echo "$app revision $candidate does not run $IMAGE_REF." >&2; return 1; }
  [[ "$candidate" != "$previous" ]] || [[ "$(jq -r --argjson i "$index" '.[$i].previous_image' <<<"$results")" == "$IMAGE_REF" ]] || {
    echo "$app did not create a revision for the new digest." >&2; return 1; }
  qualify "$app" "$candidate" "$index" || return 1
  if multiple "$index"; then route "$app" latest || return 1; fi
  set_field "$index" status healthy
}

# Restore one app from its previous ready revision's template; prints the outcome.
restore() {
  local app=$1 index=$2 previous failed restored saved
  previous="$(jq -r --argjson i "$index" '.[$i].previous_revision' <<<"$results")"
  failed="$(jq -r --argjson i "$index" '.[$i].revision' <<<"$results")"
  if multiple "$index"; then route "$app" "$previous" || true; fi
  az containerapp revision copy -n "$app" -g "$RESOURCE_GROUP" --from-revision "$previous" --only-show-errors --output none || return 1
  restored="$(show "$app" properties.latestRevisionName)" || return 1
  results="$(jq -c --argjson i "$index" --arg r "$restored" '.[$i].restoration = {outcome: "qualifying", revision: $r}' <<<"$results")"
  saved="$results"
  keep() { results="$(jq -c --argjson i "$index" --argjson cur "$results" '.[$i] |= (. + {restored_health: $cur[$i].health})' <<<"$saved")"; save; }
  qualify "$app" "$restored" "$index" || { keep; return 1; }
  keep
  [[ "$(rev "$app" "$restored" 'properties.template.containers[0].image')" == "$(jq -r --argjson i "$index" '.[$i].previous_image' <<<"$results")" ]] || return 1
  if multiple "$index"; then route "$app" latest || return 1; fi
  if [[ -n "$failed" && "$failed" != "$restored" ]]; then
    az containerapp revision deactivate -n "$app" -g "$RESOURCE_GROUP" --revision "$failed" --only-show-errors --output none || true
  fi
}

failed=false
index=0
for app in "${apps[@]}"; do
  if ! deploy "$app" "$index"; then set_field "$index" status failed; failed=true; break; fi
  index=$((index + 1))
done

"$failed" || exit 0

# Restore every app this run touched, newest first. The failure result stands whatever the restoration outcome.
for ((i = index; i >= 0; i--)); do
  app="${apps[$i]}"
  [[ "$(jq -r --argjson i "$i" '.[$i].status' <<<"$results")" != pending ]] || continue
  outcome=failed
  if restore "$app" "$i"; then outcome=restored; fi
  results="$(jq -c --argjson i "$i" --arg o "$outcome" --argjson cur "$(jq -c --argjson i "$i" '.[$i].restoration // {}' <<<"$results")" \
    '.[$i].restoration = {outcome: $o, scope: "application", revision: ($cur.revision // ""),
      image: .[$i].previous_image, failed_revision: .[$i].revision}' <<<"$results")"; save
  echo "$app application restoration: $outcome$( [[ $outcome == restored ]] && jq -r --argjson i "$i" '" (" + .[$i].restoration.revision + ")"' <<<"$results")" >&2
done
exit 1
