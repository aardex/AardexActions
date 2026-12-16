# Production operation approval

GitHub Team does not offer Environment required reviewers for private repositories. Production apply, promotion and
rollback therefore reuse the Managed Release approval model: an independent human approves a PR at its exact head.

1. Before the operation, open a PR to the protected trunk. It adds or updates exactly one record:

   ```json
   // .github/production/<name>.json
   {"operation": "promote", "environment": "prod",
    "artifact": "acradxinframgmeun.azurecr.io/mma-backend-api@sha256:<digest>",
    "reason": "Release 2.4.0"}
   ```

   - `operation` is `promote`, `rollback` or `apply`.
   - `artifact` is the exact image reference with its digest, or the saved Terraform plan ID produced by the
     Production plan, which itself needs no approval.

2. One member of the approver team approves the exact head, then a human merges it.
   - CODEOWNERS (`/.github/production/ @aardex/developers`) together with code-owner review on the trunk ruleset
     restricts who can approve.
   - Last-push approval and the author restriction keep the approval independent.

3. Run the operation with that PR number.
   - For OCI promotion and rollback, pass `approval-pr` to `oci-promote-containerapp.yml`.
   - For Terraform reviewed-apply, run `aardex/AardexActions/production-approval@<sha>` with `operation: apply` and the
     plan ID before the apply step.

The operation fails before any change unless all of these hold:
- the merged record matches the requested operation, environment and artifact exactly;
- the approver is a human;
- the approver is neither the record's author nor the operator.

Alpha and Beta do not use this.
