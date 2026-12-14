#!/usr/bin/env bash
set +x
set -euo pipefail

profile=$(cd -- "$AZURE_CONFIG_DIR" && pwd -P)
digest=$(printf '%s\0' "$profile" "$GITHUB_REPOSITORY" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" "$GITHUB_JOB" \
  "$OIDC_CLIENT_ID" "$OIDC_TENANT_ID" "$OIDC_SUBSCRIPTION_ID" | openssl dgst -sha256)
printf '%s\n' "${digest##* }"
