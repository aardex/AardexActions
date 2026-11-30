#!/usr/bin/env bash
set +x
set -euo pipefail

guid='^[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}$'
for input in OIDC_CLIENT_ID OIDC_TENANT_ID OIDC_SUBSCRIPTION_ID; do
  if [[ ! "${!input:-}" =~ $guid ]]; then
    printf 'Expected an Azure GUID for %s.\n' "$input" >&2
    exit 1
  fi
done

if [[ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" || -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]]; then
  echo 'GitHub OIDC is unavailable. The caller job needs id-token: write.' >&2
  exit 1
fi

for credential in \
  ARM_CLIENT_SECRET ARM_CLIENT_SECRET_FILE_PATH \
  ARM_CLIENT_CERTIFICATE ARM_CLIENT_CERTIFICATE_PATH ARM_CLIENT_CERTIFICATE_PASSWORD \
  ARM_ACCESS_KEY ARM_SAS_TOKEN AZURE_CLIENT_SECRET AZURE_CLIENT_CERTIFICATE_PATH \
  ARM_CLIENT_ID_FILE_PATH ARM_AUXILIARY_TENANT_IDS \
  ARM_METADATA_HOSTNAME ARM_METADATA_HOST \
  ARM_ADO_PIPELINE_SERVICE_CONNECTION_ID ARM_OIDC_AZURE_SERVICE_CONNECTION_ID \
  ARM_OIDC_TOKEN ARM_OIDC_TOKEN_FILE_PATH ARM_OIDC_REQUEST_URL ARM_OIDC_REQUEST_TOKEN; do
  if [[ -n "${!credential:-}" ]]; then
    printf 'Remove %s from the OIDC job environment.\n' "$credential" >&2
    exit 1
  fi
done

{
  printf 'ARM_CLIENT_ID=%s\n' "$OIDC_CLIENT_ID"
  printf 'ARM_TENANT_ID=%s\n' "$OIDC_TENANT_ID"
  printf 'ARM_SUBSCRIPTION_ID=%s\n' "$OIDC_SUBSCRIPTION_ID"
  printf '%s\n' ARM_USE_OIDC=true ARM_USE_CLI=false ARM_USE_MSI=false \
    ARM_USE_AKS_WORKLOAD_IDENTITY=false ARM_USE_AZUREAD=true ARM_ENVIRONMENT=public
} >> "$GITHUB_ENV"
