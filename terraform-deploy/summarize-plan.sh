#!/usr/bin/env bash
# Buffer only the rendered summary until both Terraform and the formatter succeed.
set -o pipefail
if [[ "${PLAN_OUTCOME:-}" != success ]]; then
  reason='plan did not succeed'
elif [[ ! -f tfplan.tfplan ]]; then
  reason='saved plan is missing'
else
  umask 077
  quarantine=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/terraform-summary.XXXXXXXX") || exit 1
  trap 'rm -rf -- "$quarantine"' EXIT
  if terraform show -json tfplan.tfplan 2>/dev/null |
      GITHUB_STEP_SUMMARY="$quarantine/summary" GITHUB_OUTPUT="$quarantine/outputs" \
      python3 "$(dirname "$0")/summarize-plan.py" 2>/dev/null &&
      cat "$quarantine/summary" >> "$GITHUB_STEP_SUMMARY"; then
    if [[ -n "${GITHUB_OUTPUT:-}" ]]; then cat "$quarantine/outputs" >> "$GITHUB_OUTPUT"; fi
    exit 0
  fi
  reason='plan could not be summarized'
fi
printf '### Terraform plan\n\nSanitized overview unavailable (%s). No aggregate counts were published.\n' "$reason" >> "$GITHUB_STEP_SUMMARY"
