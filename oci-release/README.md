# OCI release (EN-45 / INFRA-396)

Use [OCI publish](../.github/workflows/oci-publish.yml) to stage one root digest for an exact source SHA.
Complete any product-specific checks against that staged artifact, then use
[OCI promote](../.github/workflows/oci-promote-containerapp.yml) to deploy that same root to each approved
environment. The root is the release, deployment and rollback identity. A single manifest is its own runtime.
An attested index points to one runnable `linux/amd64` manifest and the native BuildKit evidence.

## Azure authentication (INFRA-407)

Both workflows sign in either with the legacy automation credential (the default) or with GitHub OIDC through the
shared [`azure-oidc-login`](../azure-oidc-login/README.md) action. The mode is chosen by variables of the GitHub
Environment the job runs in, so each consumer and environment migrates on its own and can return to legacy by
changing one variable.

| Workflow | Environment | Variables for OIDC | Identity |
| --- | --- | --- | --- |
| `oci-publish` | `credential-environment` (required for OIDC) | `OCI_PUBLISH_AUTH_MODE=oidc`, `OCI_PUBLISH_CLIENT_ID` | Shared publication identity: `AcrPush` and `Reader` on the shared registry only, federated to the exact `repo:<owner>/<repo>:environment:<name>` subjects of authorized publishers |
| `oci-promote-containerapp` | `environment` (NonProd only) | `OCI_PROMOTE_AUTH_MODE=oidc`, `OCI_PROMOTE_CLIENT_ID`, `AZ_SUBSCRIPTION_ID` | The environment's existing NonProd delivery identity: write on its own workload resource group and read on the shared registry |

- The hosted build job never receives an OIDC token. Only the registry jobs and the promoter request `id-token: write`;
  callers that move to this revision must grant `id-token: write` (and keep `contents: read`, `actions: read`).
- OIDC promotion is refused for Production (`prod`, `production`, `prd*` environments or `AZ_ENV`). Production keeps
  its separate scope and approval until its own approved identity exists.
- `OP_CONNECT_TOKEN` is needed only in legacy mode. Build, private publication, scan, digest, immutable lock, receipt,
  promotion and restoration contracts are identical in both modes.

## New consumers

- Set `publication-policy: strict` on a protected default-branch push or manual run. A standard GitHub-hosted
  runner builds the image without any Azure or registry credential. The private runner group `aardex`, which has
  no Docker daemon, is required for the registry lookup, publication, lock and scan. Set image name, Dockerfile, build context and an optional release version.
  Strict inputs use repository-relative paths and a tracked Dockerfile. Existing consumers using non-secret
  build arguments can keep their legacy policy during migration. Strict builds currently accept no build arguments.
  Supplying `NUGET_PAT` mounts it as `nuget_pat` during restore.
- The publisher generates SPDX and unsigned SLSA v1 in minimal mode, scans the exact remote runtime digest
  with blocking Trivy HIGH/CRITICAL including unfixed findings, and verifies native ACR root and unique-tag
  protections. Use `trivy-ignore-file` for tracked, explicitly reviewed and expiring YAML exceptions. See the
  [Trivy contract](../trivy-scan/README.md) for rule, exact path, review statement and expiry.
- The publisher serializes attempts for the same image within the caller repository. Use a single authorized
  publisher for each ACR repository. A registry-authorized manifest miss permits building. A present tag is
  reused only after checks succeed. An auth or registry error or an incompatible existing artifact holds
  publication. Never rebuild a held digest or reassign its release tag.
- Pass `image-ref` and `publication-receipt` to promotion. The runtime digest stays in the evidence.
  Source releases can use `manifest-data` and `source-sha`. The receipt and SARIF stay in GitHub Actions for up to 30 days, subject
  to repository retention. The summary records the receipt locator for another run. Lock failure, scanner
  failure or blocking findings withhold qualification. `immutable-lock-verified` is independent lock evidence.
- Set `promotion-policy: strict` and `expected-image-name`. In the same run, use `needs: publish` and pass
  the two outputs directly. For a separate run, pass the values from the stage summary and set the checked-in
  `publication-workflow` to the reviewed stage file. The promoter verifies GitHub's run, exact revision of the
  shared publisher, receipt and scan artifact identity, scan policy and current root lock. It takes the
  runtime and attestation results from the qualified receipt. Grant
  `contents: read` and `actions: read`. Keep the publisher and promoter pins aligned. An authorized rerun of an
  expired stage can reuse the same root and produce a fresh receipt.
- Configure required reviewers and use `require-approval: true` wherever approval is required.
  Where Environment reviewers are unavailable (GitHub Team private repositories), pass `approval-pr` instead; a
  qualified publish Summary includes a ready-to-copy [`production-approval`](../production-approval/README.md)
  `promote` record with the exact image reference, leaving only `environment` and `reason` to complete.
  The promoter checks ACA registry access before an update and waits for a provisioned, healthy revision
  (`oci-release/aca-rollout.sh`). The candidate qualifies before it serves traffic:
  - **Single revision mode:** ACA keeps the previous ready revision serving until the candidate passes its readiness
    and startup probes. Configure these probes on every workload.
  - **Multiple revision mode:** supported only with the Golden Path contract, all traffic on the latest revision. Traffic
    is pinned to the previous ready revision during qualification and returned to `latest` afterwards, so Terraform
    sees no drift.
  - Weighted splits, labels and pinned revisions are rejected before any change. Canary deployment is out of scope.

  If any command fails after the first change, or deployment, startup or health qualification fails, every app the
  run changed is restored automatically.
  - The previous image is read from the previous ready revision itself, not the current app template.
  - Restoration copies the previous ready revision's own template (`az containerapp revision copy`), so the image,
    environment and probes all come back. The failed candidate is then deactivated.
  - The run stays failed even when restoration succeeds.
  - The promotion record keeps each app's previous revision, failed revision and restoration outcome.
  - Restoration is part of the original authorized operation. A separately initiated rollback still needs its own
    approval.
  - Restoration is application-only. Database changes are never rolled back.
  - Restoration is reported as `restored` only if the restored revision passes the same health qualification. A
    previous release that refuses a committed forward migration yields `failed`. Applications must keep the previous
    release compatible with the forward schema (expand/contract migrations).
  It records the previous and new image and revision, runtime digest, receipt and approvers.
  `wait-for-replicas: false` permits scale-to-zero while retaining the health check.

The [reference caller](examples/image-release.yml) shows the whole same-run handoff. Its publish call uses four
settings. Promotion uses six settings before any explicit approval toggle. For a separate-stage call, add only
the stage path. Wire local product checks into the promotion job's dependencies. Keep configuration in the
workload environment. Terraform owns initial ACA, network and pull identities. Give the publisher only the
registry write and metadata access needed to publish and lock. The promoter needs registry read and workload
rollout permissions. The app identity needs registry pull access. Authentication changes follow INFRA-407.

### Caller examples

| Caller | Publish settings | Promotion settings |
| --- | --- | --- |
| MMA Backend | `publication-policy: strict`, `image-name: mma-backend-api`, `dockerfile: docker/Dockerfile.api`, `credential-environment: alpha`. Pass `NUGET_PAT` as a secret. | `promotion-policy: strict`, `environment: alpha`, `expected-image-name: mma-backend-api`, `container-apps: ca-mma-backend-api-${AZ_ENV}`, the staged `image-ref` and `publication-receipt`, and `publication-workflow: .github/workflows/image-stage-alpha.yml`. |
| Platform | `publication-policy: strict`, `image-name: platform-api`, `dockerfile: docker/Platform.Dockerfile`, and the approved build environment. Retain the Foundation dependency. | Once the ACA target is approved, use `needs: [publish, qualify]` and the reference caller's six settings. Pass the publish job's outputs. The qualification job pulls and tests that same root. |
| Acquisition | Use `publication-policy: strict` and `credential-environment: alpha`. Pair `acq-connectors` with `docker/hosts/connectors/Dockerfile` and `acq-processing` with `docker/hosts/processing/Dockerfile`. | After Terraform bootstrap and image ownership handoff, pass the six promotion settings with the matching repository and ACA. Add the stage path for a separate run. Enable the environment approval when required. |

### How the shared checks work

- **Registry.** Buildx builds on the hosted runner, generates the evidence and exports the complete OCI image.
  The hosted job runs the same strict inspection on the local layout, then the blocking Trivy scan of its
  runtime manifest. Only after both pass does it hand the image on as a one-day run artifact. The private
  publication job checks that the archive's root is the built digest and that the scan evidence names the
  archive's runtime manifest. It then copies the exact OCI graph with the pinned ORAS CLI, so the index,
  runtime manifest and attestations keep their digests. It does not scan again. The receipt accepts the
  layout scan only for the runtime digest read back from the registry. An image already published for the
  source is requalified by a remote scan of its own digest; scan evidence never carries to another manifest.
  An Azure CLI registry token, stored in the job's Docker configuration file, serves Crane, ORAS and Trivy
  without a Docker daemon. The pinned Crane CLI resolves the tag and reads raw manifests and blobs. Buildx's formatted SBOM and provenance omit the original in-toto
  subjects. The small validator checks the raw statements against the executable manifest and returns exact ACR
  blob references. A new tag must give a native HEAD 404 and the matching GET missing-manifest or missing-name
  code. Other errors hold publication. Azure CLI owns the lock update and readback.
- **Receipt.** The GitHub archive contains the compact receipt. The promoter verifies the immutable archive
  digest and binds the root, source and scan report to the approved caller/run metadata. It reads the exact
  root's current lock from Azure CLI. Publication performs the registry content inspection once per
  qualification. In the same run the caller passes the successful publish job's outputs. A separate
  stage must be a successful run of the reviewed workflow on the protected default branch. The caller
  workflow is trusted to upload only the shared publisher's receipt under its reserved artifact name.
  Another job in the trusted stage run, including a compromised action or dependency with artifact-upload
  access, could fabricate a receipt in that run. Keep the stage small. Protected workflow changes, reviewed
  pins, private runner access and environment approval are the existing controls.
- **Scan.** Trivy supplies the SARIF target, the identity (registry digest, or the local layout path and
  config digest) and findings. Keep the report private and use it to inspect a
  held publication. For optional exceptions, the existing runner yq parses the native YAML. One literal
  tracked filename, scoped paths and an expiry prevent an unintended or indefinite override. Trivy applies
  the suppression and expiry.

For a held tag lookup, inspect the native `crane digest <registry>/<image>:<tag>` result on an approved
read-only runner. Use `az acr repository show` for lock attributes. For a held scan, read the private SARIF.
For a rejected receipt, compare the stage path, branch, opaque locator and paired workflow pins in the
GitHub run before retrying.

## Legacy callers and historical rollback

Existing callers default to `legacy` with `vulnerability-gate: report`, HIGH/CRITICAL,
exclusion of unfixed findings, and best-effort locking. `block` withholds qualification
independently of `require-immutable-lock`. `off` skips the legacy scan.
Transitional publish controls include `source-ref`, `platforms`, `build-args`, `runs-on`, `nuget-secret`,
`vulnerability-gate` and `require-immutable-lock`. Strict publication selects its shared security policy once.
`registry` and `expected-registry` default to the shared ACR. Use `AZ_RG` and `AZ_ENV` from the target environment.
Only use `resource-group` or `wait-for-replicas` for a workload that needs an override.

For a qualified shared-registry digest, use the same strict promotion path while its receipt remains available.
For an approved historical shared-registry rollback, use `promotion-policy: historical-rollback`, the exact
previous root, `expected-image-name`, `expected-source-sha` and a recorded `rollback-reason`. The protected
environment supplies the exact allowed root in `OCI_HISTORICAL_ROLLBACK_REFS`, one reference per line, and
requires a recorded human approval. Keep the prior root and pull identity available. For the first MMA cutover,
retain the existing environment-registry rollback runbook until a shared-registry rollback root is qualified.

## EN-44 Release Manifest

Pass `manifest-data` to [release management](../release-management/README.md) when the stage source SHA
matches the release SHA. The existing `artifacts` section holds the ACR root reference and digest. The
`sbom` and `provenance` sections point to the exact digest-addressed blobs in ACR. EN-45 verifies the
contents and EN-44 records their declarations. Managed releases can archive the receipt and SARIF through
existing release asset retention when available.

## Initial adoption and MMA Alpha acceptance

1. **MMA #173/#179.** Review the Backend Alpha Terraform saved plan and complete its separately
   authorized apply before any promotion. Confirm the shared private registry and login/data DNS paths,
   runner access, the app's managed identity and both registry bindings for cutover. In
   `image-stage-alpha.yml`, use strict publication and remove the caller receipt job.
   In `image-promote.yml`, require the shared locator on direct strict dispatch and set
   `publication-workflow: .github/workflows/image-stage-alpha.yml`. Use the separate stage and
   promotion paths for the pilot. Keep PowerSync and the legacy fallback path.
2. **At the stage hold point.** Record the root, runtime digest, matching source SHA, and exact
   SPDX and SLSA v1 references. Confirm a blocking clean scan, retained SARIF and shared receipt,
   the ACR root and retry-tag attributes, and continued availability of the attested artifact.
   Rerun the same stage and confirm the same root is reused. Attempt promotion without a valid receipt
   in an isolated source fixture and verify no ACA mutation.
3. **After separate operational authorization.** Promote the same root to Alpha using the verified receipt.
   Observe a real private ACA pull by managed identity, then smoke-test API functionality, restart and scale.
   Verify the previous image and rollback under the approved path. Review the saved plan for image drift.
   Record the outcomes under INFRA-449 before downstream activation.
4. **Platform #122.** Keep Foundation bound to the exact commit. Replace archive construction and loading
   with the strict stage call and a private read-only qualification job pulling the published root.
   Preserve effective non-root UID, content exclusions, live/ready, unmatched 404 and graceful shutdown checks
   in the runtime script. Gate promotion on their success and update `docs/platform-delivery.md`.
5. **Acquisition #256.** Stage `acq-connectors` and `acq-processing` independently from their existing
   Dockerfiles and feed the qualified roots to the corresponding keys of `foundation_host_images`.
   Terraform provisions the hosts with the approved registry and pull identity. Before shared promotion,
   explicitly transfer each image field to workflow ownership while preserving Terraform ownership of
   configuration and resources. Keep Legacy Mapper #259 and MinewBridge #16 on their coordinated PRs.

## Isolated validation

Install `release-management/requirements-ci.txt` in a disposable environment. Run
`python -m unittest discover -s oci-release/tests -v` and the shared Trivy fixtures with a clean environment
and synthetic values only. These tests use in-memory OCI/Actions fixtures and temporary fake commands.
The OCI source CI runs the same fixture suite and actionlint on the shared workflows and reference caller.
