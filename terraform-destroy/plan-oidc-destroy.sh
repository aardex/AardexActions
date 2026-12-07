#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

command=(terraform plan -destroy -input=false -no-color)
if [[ -f "$DESTROY_FILES/terraform.tfvars" ]]; then
  command+=("-var-file=$DESTROY_FILES/terraform.tfvars")
elif [[ -f terraform.tfvars ]]; then
  command+=("-var-file=terraform.tfvars")
fi

if [[ -n "$PLAN_ARGS" ]]; then
  # Keep the existing whitespace-separated plan-args contract, without globbing.
  read -r -a args <<< "${PLAN_ARGS//$'\n'/ }"
  command+=("${args[@]}")
fi

status=0
"${command[@]}" "-out=$DESTROY_FILES/tfdestroy.tfplan" > "$DESTROY_FILES/plan.txt" 2>&1 || status=$?
case "$status" in
  0|2) ;;
  *) echo 'Terraform destroy planning failed.' >&2; exit "$status" ;;
esac
