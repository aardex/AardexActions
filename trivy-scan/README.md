# Trivy filesystem and image scan

[Adoption guide for both scans, optional configuration and report interpretation](../docs/security-scans/README.md).

Composite action for a checked-out repository. Defaults: `fs .`, `vuln,secret,misconfig`, `HIGH,CRITICAL`, Trivy `v0.70.0`, SARIF artifact `trivy-sarif` (7 days), `exit-code: '0'` on findings. Operational errors and missing SARIF still fail. Without optional inputs, the action generates an explicit empty Trivy config (`{}`) and an empty YAML ignore list: existing `trivy.yaml` or `.trivyignore` files cannot silently change or suppress the scan. No `security/` directory, cloud credentials or GitHub Code Scanning is required. The job summary lists rule IDs/counts, not source snippets; SARIF can contain sensitive findings and must remain private. The action uses pinned `aquasecurity/trivy-action` revision `a9c7b0f…`.

```yaml
jobs:
  trivy:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683
        with:
          persist-credentials: false
      - uses: aardex/AardexActions/trivy-scan@<reviewed-commit-sha>
        # No `security/` directory required.
```

Optional project overrides:

```yaml
with:
  config-file: security/trivy.yaml
  ignore-file: security/trivyignore.yaml
```

Both files are optional; a **specified but missing** file fails. Existing implicit Trivy config/ignore files are not opt-in overrides: pass their path explicitly to use them. `scan-ref`, `scanners`, `severity`, `skip-dirs`, `exit-code`, `artifact-name`, `retention-days` are optional inputs. CLI inputs override matching config values. No ignore file means **no suppressed findings**; never add a secret finding to an ignore file instead of handling the incident. Severity filtering may hide some secrets; review scanner behavior before treating this as exhaustive. `fs` does not inspect image layers; the existing `azure-container-app-deploy` action separately scans a published image.

## Registry image scan

Authenticate to the registry before calling the composite. Set `scan-type: image` and
`image-ref: registry/repository@sha256:<manifest-digest>`. Image mode scans the
remote image for vulnerabilities and uses the same pinned Trivy and SARIF upload.
Set `severity` explicitly when adopting a release policy. Set `ignore-unfixed` to
`true` only if that policy excludes unfixed vulnerabilities.

Image mode accepts the same explicit config and ignore inputs. Use Docker login for
registry authentication and action inputs for policy. Pre-existing `TRIVY_*`
environment variables are rejected. For exceptions, use the existing Trivy YAML
format with a specific vulnerability ID, literal paths, a reviewed rationale and
`expired_at`. Use a source-relative YAML filename without whitespace, commas or glob characters. The existing runner yq v4 parses an explicit exception file. Trivy applies the scope and expiry. EN-45 strict policy permits the explicit
ignore file and uses the generated empty config.

`image-result` is `passed`, `findings` or `error`. Both findings and clean scans
retain SARIF. `exit-code: '0'` reports findings and `'1'` blocks them. Scanner
errors, an unexpected target, missing or invalid SARIF, and failed retention fail
the action with either setting. `image-policy` records the effective inputs and
report digest. `report-artifact-id` and `report-artifact-digest` identify the
archived report. Filesystem inputs, defaults, and report paths are unchanged.
