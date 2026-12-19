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
   - `environment` is the exact value the operation passes: the `environment` given to `oci-promote-containerapp.yml`,
     or the Terraform `plan-environment`.
   - `artifact` is the exact image reference with its digest, or the saved Terraform plan ID produced by the
     Production plan, which itself needs no approval.
   - `reason` is free text recorded with the approval.

   Start from a generated record rather than typing identifiers:
   - **Terraform apply:** a `reviewed-plan` or `reviewed-destroy-plan` run of `terraform-deploy` for an environment
     named `prod`, `production` or `prd` (optionally with a `-`/`_` suffix) adds a *Production apply approval* block
     to the job Summary. It is prefilled with that environment and the saved plan ID; complete only `reason`.
   - **OCI promotion:** a qualified `oci-publish.yml` run adds a *Production promotion approval* block to its Summary
     with the exact image reference and digest. Complete the fields marked `<COMPLETE: ...>`: `environment` and
     `reason`. The publisher cannot know which environment the promotion job uses.
   - **Templates:** [`examples/apply.json`](examples/apply.json), [`examples/promote.json`](examples/promote.json) and
     [`examples/rollback.json`](examples/rollback.json) show each shape; replace every `<...>` value. `rollback`
     applies to `promotion-policy: historical-rollback`; redeploying a retained root through the strict policy is a
     `promote` of that root. Take its reference from the earlier promotion record.

   The verifier compares `operation`, `environment` and `artifact` exactly, so an unedited placeholder fails closed.
   Reusing one path per operation and environment (for example `.github/production/apply-prod.json`) keeps the
   history readable; any updated record revokes the earlier approval at that path.

2. One member of the approver team approves the exact head, then a human merges it.
   - CODEOWNERS (`/.github/production/ @aardex/developers`) together with code-owner review on the trunk ruleset
     restricts who can approve.
   - Last-push approval and the author restriction keep the approval independent.

3. Run the operation with that PR number.
   - For OCI promotion and rollback, pass `approval-pr` to `oci-promote-containerapp.yml`.
   - For Terraform reviewed-apply, run `aardex/AardexActions/production-approval@<sha>` with `operation: apply`, the
     plan environment as `environment` and the plan ID as `artifact`, before the apply step.

The operation fails before any change unless all of these hold:
- **Binding:** the merged record matches the requested operation, environment and artifact exactly.
- **Independent approval:** the exact final head is approved by a human other than the author. The operator approved
  nothing.
- **Authorized team:** CODEOWNERS at the merge commit assigns the record path to exactly `@<team>`, and the default
  branch's rules require code-owner review, last-push approval and dismissal of stale reviews. GitHub therefore
  guarantees a team member approved. The default `GITHUB_TOKEN` cannot read team membership, so this enforcement is
  the membership check.
- **Freshness:** the run started within `max-age-hours` (default 72) of the merge, and the record is still the current
  version on the default branch. A later record revokes the approval. Re-run attempts keep their run's creation
  time, so retries of the same operation stay valid. No state store is needed.

**Evidence.** An approval counts as independent only if GitHub's own `reviewDecision` for the merged operation PR is
`APPROVED` and an approving human review covers the exact final head; the reviewer can be neither the author nor the
operator. The rules require a code-owner review and CODEOWNERS assigns the record only to the authorized team, so a
non-owner's approval leaves the decision `REVIEW_REQUIRED`. A token that can see teams must also find the team in
the review's `onBehalfOf`; `GITHUB_TOKEN` sees no teams. Qualified with `GITHUB_TOKEN` (owner-approved PR:
`APPROVED`; bypass-merged PRs: `REVIEW_REQUIRED`).

**Break-glass.** The admin-bypass group stays available for exceptional operations.
- A record merged without a qualifying approval, which the rules only allow through the admin bypass, is accepted as
  `authorization: bypass`. The merging actor is recorded as `bypass_actor` and the approver list stays empty.
- A normal operation reports `authorization: independent-approval`.
- The promotion record, the step summary and a workflow warning all show the distinction. GitHub's rule-suite audit
  log keeps the bypass event.

**Permissions.** A job that calls the reusable workflow or this action must grant `contents: read`,
`pull-requests: read` and `actions: read`.

**Activation.** Keep Production approval paths inactive until the approver team's membership is confirmed.

Alpha and Beta do not use this.
