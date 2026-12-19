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

The unified action delegates reviewed apply to a common immutable `terraform-apply-saved` revision in both authentication modes. The plan outputs include `plan-id`, `plan-sha256`, `plan-commit`, `plan-workspace` and `plan-root`. Apply verifies the saved plan bytes and execution context.

For a Production `plan-environment` (`prod`, `production` or `prd`, optionally with a `-`/`_` suffix), the stored-plan summary also shows a ready-to-copy [`production-approval`](../production-approval/README.md) `apply` record prefilled with the environment and plan ID; only `reason` needs completing.

Terraform 1.13.3 initializes and validates the root, then saves `tfplan.tfplan`. The default job summary shows resource operations and changed attribute names, and hides attribute values, resource instance keys, Terraform outputs and provider IDs. Counts are included. Apply shows resource completion/failure and aggregate counts. Terraform JSON, text diagnostics and binary plans do not go to the log or ordinary artifacts. The diagnostic renderer reports recognized error categories, resource addresses and source locations. Provider messages, snippets and values stay in restricted execution files.

Set `plan-summary-mode: counts-only` or `apply-summary-mode: counts-only` explicitly when addresses or locations are inappropriate. The restricted reviewed destroy path continues to use counts-only. Failed formatting cannot mark a plan ready. A large summary is bounded and the private saved plan remains complete. Use protected `tfvars-content` rather than putting secrets in plan arguments.

The configured private Azure Blob store remains the custody and integrity boundary for reviewed plan bytes. The formatting step does not modify the plan or replace pre-apply checksum, expiry, context or claim verification.

### Restricted destroy review

For a destroy that requires human review, use two jobs or workflows with reviewed immutable action pins.

1. In a plan-only job, call `terraform-deploy` with `execution-mode: reviewed-destroy-plan`, `auth-mode: oidc`, `plan-storage: azure-blob`, and the approved private storage account and containers. Keep `apply: 'false'` and `plan-summary-mode: counts-only`. Use a fixed destroy-only `plan-environment` such as `alpha-destroy`. The action plans with Terraform's native `-destroy` flag and publishes the saved binary to the existing private store. The summary contains action counts and plan identity. Raw diagnostics and Terraform output stay on the runner.
2. An authorized reviewer retrieves that exact plan in an approved restricted session, verifies its SHA-256 against the plan run, and renders it with the same Terraform version using `terraform show -no-color`. Review the target, workspace and intended deletions. Keep the approved plan ID, checksum, revision and workspace together.
3. Use a separate apply job under a GitHub Environment with required human reviewers and the approved ref restrictions. Check out the exact reviewed commit and call `terraform-apply-saved` directly in OIDC mode with the reviewed plan ID, independently copied SHA-256, commit, workspace, directory and the same fixed destroy namespace and storage. Keep `apply-summary-mode: counts-only`. The action claims the exact plan and invokes `terraform apply` on that binary. Configure separate planning, review and apply access using the existing [storage and apply contract](../terraform-apply-saved/README.md). Keep ordinary deploy jobs out of the destroy namespace.

The indexed legacy consumer is [TerraformEnvironmentInfrastructure's manual destroy workflow](https://github.com/aardex/TerraformEnvironmentInfrastructure/blob/2b088641f703b86f1d824a3877a9581bfe2474f8/.github/workflows/destroy.yml#L51-L58). Its `tfdestroy` artifact is documented for operators. Migrate that consumer in a separate reviewed PR after OIDC, private storage and the protected apply environment are ready. Replace its single plan/apply dispatch with the two steps above and update its operator guide to use restricted review. Keep the existing action contract during migration.

### Secure saved-plan handoff

Blob storage is opt-in. It requires the independently provisioned private storage and the existing authenticated Azure service principal described in the [reviewed apply contract](../terraform-apply-saved/README.md). The plan ID and checksum are visible in the original review summary. The unified apply resolves the checksum from Blob metadata and verifies the bytes against it; it no longer compares against an independently supplied checksum. Someone able to replace both a plan and its metadata could therefore substitute a plan. The binary and its metadata are uploaded with a conditional create; a failed upload fails the action. For Blob mode, `apply: 'true'` is rejected rather than silently changing the existing immediate-apply behavior. Existing `plan-storage: none` consumers retain their original behavior. `apply: 'true'` without storage still immediately applies the local plan as before.

### Failure diagnostics

The summary reports the stage, original exit status, recognized error category, resource address and file/line where available. To investigate an error outside those categories, use the authorized operator context and the exact run, commit, root and environment. Provider text, Terraform output values, source excerpts, tfvars and state are never forwarded to the job summary. An apply failure can leave partial changes. Inspect the target and state before any retry.

### Restricted detailed review

Before approving apply, retrieve the exact private plan and verify the checksum and context in a restricted session. The job summary is an obfuscated overview and can be truncated. Keep the rendered full plan, local files and raw diagnostics within the approved workspace. This action does not publish those files to ordinary artifacts. Persistent runners require cleanup under the consumer's policy.

### Local validation

The diagnostics workflow uses isolated native plan and apply fixtures with Terraform 1.13.3 and the built-in local provider. Run `python3 -m unittest discover -s terraform-deploy/tests` with an allowlisted environment and an isolated home. Reserve consumer connectivity testing for the approved non-production workflow.

## OIDC authentication

Set `auth-mode: oidc`, `azure-client-id`, `azure-tenant-id` and `azure-subscription`. Grant `id-token: write` to the calling job. Create an empty `AZURE_CONFIG_DIR` under `RUNNER_TEMP` before calling the action, and remove it at job exit even if a step fails. Run the action in its own OIDC job. The default `auth-mode: legacy` retains the existing `azure-credentials` contract. OIDC mode rejects client-secret inputs and alternate inherited Azure credentials. Private module Git authentication is scoped to Terraform initialization.

```yaml
permissions:
  contents: read
  id-token: write
```

The shared [Azure OIDC login](../azure-oidc-login/README.md) authenticates Azure CLI and configures native OIDC for both Terraform providers. The AzureRM backend requires the matching Entra data-plane authentication and scoped Blob permissions. Protect the exact GitHub environment and review the resource scopes before dispatch.

`auth-mode` is independent of `execution-mode`. With OIDC selected, Terraform initializes and plans using native federation. The action signs in to Azure CLI after planning and before the first Blob operation. A reviewed apply signs in once before lookup, records the job and profile context, and passes it to the immutable saved-apply action with explicit session reuse. The delegated action checks that context and both identities before processing the reviewed plan. OIDC failure summaries report the stage and exit status while keeping captured diagnostics on the runner. Keep the existing review requirements, plan integrity checks and scoped plan/event storage.
