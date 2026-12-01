# OCI release (EN-45 / INFRA-396)

Use [OCI publish](../.github/workflows/oci-publish.yml) to stage one root digest for an exact source SHA.
Complete any product-specific checks against that staged artifact, then use
[OCI promote](../.github/workflows/oci-promote-containerapp.yml) to deploy that same root to each approved
environment. The root is the release, deployment and rollback identity. A single manifest is its own runtime.
An attested index points to one runnable `linux/amd64` manifest and the native BuildKit evidence.

## New consumers

- Set `publication-policy: strict` on a protected default-branch push or manual run. The default private runner
  group `aardex` is required. Set image name, Dockerfile, build context and an optional release version.
  Strict inputs use repository-relative paths and a tracked Dockerfile. Existing consumers using non-secret
  build arguments can keep their legacy policy during migration. Strict builds currently accept no build arguments.
  Package auth uses the existing `nuget_pat` BuildKit secret during restore.
- The publisher generates SPDX and unsigned SLSA v1 in minimal mode, scans the exact remote runtime digest
  with blocking Trivy HIGH/CRITICAL including unfixed findings, and verifies native ACR root and unique-tag
  protections. Use `trivy-ignore-file` for tracked, explicitly reviewed and expiring YAML exceptions. See the
  [Trivy contract](../trivy-scan/README.md) for rule, exact path, review statement and expiry.
- The publisher serializes attempts for the same image within the caller repository. Use a single authorized
  publisher for each ACR repository. A registry-authorized manifest miss permits building. A present tag is
  reused only after checks succeed. An auth or registry error or an incompatible existing artifact holds
  publication. Never rebuild a held digest or reassign its release tag.
- Qualified outputs include `image-ref`, `digest` (root), `runtime-digest`, `publication-receipt`,
  `source-sha`, and `manifest-data`. The receipt and SARIF stay in GitHub Actions for up to 30 days, subject
  to repository retention. The summary records the receipt locator for another run. Lock failure, scanner
  failure or blocking findings withhold qualification. `immutable-lock-verified` is independent lock evidence.
- Set `promotion-policy: strict`, `expected-image-name` and the checked-in
  `publication-workflow` path. Pass `image-ref` and `publication-receipt` from the stage outputs or use
  the exact values from a separate successful stage run. In both cases the promoter verifies the protected
  caller, run and attempt, same pinned publisher revision, native job identity, artifact metadata,
  runtime, attestations, scan policy and current root lock. Grant the caller `contents: read` and
  `actions: read`. Complete outstanding promotions before changing the pinned revision. For an expired
  receipt, an authorized rerun of the original stage reuses its root and issues a new receipt at the original pin.
  A different workflow pin, missing evidence or a bare digest holds strict promotion.
- Configure required reviewers and use `require-approval: true` wherever approval is required.
  The promoter checks ACA registry access before an update and waits for a provisioned, healthy revision.
  It records the previous and new image and revision, runtime digest, receipt and approvers.
  `wait-for-replicas: false` permits scale-to-zero while retaining the health check.

The [reference consumer](examples/image-release.yml) demonstrates the same-run and separate-stage handoffs.
Insert product checks before promotion and pass the same root to each target. Keep configuration in the
workload environment. Terraform owns initial ACA, network and pull identities. Give the publisher only the
registry write and metadata access needed to publish and lock. The promoter needs registry read and workload
rollout permissions. The app identity needs registry pull access. Authentication changes follow INFRA-407.

## Legacy callers and historical rollback

Existing callers default to `legacy` with `vulnerability-gate: report`, HIGH/CRITICAL,
`vulnerability-ignore-unfixed: true`, and best-effort locking. `block` withholds qualification
independently of `require-immutable-lock`. `off` skips the legacy scan.
Legacy defaults are transitional and should be removed from a caller once it adopts strict publication.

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
