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

## IssueOps pilot (not a Production approval path)

In an authorized disposable GitHub repository with Issues and Actions enabled, install the
[example caller](examples/issueops-pilot.yml) on its protected default branch. Replace the
placeholder with the exact published pilot SHA. Set `ISSUEOPS_PILOT_APPROVERS` and
`ISSUEOPS_PILOT_BYPASS_USERS` to JSON arrays of numeric GitHub user IDs (for example `[12345]`).
Have the pilot repository owner set the variables. Use separate requester, approver and break-glass
accounts. No secrets, Azure environment, self-hosted runner or cloud access are needed.

For qualification, retain the installed SHA, roster roles and issue/run links for these cases:

1. Dispatch the workflow with a dummy `sha256:` digest (64 hex digits) and a reason. Check that the run
   succeeds after creating the issue and posting **Ready**. Review the exact request in its run summary.
2. Verify a requester's `/approve`, an outsider's `/approve` and an approval on an edited request do not
   execute. On an unedited request, an authorized independent human's `/approve` must run once with that
   digest, report the outcome and link the run. Repeat the command, reopen the issue, and rerun the
   workflow to verify none can execute it again. Test two near-simultaneous approval comments as well.
3. Use separate requests to verify `/reject` closes without execution and only a designated user's
   `/break-glass` executes with a **bypass** record (not independent approval). Approve a request with the
   all-zero dummy digest to verify a failing execution is also reported.

The human comment starts the decision run; the bot-created issue does not need to trigger a workflow.
The issue text locates the request but is not authoritative. The trusted request run uploads an
immutable artifact binding the issue number, displayed request and pilot workflow revision. The
first request attempt must succeed before a decision can consume the proof. The issue gets the
execution run link before consumption; the run summaries retain the record. Requests expire after
72 hours. If the run stops without posting a result, inspect that linked attempt. Do not retry an
ambiguous operation: open a fresh request only once the run shows the operation did not start or
its outcome has been reconciled. A consumed request cannot be rerun.

For local checks, run `node --test production-approval/issueops-pilot.test.cjs` with `RUNNER_TEMP`
set to a disposable directory and lint both workflow files with `actionlint`. These checks do not
verify hosted events or token permissions.

**Cutover is gated.** Pilot rosters are not Production policy. The native `GITHUB_TOKEN` cannot query
the organization's team membership, and repository write/admin is not equivalent to the authorized
approver or ruleset bypass group. To keep team membership authoritative, use an approved organization
credential with read-only `Members` access if available; a protected explicit roster requires a
governance decision on ownership and removal. After hosted qualification and that decision, wire the
approved request into the existing saved-plan and digest promotion/rollback paths without giving a
direct dispatch an approval assertion. Verify those real adapters and OIDC in non-Production. Then
switch each consumer once, retire its operation-PR entry point and update the producer summaries and
the Developer Golden Path guide. Existing pins and Production PR approval remain unchanged in the pilot.
