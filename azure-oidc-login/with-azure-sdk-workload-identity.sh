#!/usr/bin/env bash
set +x
set -euo pipefail

# Opt-in for OIDC Terraform runs whose providers authenticate through the Azure SDK's DefaultAzureCredential
# (for example the PostgreSQL provider's Entra login). azurerm/azuread use ARM_USE_OIDC natively; SDK consumers
# need WorkloadIdentityCredential: the job's GitHub OIDC token in a private file, refreshed for the whole run
# because GitHub OIDC tokens are short-lived. Legacy runs and runs without the opt-in are unchanged.
if [[ "${AUTH_MODE:-legacy}" != oidc || "${AZURE_SDK_WORKLOAD_IDENTITY:-false}" != true ]]; then
  exec "$@"
fi

guid='^[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}$'
[[ "${ARM_CLIENT_ID:-}" =~ $guid && "${ARM_TENANT_ID:-}" =~ $guid ]] || {
  echo 'Azure SDK workload identity needs the native OIDC client and tenant (ARM_CLIENT_ID, ARM_TENANT_ID).' >&2
  exit 1
}
[[ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" && -n "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]] || {
  echo 'GitHub OIDC is unavailable. The caller job needs id-token: write.' >&2
  exit 1
}

umask 077
directory=$(mktemp -d "${RUNNER_TEMP:-/tmp}/azure-sdk-oidc.XXXXXX")
token_file="$directory/federated-token"

fetch_token() {
  local next="$directory/federated-token.next"
  curl -fsS --retry 3 --max-time 20 \
    -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
    "${ACTIONS_ID_TOKEN_REQUEST_URL}&audience=api://AzureADTokenExchange" | jq -er '.value' > "$next" &&
    [[ -s "$next" ]] && mv -f -- "$next" "$token_file"
}

fetch_token || { echo 'Could not obtain the GitHub OIDC token for Azure SDK workload identity.' >&2; rm -rf -- "$directory"; exit 1; }
# The refresher's sleep is interruptible and detached from the step's output, so cleanup ends it at once.
(
  trap 'kill "$pause" 2>/dev/null; exit 0' TERM
  while :; do
    sleep "${AZURE_SDK_TOKEN_REFRESH_SECONDS:-60}" &
    pause=$!
    wait "$pause"
    fetch_token || true
  done
) </dev/null >/dev/null 2>&1 &
refresher=$!
cleanup() {
  kill "$refresher" 2>/dev/null || true
  wait "$refresher" 2>/dev/null || true
  rm -rf -- "$directory"
}
trap cleanup EXIT

unset AZURE_CLIENT_SECRET AZURE_CLIENT_CERTIFICATE_PATH AZURE_CLIENT_CERTIFICATE_PASSWORD AZURE_USERNAME AZURE_PASSWORD
export AZURE_CLIENT_ID="$ARM_CLIENT_ID" AZURE_TENANT_ID="$ARM_TENANT_ID" AZURE_FEDERATED_TOKEN_FILE="$token_file"
export AZURE_AUTHORITY_HOST=https://login.microsoftonline.com/

set +e
"$@"
status=$?
set -e
exit "$status"
