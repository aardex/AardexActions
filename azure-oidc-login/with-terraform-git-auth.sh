#!/usr/bin/env bash
set +x
set -euo pipefail

if [[ "${AUTH_MODE:-legacy}" == legacy ]]; then
  exec "$@"
fi

[[ -n "${PRIVATE_MODULES_GITHUB_TOKEN:-}" ]] || {
  echo 'github-token input is required for private Terraform module access.' >&2
  exit 1
}

# Limit the Git settings to this command and its module fetches. Reset any
# existing GitHub helper and exclude runner-global credentials.
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_CONFIG_COUNT=5 GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_KEY_0=credential.https://github.com.username
export GIT_CONFIG_VALUE_0=x-access-token
export GIT_CONFIG_KEY_1=credential.https://github.com.helper
export GIT_CONFIG_VALUE_1=''
export GIT_CONFIG_KEY_2=credential.https://github.com.helper
export GIT_CONFIG_VALUE_2='!f() { if [ "$1" = get ]; then printf "username=x-access-token\npassword=%s\n" "$PRIVATE_MODULES_GITHUB_TOKEN"; fi; }; f'
export GIT_CONFIG_KEY_3=url.https://github.com/.insteadOf
export GIT_CONFIG_VALUE_3=ssh://git@github.com/
export GIT_CONFIG_KEY_4=url.https://github.com/.insteadOf
export GIT_CONFIG_VALUE_4=git@github.com:

exec "$@"
