# Production operation approval

A Production apply, promotion or rollback needs one independent approval, given in a GitHub issue. NonProd operations
and Terraform plans do not use this action.

## For operators

1. Start the Production workflow as usual. It opens a `[Production approval]` issue and stops as *failed* with
   "Waiting for approval". Nothing has changed yet.
2. Ask an approver to review the run and comment on the issue:

   | Command | Who | Effect |
   | --- | --- | --- |
   | `/approve` | An approver who did not start the run | Runs the operation once |
   | `/reject` | An approver, a break-glass user or the requester | Closes the request |
   | `/break-glass <reason>` | A break-glass user, including the requester | Runs once, recorded without an approver |

3. The same run restarts by itself, on the same commit and with the same inputs. If it does not, use
   **Re-run failed jobs** on the run.

A refused command gets a reply with the reason. A request expires after 72 hours. Each approval works once: to
retry a failed operation, use **Re-run all jobs**, which opens a new request.

## Set up a repository

1. Two Actions variables hold GitHub logins separated by commas. Set them for the organization:
   - `PRODUCTION_APPROVERS`: the members of `aardex/developers`
   - `PRODUCTION_BREAK_GLASS`: the members of `aardex/admin-bypassing`
2. Copy [`examples/production-approval.yml`](examples/production-approval.yml) to `.github/workflows/` on the default
   branch and set the reviewed commit.
3. In the Production job, before the first change:

   ```yaml
   permissions:
     contents: read
     actions: read # who started the run
     issues: write # the approval request
   steps:
     - uses: aardex/AardexActions/production-approval@<sha>
       with:
         operation: apply # or promote, rollback
         environment: prod
         artifact: ${{ inputs.plan_id }} # or an image digest, or repository@commit
         approvers: ${{ vars.PRODUCTION_APPROVERS }}
         break-glass: ${{ vars.PRODUCTION_BREAK_GLASS }}
   ```

   Keep this step in the job that changes Production, so that every retry needs a new approval. If the approval is a
   separate job, publish its `attempt` output and add this condition to the Production job. Otherwise GitHub can
   re-run that job alone, without a new approval:

   ```yaml
   if: >-
     !cancelled() && !failure() && (needs.production-approval.result == 'skipped' ||
     needs.production-approval.outputs.attempt == github.run_attempt)
   ```

   With `oci-promote-containerapp.yml`, set `require-approval: true` instead of adding this step.
4. Allow only the default branch on the Production environment. Otherwise a workflow changed on another branch could
   skip the approval.

## What is checked

The Production job checks everything itself before it starts. The comment workflow only explains refusals and restarts
the run.

- **Exact operation:** the request belongs to this run, operation, environment and artifact. A re-run keeps the commit
  and the inputs.
- **Approver:** listed in the variable, `maintain` or `admin` on the repository, and not someone who started the run. A bot cannot start a
  Production operation.
- **Integrity:** the request was opened by GitHub Actions and never edited. The comment was written by a person and
  never edited. A rejection wins over an approval.
- **Single use:** the issue is closed before the operation starts. If that fails, the operation does not start.

The issue, the run summary and the OCI promotion record keep the approver. Break-glass is reported as `bypass`.
