import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "with-azure-sdk-workload-identity.sh"
CLIENT = "c4df62c0-a631-4376-8496-5ac0f2e2b439"
TENANT = "4bd06aff-8447-42c4-a40a-9d44a482a13d"
PROBE = 'printf "%s|%s|%s|%s|%s" "$AZURE_CLIENT_ID" "$AZURE_TENANT_ID" "${AZURE_CLIENT_SECRET:-none}" "$(cat "$AZURE_FEDERATED_TOKEN_FILE")" "$(stat -c %a "$AZURE_FEDERATED_TOKEN_FILE" 2>/dev/null || stat -f %Lp "$AZURE_FEDERATED_TOKEN_FILE")"; printf "%s" "$AZURE_FEDERATED_TOKEN_FILE" > "$PROBE_OUT"'


class AzureSdkWorkloadIdentity(unittest.TestCase):
    def run_script(self, extra, command, curl_body='{"value":"synthetic-github-oidc-token"}'):
        with tempfile.TemporaryDirectory() as directory:
            bin_dir = Path(directory, "bin")
            bin_dir.mkdir()
            calls = Path(directory, "curl-calls")
            fake_curl = bin_dir / "curl"
            fake_curl.write_text(textwrap.dedent(f"""\
                #!/usr/bin/env bash
                printf '%s\\n' "$*" >> {calls}
                printf '%s' '{curl_body}'
            """))
            fake_curl.chmod(0o755)
            env = {
                "PATH": os.pathsep.join([str(bin_dir), str(Path(shutil.which("jq")).parent), os.defpath]),
                "RUNNER_TEMP": directory,
                "PROBE_OUT": str(Path(directory, "probe")),
                **extra,
            }
            result = subprocess.run(["bash", str(SCRIPT), "bash", "-c", command], env=env, capture_output=True, text=True)
            probe = Path(directory, "probe")
            used_file = probe.read_text() if probe.exists() else None
            leftover = sorted(p.name for p in Path(directory).iterdir() if p.name.startswith("azure-sdk-oidc."))
            return result, (calls.read_text() if calls.exists() else ""), used_file, leftover

    def oidc_env(self, **overrides):
        return {
            "AUTH_MODE": "oidc",
            "AZURE_SDK_WORKLOAD_IDENTITY": "true",
            "ARM_CLIENT_ID": CLIENT,
            "ARM_TENANT_ID": TENANT,
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.example/request?api-version=2.0",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "synthetic-request-token",
            "AZURE_CLIENT_SECRET": "must-be-removed",
            **overrides,
        }

    def test_exposes_private_refreshed_token_file_and_cleans_up(self):
        result, calls, used_file, leftover = self.run_script(self.oidc_env(), PROBE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{CLIENT}|{TENANT}|none|synthetic-github-oidc-token|600")
        self.assertIn("audience=api://AzureADTokenExchange", calls)
        self.assertIn("Authorization: Bearer synthetic-request-token", calls)
        self.assertFalse(Path(used_file).exists())
        self.assertEqual(leftover, [])

    def test_refreshes_the_token_during_a_long_command(self):
        result, calls, _, leftover = self.run_script(self.oidc_env(AZURE_SDK_TOKEN_REFRESH_SECONDS="1"), "sleep 2.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(calls.count("audience=api://AzureADTokenExchange"), 3)
        self.assertEqual(leftover, [])

    def test_propagates_the_command_status(self):
        result, _, _, leftover = self.run_script(self.oidc_env(), "exit 7")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(leftover, [])

    def test_legacy_and_no_opt_in_are_unchanged(self):
        for extra in ({"AUTH_MODE": "legacy", "AZURE_SDK_WORKLOAD_IDENTITY": "true"}, self.oidc_env(AZURE_SDK_WORKLOAD_IDENTITY="false")):
            result, calls, _, _ = self.run_script(extra, 'printf "%s" "${AZURE_FEDERATED_TOKEN_FILE:-unset}"')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "unset")
            self.assertEqual(calls, "")

    def test_requires_github_oidc_and_native_identity(self):
        for override in ({"ACTIONS_ID_TOKEN_REQUEST_URL": ""}, {"ARM_CLIENT_ID": "not-a-guid"}):
            result, _, _, _ = self.run_script(self.oidc_env(**override), "true")
            self.assertEqual(result.returncode, 1)

    def test_fails_closed_without_a_token(self):
        result, _, _, leftover = self.run_script(self.oidc_env(), "true", curl_body='{}')
        self.assertEqual(result.returncode, 1)
        self.assertIn("Could not obtain", result.stderr)
        self.assertEqual(leftover, [])


if __name__ == "__main__":
    unittest.main()
