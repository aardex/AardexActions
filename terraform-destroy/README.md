# Terraform destroy for Azure

This composite action generates a saved **destroy plan** and optionally applies it. There is **no built-in manual approval**. See [deployment](../docs/deployment.md) and [configuration](../docs/configuration.md) for approval and plan-data boundaries.

For new workflows, use [restricted destroy review](../terraform-deploy/README.md#restricted-destroy-review). Existing callers can migrate in a separate consumer PR while keeping their current artifact and apply behavior.

| Input | Required | Default / behavior |
| --- | --- | --- |
| `azure-credentials` | Yes | Azure service-principal JSON (`clientId`, `clientSecret`, `tenantId`, `subscriptionId`) |
| `github-token` | Yes | Token for private GitHub Terraform modules |
| `azure-subscription` | No | Overrides subscription from credentials |
| `directory` | No | `terraform` |
| `apply` | No | `'false'`; `'true'` runs `terraform apply -input=false -auto-approve tfdestroy.tfplan` |
| `tfvars-content` | No | Writes `terraform.tfvars` in `directory` when nonempty |
| `plan-args` | No | Extra whitespace-split Terraform plan arguments |

The action exports `ARM_*` credentials, installs Terraform 1.13.3, configures Git for private modules, then runs `terraform init -upgrade -input=false`, `terraform validate -no-color` and `terraform plan -destroy -out=tfdestroy.tfplan`. It attempts `terraform show -json` and uploads `tfdestroy.tfplan`, `tfdestroy.json` and `result.txt` as `tfdestroy` with 15-day retention even on failure where possible. These artifacts and the generated tfvars file can contain sensitive data; the Git URL configuration includes the token on the runner.

```yaml
- name: Review destroy plan only
  uses: aardex/AardexActions/terraform-destroy@main
  with:
    azure-credentials: ${{ secrets.AZURE_CREDENTIALS }}
    github-token: ${{ secrets.PRIVATE_MODULES_TOKEN }}
    directory: infra/terraform
    apply: 'false'
```

Do not set `apply: 'true'` without consumer-owned approval and explicit target/plan verification. `@main` is mutable; use a reviewed ref where possible.

## OIDC authentication

Set `auth-mode: oidc`, `azure-client-id`, `azure-tenant-id` and `azure-subscription`. Grant `id-token: write` to the calling job. Create an empty `AZURE_CONFIG_DIR` under `RUNNER_TEMP` before calling the action, and remove it at job exit even if a step fails. Run the action in its own OIDC job. The default `auth-mode: legacy` retains the existing `azure-credentials` contract. OIDC mode rejects client-secret inputs and alternate inherited Azure credentials. Private module Git authentication is scoped to Terraform initialization.

```yaml
permissions:
  contents: read
  id-token: write
```

The shared [Azure OIDC login](../azure-oidc-login/README.md) authenticates Azure CLI and configures native OIDC for both Terraform providers. The AzureRM backend requires the matching Entra data-plane authentication and scoped Blob permissions. Protect the exact GitHub environment and review the resource scopes before dispatch.

OIDC destroy reports the number of resource deletions. It invokes the Terraform binary directly, captures diagnostics without publishing them, and stores the plan, supplied variables and diagnostics in a private temporary directory removed at job completion. Legacy destroy retains its existing artifact behavior. Use the existing workflow approval before selecting `apply: true`.
