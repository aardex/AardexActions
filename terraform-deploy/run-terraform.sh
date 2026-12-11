#!/usr/bin/env bash
# Publish a bounded stderr excerpt only when the caller opts in.
case "${1:-}" in
  init)
    stage=init; output=init-result.txt
    advice='Check backend access, provider and module access, and runner connectivity.' ;;
  validate)
    stage=validate; output=validate-result.txt
    advice='Check configuration and provider schema compatibility in a restricted environment.' ;;
  plan)
    stage=plan; output=result.txt
    advice='Check target access, state locking, and configuration in a restricted environment.' ;;
  apply)
    stage=apply; output=apply-result.txt
    advice='Changes may be partial. Inspect target and state before any retry.' ;;
  *)
    printf '%s\n' 'Invalid Terraform stage.' >&2
    exit 2 ;;
esac
shift
umask 077
# Keep Terraform trace output out of captures that feed workflow summaries.
unset TF_LOG TF_LOG_CORE TF_LOG_PROVIDER TF_LOG_PATH
# Replace any prior captured output so an existing file cannot retain permissive modes.
output_ready=false
diagnostic_file=''
diagnostic_file=$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/terraform-diagnostic.XXXXXXXX" 2>/dev/null) || diagnostic_file=''
trap '[[ -z "$diagnostic_file" ]] || rm -f -- "$diagnostic_file"' EXIT
if rm -f -- "$output" 2>/dev/null; then
  output_ready=true
  if [[ -n "$diagnostic_file" ]]; then
    if "$@" > "$output" 2> "$diagnostic_file"; then status=0; else status=$?; fi
    # Keep both streams on the runner; this must not change Terraform's status.
    cat "$diagnostic_file" >> "$output" 2>/dev/null || :
  elif "$@" > "$output" 2>&1; then
    status=0
  else
    status=$?
  fi
else
  status=$?
fi

# Expose only the numeric apply status; output writes must not change it.
if [[ "$stage" == apply && -n "${GITHUB_OUTPUT:-}" ]]; then
  { printf 'exit-code=%s\noutput-ready=%s\n' "$status" "$output_ready" >> "$GITHUB_OUTPUT"; } 2>/dev/null || :
fi
if [[ "$status" == 0 ]]; then
  exit 0
fi

printf '::error::Terraform %s failed (exit status %d). %s See terraform-deploy README: Failure diagnostics.\n' "$stage" "$status" "$advice"
# A summary write failure must not replace the original Terraform exit status.
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  { printf '### Terraform %s failed\n\nExit status %d. %s See terraform-deploy README: Failure diagnostics.\n' "$stage" "$status" "$advice" >> "$GITHUB_STEP_SUMMARY"; } 2>/dev/null || :
  if [[ "${TERRAFORM_PRIVATE_DIAGNOSTICS:-false}" != true && "$output_ready" == true && -n "$diagnostic_file" && -s "$diagnostic_file" ]]; then
    python3 "$(dirname "${BASH_SOURCE[0]}")/summarize-failure.py" "$diagnostic_file" 2>/dev/null || :
  elif [[ "${TERRAFORM_DIAGNOSTICS_MODE:-}" == human-readable ]]; then
    { printf '\nTerraform error details unavailable.\n' >> "$GITHUB_STEP_SUMMARY"; } 2>/dev/null || :
  fi
fi
exit "$status"
