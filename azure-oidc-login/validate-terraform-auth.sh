#!/usr/bin/env bash
set +x
set -euo pipefail

fail() {
  printf '%s\n' "$1" >&2
  exit 1
}

reuse=${REUSE_OIDC_SESSION-false}
case "$reuse" in
  true|false) ;;
  *) fail 'reuse-oidc-session must be true or false.' ;;
esac

case "${AUTH_MODE:-}" in
  legacy)
    [[ "${HAS_AZURE_CREDENTIALS:-false}" == true ]] || fail 'Legacy authentication requires azure-credentials.'
    [[ -z "${OIDC_CLIENT_ID:-}" && -z "${OIDC_TENANT_ID:-}" && "$reuse" == false ]] ||
      fail 'OIDC inputs require auth-mode: oidc.'
    exit 0 ;;
  oidc)
    [[ "${HAS_AZURE_CREDENTIALS:-false}" == false ]] ||
      fail 'Remove azure-credentials when using auth-mode: oidc.' ;;
  *) fail 'auth-mode must be legacy or oidc.' ;;
esac

[[ -n "${AZURE_CONFIG_DIR:-}" && -n "${RUNNER_TEMP:-}" ]] ||
  fail 'Set AZURE_CONFIG_DIR to an isolated directory under RUNNER_TEMP.'
profile=$(cd -- "$AZURE_CONFIG_DIR" && pwd -P) ||
  fail 'Create the Azure CLI profile directory before using OIDC.'
runner_temp=$(cd -- "$RUNNER_TEMP" && pwd -P) ||
  fail 'Cannot resolve RUNNER_TEMP.'
[[ "$profile" == "$runner_temp/"* ]] ||
  fail 'AZURE_CONFIG_DIR must resolve to a directory under RUNNER_TEMP.'

auth_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# Reuse the Azure login checks for identifiers, GitHub OIDC availability and
# inherited credentials. Validation alone leaves the job environment intact.
GITHUB_ENV=/dev/null bash "$auth_dir/prepare-env.sh"

if [[ "$reuse" == false ]]; then
  entry=$(find "$profile" -mindepth 1 -maxdepth 1 -print -quit)
  [[ -z "$entry" ]] || fail 'Use an empty Azure CLI profile for OIDC login.'
  exit 0
fi

# Only a successful shared OIDC login in the calling job records this context.
# Azure CLI account metadata alone does not identify the authentication method.
context=$(bash "$auth_dir/terraform-session-context.sh") ||
  fail 'Cannot resolve the Azure OIDC session context.'
[[ "${TF_AZURE_OIDC_SESSION:-}" == "$context" ]] ||
  fail 'Reuse requires the OIDC session established by the calling action in this job.'

# Also check the configured Terraform identity and the actual Azure CLI account.
[[ "${ARM_CLIENT_ID:-}" == "$OIDC_CLIENT_ID" &&
   "${ARM_TENANT_ID:-}" == "$OIDC_TENANT_ID" &&
   "${ARM_SUBSCRIPTION_ID:-}" == "$OIDC_SUBSCRIPTION_ID" &&
   "${ARM_USE_OIDC:-}" == true &&
   "${ARM_USE_AZUREAD:-}" == true &&
   "${ARM_USE_CLI:-}" == false &&
   "${ARM_USE_MSI:-}" == false &&
   "${ARM_USE_AKS_WORKLOAD_IDENTITY:-}" == false &&
   "${ARM_ENVIRONMENT:-}" == public ]] ||
  fail 'Terraform must already be configured for the requested OIDC identity.'

if ! az account show --only-show-errors --output json 2>/dev/null |
  jq -e --arg client "$OIDC_CLIENT_ID" --arg tenant "$OIDC_TENANT_ID" --arg subscription "$OIDC_SUBSCRIPTION_ID" '
    .user.type == "servicePrincipal" and
    (.user.name | ascii_downcase) == ($client | ascii_downcase) and
    (.tenantId | ascii_downcase) == ($tenant | ascii_downcase) and
    (.id | ascii_downcase) == ($subscription | ascii_downcase)
  ' >/dev/null 2>&1; then
  fail 'The Azure CLI session does not match the requested OIDC identity and subscription.'
fi
