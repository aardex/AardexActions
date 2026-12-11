# Terraform deploy to Azure

This composite action supports legacy deploys and an opt-in reviewed plan/apply handoff. See [deployment and approval boundaries](../docs/deployment.md) and [configuration/data handling](../docs/configuration.md) before running it.

| Input | Required | Default / behavior |
| --- | --- | --- |
| `execution-mode` | No | `legacy` (default), `reviewed-plan`, `reviewed-destroy-plan`, or `reviewed-apply` |
| `azure-credentials` | Yes | Service-principal JSON with `clientId`, `clientSecret`, `tenantId`, `subscriptionId` |
| `github-token` | Yes | Token with read access to referenced private GitHub modules |
| `azure-subscription` | No | Overrides `subscriptionId` from credentials |
| `directory` | No | `terraform` |
| `apply` | No | `'false'`; `'true'` applies the saved plan with `-auto-approve` |
| `needs-approval` | No | Declared as `'true'` but **unused**; does not pause or protect apply |
| `tfvars-content` | No | Writes `terraform.tfvars` in `directory` when nonempty |
| `plan-args` | No | Additional whitespace-split flags for `terraform plan` |
| `plan-summary-mode` | No | `counts-only` (default); `human-readable` includes plan output and init, validate and plan errors |
| `apply-summary-mode` | No | `counts-only` (default); `human-readable` includes apply output and errors, plus init errors in reviewed apply |
| `plan-storage` | No | `none` (default); `azure-blob` stores a plan for reviewed apply and requires `apply: 'false'` |
| `plan-storage-account` | For Blob mode | Private plan-storage account name |
| `plan-storage-container`, `plan-events-container` | No | `tfplans` and `tfplan-events` respectively |
| `plan-environment` | For Blob mode | Target environment bound into plan metadata and identifier |
| `plan-id` | For reviewed apply | Plan ID copied from the reviewed plan summary |

`legacy` preserves existing plan and same-job optional apply behavior, including the existing Blob opt-in. `reviewed-plan` requires `apply: 'false'`, `plan-storage: azure-blob`, `plan-summary-mode: human-readable`, a storage account and environment; it never applies. `reviewed-apply` requires `apply: 'false'`, storage settings and the plan ID. It reads the commit, workspace, root, Terraform version and checksum from the stored metadata, checks out that commit, then delegates to the saved-plan action without generating a plan. `plan-storage` can be its default `none` or `azure-blob`. Unsupported or conflicting values fail before Azure login. The caller must supply the intended environment and Terraform directory independently, and must allow the action to check out the stored commit in the workspace.

The unified action delegates reviewed apply to immutable `terraform-apply-saved` revisions. Legacy callers retain `af5e84a40438273e9a71ac5ee49bec2f5de71c76`, and OIDC callers use `8eb1a8868125b1872b5aa520dfed9424dab32322`. This preserves the existing Blob/claim contract without a second apply implementation. Maintain this pin when reviewing changes to the saved-apply implementation or the shared apply-summary renderer; both paths must use the same renderer revision. The plan outputs include `plan-id`, `plan-sha256`, `plan-commit`, `plan-workspace`, and `plan-root`; the job summary also identifies the Terraform version. During apply those values are derived from Blob metadata, displayed in the run summary and checked against the downloaded plan and actual execution context.
After the diagnostics change integrates, repin both delegates to the reviewed commit containing the updated diagnostics behavior.

Uses Terraform 1.13.3, runs `terraform init -upgrade -input=false`, `terraform validate -no-color`, then saves `tfplan.tfplan`. The binary plan and captured Terraform output (`init-result.txt`, `validate-result.txt`, `result.txt` and `apply-result.txt`) remain on the runner and are not uploaded by this action. `terraform show -json` is streamed directly into a filter. By default the job summary contains only fixed action categories and aggregate resource counts; replacements count once, separately from creates and deletes. The counts omit addresses, resource types, indices, values, outputs and variables. Unsupported action combinations, an invalid or missing plan, or a failed plan produce a generic unavailable message instead. The plan's exit status controls the step; apply runs only after a successful plan and preceding steps. The action no longer explicitly echoes plan arguments. Azure login and other consumer steps can still produce logs that require access controls and review. Do not put secrets or variable values in `plan-args`: GitHub Actions may expose step environment values; use the protected `tfvars-content` input instead.

### Restricted destroy review

For a destroy that requires human review, use two jobs or workflows with reviewed immutable action pins.

1. In a plan-only job, call `terraform-deploy` with `execution-mode: reviewed-destroy-plan`, `auth-mode: oidc`, `plan-storage: azure-blob`, and the approved private storage account and containers. Keep `apply: 'false'` and `plan-summary-mode: counts-only`. Use a fixed destroy-only `plan-environment` such as `alpha-destroy`. The action plans with Terraform's native `-destroy` flag and publishes the saved binary to the existing private store. The summary contains action counts and plan identity. Raw diagnostics and Terraform output stay on the runner.
2. An authorized reviewer retrieves that exact plan in an approved restricted session, verifies its SHA-256 against the plan run, and renders it with the same Terraform version using `terraform show -no-color`. Review the target, workspace and intended deletions. Keep the approved plan ID, checksum, revision and workspace together.
3. Use a separate apply job under a GitHub Environment with required human reviewers and the approved ref restrictions. Check out the exact reviewed commit and call `terraform-apply-saved` directly in OIDC mode with the reviewed plan ID, independently copied SHA-256, commit, workspace, directory and the same fixed destroy namespace and storage. Keep `apply-summary-mode: counts-only`. The action claims the exact plan and invokes `terraform apply` on that binary. Configure separate planning, review and apply access using the existing [storage and apply contract](../terraform-apply-saved/README.md). Keep ordinary deploy jobs out of the destroy namespace.

The indexed legacy consumer is [TerraformEnvironmentInfrastructure's manual destroy workflow](https://github.com/aardex/TerraformEnvironmentInfrastructure/blob/2b088641f703b86f1d824a3877a9581bfe2474f8/.github/workflows/destroy.yml#L51-L58). Its `tfdestroy` artifact is documented for operators. Migrate that consumer in a separate reviewed PR after OIDC, private storage and the protected apply environment are ready. Replace its single plan/apply dispatch with the two steps above and update its operator guide to use restricted review. Keep the existing action contract during migration.

### Optional human-readable plan and security

Set `plan-summary-mode: 'human-readable'` to add `terraform show -no-color tfplan.tfplan` in a collapsible section below the counts. **This publishes the human-readable plan to the consumer workflow run summary and may expose secrets and infrastructure identifiers.** Terraform redacts values it recognizes as sensitive; unmarked, transformed or provider-specific values can appear. The plan can contain resource addresses, attribute values, output values and identifiers. A private repository alone does not make this output safe: use this mode only if every user and integration able to view the run is authorized for all plan contents and the owner accepts that exposure. Prefer the default when that cannot be established. A public consumer repository is unsuitable for sensitive plan output. See [Terraform sensitive-data guidance](https://developer.hashicorp.com/terraform/language/manage-sensitive-data).

The summary appears on the workflow run page, not behind an additional per-secret access boundary. Verify the consumer repository's effective reader and integration access and retention rules; environment approvals do not create a separate confidentiality boundary for the summary. GitHub documents that summaries automatically mask known secrets, but [redaction is not guaranteed](https://docs.github.com/en/actions/reference/security/secure-use), especially for structured, transformed, generated or unregistered values. Do not rely on it to make a plan safe. If sensitive information is published, follow the incident process: [delete the workflow run](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary) to remove its summaries and rotate exposed credentials as appropriate.

GitHub limits a [step summary to 1 MiB](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary); an upload failure does not fail the job. To preserve the count summary, this action publishes at most the first 180000 bytes of the human-readable plan and marks the excerpt as truncated when the plan is larger; it omits the section only when the plan cannot be rendered. It buffers at most 180001 bytes in a private runner-local temporary file and removes it on normal exit; the Markdown is escaped before publication. Runner termination may leave temporary files on persistent runners. The limit is conservative to account for HTML escaping. The complete saved plan remains in secure Blob storage; the truncated excerpt is only the human summary. Unknown modes produce a warning and only the counts; secure Blob publication fails for an unsupported mode or unavailable required summary. No saved plan, JSON plan or full captured CLI-output artifact is uploaded by this action.

### Apply results and diagnostics

Both legacy and reviewed apply report the status, process exit code and available environment, checked-out commit and plan ID. The default `counts-only` mode also reports Terraform's resource counts when available. After a successful apply, `human-readable` adds an HTML-escaped excerpt of the last 180000 bytes of captured output and marks truncation. A failed Terraform apply can include [details at the failing step](#failure-diagnostics). Cancellation reports the available status metadata. Summary rendering is best effort and preserves the Terraform exit status. These behaviors require the updated renderer at the execution ref, including the nested saved-apply pin for delegated runs.

**Human-readable apply output can contain secrets or other sensitive values Terraform and GitHub do not mask.** Enable it only when everyone who can view the workflow run is authorized to see that output, and apply the same access and retention review as for human-readable plans. Runner termination can prevent summary or cleanup steps from running. An apply failure can leave partial changes; inspect the target and state before any retry.

### Secure saved-plan handoff

Blob storage is opt-in. It requires the independently provisioned private storage and the existing authenticated Azure service principal described in the [reviewed apply contract](../terraform-apply-saved/README.md). The plan ID and checksum are visible in the original review summary. The unified apply resolves the checksum from Blob metadata and verifies the bytes against it; it no longer compares against an independently supplied checksum. Someone able to replace both a plan and its metadata could therefore substitute a plan. The binary and its metadata are uploaded with a conditional create; a failed upload fails the action. For Blob mode, `apply: 'true'` is rejected rather than silently changing the existing immediate-apply behavior. Existing `plan-storage: none` consumers retain their original behavior. `apply: 'true'` without storage still immediately applies the local plan as before.

### Failure diagnostics

A failed init, validate, plan or apply produces a GitHub error annotation and job-summary entry with the stage, numeric exit status and stage-specific next steps. In `counts-only` or an unrecognized mode, the summary can also report the captured stderr byte count. `plan-summary-mode: human-readable` enables details for deployment init, validate and plan. `apply-summary-mode: human-readable` enables them for legacy apply and for saved-apply init and apply. For failed commands, OIDC keeps Terraform stderr on the runner. The failure summary reports the stage, exit status and next steps, including when human-readable mode was selected.

Open the **Terraform error** section in the failing step's job summary. It shows up to the last 32,000 bytes of Terraform stderr as escaped text, with a truncation notice when needed. It preserves Terraform and provider error messages and source locations when present. The action suppresses Terraform CLI tracing. The excerpt excludes stdout, which can include plan data and machine-readable output. The original exit status is preserved even if rendering fails.

Use the [same visibility and retention requirements as successful human-readable output](#optional-human-readable-plan-and-security). Provider or backend errors and source snippets can contain unmarked secrets or identifiers. The action escapes markup and relies on native Terraform sensitivity handling where applicable. Keep `counts-only` if credentials or other data unsuitable for the workflow-run audience can reach a diagnostic. Keep credentials out of module and backend URLs, configuration snippets and custom error messages, and leave provider-specific and Git tracing disabled. GitHub masking cannot make an unsafe excerpt safe.

The [diagnostics workflow](../.github/workflows/terraform-failure-diagnostics.yml) checks synthetic provider failures, saved-plan checksum enforcement and an actual Terraform configuration error in disposable files with a clean environment. A configuration diagnostic naming a file and line can be fixed directly. A provider `403 AuthorizationFailed` with a resource address gives the operator a target for checking the deployment identity and its permissions before considering a retry.

An authorized operator can use the run link, selected revision, timestamp, environment, failing stage and exit status to investigate using the consumer's restricted telemetry and access procedures:

- **Init:** check backend authorization and connectivity, module/provider access and runner network health.
- **Validate:** check configuration and provider/schema compatibility against the same revision and Terraform version in a controlled environment.
- **Plan:** check backend state-lock activity, target authorization and provider/target service health.
- **Apply:** changes may be partial. Inspect the target, state and relevant Azure Activity Logs or other authorized target-side audit records before deciding on recovery; do not automatically retry.

Use only telemetry the operator is authorized to access, such as restricted Azure Activity Logs, identity sign-in records, backend logs and runner-platform health where available. These sources may not capture the cause. The captured files are runner-local. Temporary stderr is removed on normal exit, and persistent runners require protection and cleanup. After a hosted job ends, plan on using the run summary and target-side evidence. If additional evidence is needed, arrange an owner-authorized, controlled reproduction appropriate to the failing stage and target. Reproducing an apply against a shared environment requires explicit authorization. Keep raw output, plans, variables and credentials out of logs, artifacts and tickets.

### Restricted detailed review

To review the exact saved plan without exposing it to job-summary viewers, use `plan-storage: azure-blob`, `apply: 'false'` and `plan-summary-mode: counts-only` with approved private Blob storage. An authorized reviewer retrieves the plan from storage, checks its SHA-256 against the plan run and renders it locally in a restricted session. The `reviewed-plan` execution mode instead requires a human-readable job summary.

In default mode this action does not publish a detailed plan. The optional human-readable summary shows the saved CI plan to run viewers, but is unsuitable when its contents require tighter access. Authorized maintainers can instead run a **new**, plan-only review in an approved, access-controlled workstation or environment: check out the same configuration revision, select the same backend/workspace and target, use the same Terraform version, variables and plan options, and run `terraform init` and `terraform plan -out=<private-path>` using the consumer's approved least-privilege credentials and state-locking controls. Inspect `terraform show <private-path>` only in that restricted session; do not upload or paste the binary, output or variables into broadly accessible logs, artifacts or tickets. Protect and remove local files per the consumer's policy. A new plan can differ from the CI plan because state, inputs, providers or remote resources may have changed; it is not approval of the exact saved CI plan. `apply: 'true'` immediately applies the same-job plan, so this procedure does not provide an intervening review of that exact plan.

The [saved-plan handoff](../terraform-apply-saved/README.md) selects the plan by ID and verifies its stored checksum, with the metadata trust limitation above. It requires separately provisioned storage and protections. If the human-readable summary cannot be shared or is unavailable, this action does not provide another way for maintainers to inspect the exact binary plan; do not approve based on a different re-plan. Historical `tfplan` artifacts and logs remain subject to their existing retention and must be assessed separately. Persistent/self-hosted runners also need access restrictions and cleanup of plan, tfvars and output files under the consumer's policy.

```yaml
- name: Terraform plan
  uses: aardex/AardexActions/terraform-deploy@main
  with:
    azure-credentials: ${{ secrets.AZURE_CREDENTIALS }}
    github-token: ${{ secrets.PRIVATE_MODULES_TOKEN }}
    directory: infra/terraform
    apply: 'false'
    # Only if the consumer accepts the exposure described above:
    # plan-summary-mode: 'human-readable'
```

For apply, a consumer may set `apply: 'true'` **only after** reviewing the target and plan and arranging approval in the consumer workflow/environment. `needs-approval` cannot enforce an approval gate. A reference to `@main` is mutable; use a reviewed ref where possible.

### Local validation

Run the offline test command in [reviewed apply validation](../terraform-apply-saved/README.md#validation-and-outstanding-gates), plus `bash -n terraform-deploy/summarize-plan.sh` and `bash -n terraform-deploy/run-terraform.sh`. The unit tests use a fake Terraform executable and disposable temporary files, with no external service access. The offline command includes a local built-in `terraform_data` plan without a backend, cloud access or apply. A separate existing test also performs a real local apply, and is excluded from that command. The installed Terraform version may differ from the action's pinned version. These tests do not replace a consumer-owned nonproduction workflow smoke test.

## OIDC authentication

Set `auth-mode: oidc`, `azure-client-id`, `azure-tenant-id` and `azure-subscription`. Grant `id-token: write` to the calling job. Create an empty `AZURE_CONFIG_DIR` under `RUNNER_TEMP` before calling the action, and remove it at job exit even if a step fails. Run the action in its own OIDC job. The default `auth-mode: legacy` retains the existing `azure-credentials` contract. OIDC mode rejects client-secret inputs and alternate inherited Azure credentials. Private module Git authentication is scoped to Terraform initialization.

```yaml
permissions:
  contents: read
  id-token: write
```

The shared [Azure OIDC login](../azure-oidc-login/README.md) authenticates Azure CLI and configures native OIDC for both Terraform providers. The AzureRM backend requires the matching Entra data-plane authentication and scoped Blob permissions. Protect the exact GitHub environment and review the resource scopes before dispatch.

`auth-mode` is independent of `execution-mode`. With OIDC selected, Terraform initializes and plans using native federation. The action signs in to Azure CLI after planning and before the first Blob operation. A reviewed apply signs in once before lookup, records the job and profile context, and passes it to the immutable saved-apply action with explicit session reuse. The delegated action checks that context and both identities before processing the reviewed plan. OIDC failure summaries report the stage and exit status while keeping captured diagnostics on the runner. Keep the existing review requirements, plan integrity checks and scoped plan/event storage.
