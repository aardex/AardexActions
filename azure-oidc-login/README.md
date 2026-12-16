# Azure OIDC login

Use this composite once in a GitHub Actions job federated to a Microsoft Entra application. It signs in to Azure CLI once through the pinned `azure/login` action and exports the Terraform provider and backend OIDC settings for later steps. AzureRM and AzureAD obtain tokens for their own audiences through the GitHub OIDC endpoint. The AzureRM backend uses Entra data-plane authentication when enabled in the consumer root.

```yaml
jobs:
  sandbox:
    permissions:
      contents: read
      id-token: write
    runs-on: ubuntu-latest
    environment: sandbox-oidc
    steps:
      - uses: aardex/AardexActions/azure-oidc-login@<reviewed-40-character-SHA>
        with:
          client-id: ${{ vars.AZURE_CLIENT_ID }}
          tenant-id: ${{ vars.AZURE_TENANT_ID }}
          subscription-id: ${{ vars.AZURE_SUBSCRIPTION_ID }}
```

The caller configures a matching Entra Federated Identity Credential, a protected GitHub environment, Azure RBAC and any Graph permissions. Plan and apply in separate jobs each require their own authorized OIDC context. For a remote AzureRM state backend, the documented default is Storage Blob Data Contributor at the specific state container and Reader on the account only when endpoint lookup requires it. Existing local-backend workflows need no storage grant.

The action requires Bash, Azure CLI and a runner supported by the pinned Azure login action. It targets public Azure and rejects inherited alternate credentials, client-ID files, auxiliary tenants, metadata endpoints and Azure DevOps federation settings. Keep provider and backend blocks free of explicit credentials and alternate authentication settings, which can override environment defaults. On persistent runners, use an isolated temporary `AZURE_CONFIG_DIR` and clean it up at job exit. Keep debug tracing off.

Use this in jobs that own their Terraform commands. The existing deploy, destroy, saved-plan and OCI contracts keep their current authentication. For migration, switch a dedicated job to this action and remove its legacy authentication step and credential inputs in the same change. Rollback is a separate reviewed restoration of that job's previous authentication path.

**Azure SDK consumers.** AzureRM and AzureAD read the GitHub OIDC endpoint themselves, but providers that authenticate through the Azure SDK's `DefaultAzureCredential` (for example the PostgreSQL provider's Entra login) do not. With `terraform-deploy` input `azure-sdk-workload-identity: 'true'` (OIDC only), the plan runs under `with-azure-sdk-workload-identity.sh`. It writes the job's GitHub OIDC token (audience `api://AzureADTokenExchange`) to a private temporary file, refreshes it every 60 seconds because the token is short-lived, and exports `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_FEDERATED_TOKEN_FILE` so `WorkloadIdentityCredential` signs in as the same federated identity. It removes inherited client secrets for that command, so a runner's managed identity or a stale secret is never used instead, and deletes the file at exit. Legacy runs and runs without the input are unchanged.

Run the isolated contract tests with `python3 -m unittest discover -s azure-oidc-login/tests -v` from the repository root. They use dummy IDs and fake runner variables. There is no token exchange or Azure access in these tests.
