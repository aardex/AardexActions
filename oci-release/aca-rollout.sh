#!/usr/bin/env bash
# Roll an exact image out to Azure Container Apps, qualifying each candidate revision before it serves traffic, and
# restore the previous healthy revision automatically when deployment, startup or health qualification fails.
#
# - Single revision mode: ACA keeps the previous ready revision serving until the candidate passes its readiness
#   and startup probes.
# - Multiple revision mode: traffic is pinned to the previous ready revision while the candidate qualifies, then
#   moved to the candidate.
# - Failure: every app this run changed is restored from its previous ready revision's own template (revision
#   copy), so image, environment and probes all come back. Database changes are never rolled back; applications
#   must keep the previous release compatible with the forward schema (expand/contract).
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
settle() { # Final Multiple-mode routing to revision $2, which is the latest revision: keep a 'latest' traffic shape.
  if jq -e --argjson i "$3" '.[$i].previous_traffic | length == 1 and .[0].latestRevision == true' <<<"$results" >/dev/null; then
    route "$1" latest
  else
    route "$1" "$2"
  fi
}

# Snapshot every app before any mutation.
for app in "${apps[@]}"; do
  servers="$(show "$app" 'properties.configuration.registries[].server')"
  [[ "${REGISTRY_CHECK:-true}" != true ]] || grep -qxF "${IMAGE_REF%%/*}" <<<"$servers" || {
    echo "$app has no registry entry for ${IMAGE_REF%%/*}. Apply the workload Terraform that grants AcrPull first." >&2; exit 1; }
  snapshot="$(az containerapp show -n "$app" -g "$RESOURCE_GROUP" --only-show-errors -o json | jq -c '{
    mode: .properties.configuration.activeRevisionsMode,
    ingress: (.properties.configuration.ingress != null),
    traffic: (.properties.configuration.ingress.traffic // []),
    ready: .properties.latestReadyRevisionName,
    image: .properties.template.containers[0].image,
    probes: ([.properties.template.containers[0].probes[]?.type] | map(ascii_downcase))}')"
  previous="$(jq -r .ready <<<"$snapshot")"
  [[ -n "$previous" && "$previous" != null ]] || { echo "$app has no ready revision to preserve." >&2; exit 1; }
  results="$(jq -c --arg app "$app" --argjson s "$snapshot" '. + [{app: $app, revision_mode: $s.mode,
    previous_revision: $s.ready, previous_image: $s.image, previous_traffic: $s.traffic,
    readiness_probe: ($s.probes | index("readiness") != null or index("startup") != null),
    revision: "", status: "pending", restoration: null}]' <<<"$results")"; save
  jq -e '.[-1].readiness_probe' <<<"$results" >/dev/null ||
    echo "::warning::$app has no readiness or startup probe; ACA can only qualify the candidate by container start."
done

failed=false
index=0
for app in "${apps[@]}"; do
  mode="$(jq -r --argjson i "$index" '.[$i].revision_mode' <<<"$results")"
  previous="$(jq -r --argjson i "$index" '.[$i].previous_revision' <<<"$results")"
  ingress="$(jq -r --argjson i "$index" '.[$i].previous_traffic | length > 0' <<<"$results")"
  set_field "$index" status updating
  if [[ "$mode" == Multiple && "$ingress" == true ]]; then route "$app" "$previous"; fi
  if ! az containerapp update -n "$app" -g "$RESOURCE_GROUP" --image "$IMAGE_REF" --only-show-errors --output none; then
    set_field "$index" status failed; failed=true; break
  fi
  candidate="$(show "$app" properties.latestRevisionName)"
  set_field "$index" revision "$candidate"
  if [[ "$(show "$app" 'properties.template.containers[0].image')" != "$IMAGE_REF" ]]; then
    echo "$app did not retain $IMAGE_REF." >&2; set_field "$index" status failed; failed=true; break
  fi
  if [[ "$candidate" == "$previous" ]] && [[ "$(jq -r --argjson i "$index" '.[$i].previous_image' <<<"$results")" != "$IMAGE_REF" ]]; then
    echo "$app did not create a revision for the new digest." >&2; set_field "$index" status failed; failed=true; break
  fi
  if ! qualify "$app" "$candidate" "$index"; then set_field "$index" status failed; failed=true; break; fi
  if [[ "$mode" == Multiple && "$ingress" == true ]]; then settle "$app" "$candidate" "$index"; fi
  set_field "$index" status healthy
  index=$((index + 1))
done

"$failed" || exit 0

# Restore every app this run touched, newest first. The failure result stands whatever the restoration outcome.
for ((i = index; i >= 0; i--)); do
  app="${apps[$i]}"
  [[ "$(jq -r --argjson i "$i" '.[$i].status' <<<"$results")" != pending ]] || continue
  previous="$(jq -r --argjson i "$i" '.[$i].previous_revision' <<<"$results")"
  mode="$(jq -r --argjson i "$i" '.[$i].revision_mode' <<<"$results")"
  ingress="$(jq -r --argjson i "$i" '.[$i].previous_traffic | length > 0' <<<"$results")"
  outcome=failed restored=""
  if [[ "$mode" == Multiple && "$ingress" == true ]]; then route "$app" "$previous" || true; fi
  if az containerapp revision copy -n "$app" -g "$RESOURCE_GROUP" --from-revision "$previous" --only-show-errors --output none; then
    restored="$(show "$app" properties.latestRevisionName)"
    saved="$results"
    if qualify "$app" "$restored" "$i" && [[ "$(rev "$app" "$restored" 'properties.template.containers[0].image')" == \
         "$(jq -r --argjson i "$i" '.[$i].previous_image' <<<"$saved")" ]]; then
      outcome=restored
      if [[ "$mode" == Multiple && "$ingress" == true ]]; then settle "$app" "$restored" "$i" || outcome=failed; fi
      failed_revision="$(jq -r --argjson i "$i" '.[$i].revision' <<<"$saved")"
      if [[ -n "$failed_revision" && "$failed_revision" != "$restored" ]]; then
        az containerapp revision deactivate -n "$app" -g "$RESOURCE_GROUP" --revision "$failed_revision" --only-show-errors --output none || true
      fi
    fi
    # Keep the candidate's own health readings; record the restoration separately.
    results="$(jq -c --argjson i "$i" --argjson cur "$results" \
      '.[$i] |= (. + {restored_health: $cur[$i].health})' <<<"$saved")"
  fi
  results="$(jq -c --argjson i "$i" --arg o "$outcome" --arg r "$restored" \
    '.[$i].restoration = {outcome: $o, revision: $r, image: .[$i].previous_image, failed_revision: .[$i].revision}' <<<"$results")"; save
  echo "$app restoration: $outcome${restored:+ ($restored)}" >&2
done
exit 1
