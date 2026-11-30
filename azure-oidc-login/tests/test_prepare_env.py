import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "prepare-env.sh"
ID = "00000000-0000-0000-0000-000000000001"


class PrepareOidcEnvironment(unittest.TestCase):
    def run_script(self, *, trace=False, **overrides):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "github-env"
            env = {
                "PATH": os.defpath,
                "GITHUB_ENV": str(output),
                "OIDC_CLIENT_ID": ID,
                "OIDC_TENANT_ID": ID,
                "OIDC_SUBSCRIPTION_ID": ID,
                "ACTIONS_ID_TOKEN_REQUEST_URL": "https://example.invalid",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "fixture-request-token",
            }
            env.update(overrides)
            command = ["bash", "-x", str(SCRIPT)] if trace else ["bash", str(SCRIPT)]
            result = subprocess.run(
                command, env=env, capture_output=True, text=True, check=False
            )
            return result, output.read_text() if output.exists() else ""

    def test_exports_terraform_oidc_and_disables_fallbacks(self):
        result, exported = self.run_script(ARM_ENVIRONMENT="usgovernment")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(exported.splitlines(), [
            f"ARM_CLIENT_ID={ID}",
            f"ARM_TENANT_ID={ID}",
            f"ARM_SUBSCRIPTION_ID={ID}",
            "ARM_USE_OIDC=true",
            "ARM_USE_CLI=false",
            "ARM_USE_MSI=false",
            "ARM_USE_AKS_WORKLOAD_IDENTITY=false",
            "ARM_USE_AZUREAD=true",
            "ARM_ENVIRONMENT=public",
        ])

    def test_missing_oidc_permission_fails_before_configuration(self):
        result, exported = self.run_script(ACTIONS_ID_TOKEN_REQUEST_TOKEN="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("id-token: write", result.stderr)
        self.assertEqual(exported, "")

    def test_alternate_credentials_are_rejected_without_logging_values(self):
        for key in ("ARM_CLIENT_SECRET", "ARM_CLIENT_SECRET_FILE_PATH", "ARM_CLIENT_CERTIFICATE",
                    "ARM_ACCESS_KEY", "ARM_SAS_TOKEN", "ARM_OIDC_TOKEN", "ARM_OIDC_REQUEST_TOKEN"):
            with self.subTest(credential=key):
                result, exported = self.run_script(**{key: "fixture-value"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertNotIn("fixture-value", result.stdout + result.stderr)
                self.assertEqual(exported, "")

    def test_alternate_identity_and_authority_are_rejected(self):
        for key in (
            "ARM_CLIENT_ID_FILE_PATH",
            "ARM_ADO_PIPELINE_SERVICE_CONNECTION_ID",
            "ARM_OIDC_AZURE_SERVICE_CONNECTION_ID",
            "ARM_METADATA_HOSTNAME",
            "ARM_METADATA_HOST",
            "ARM_AUXILIARY_TENANT_IDS",
        ):
            with self.subTest(override=key):
                result, exported = self.run_script(**{key: "fixture-override"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertNotIn("fixture-override", result.stdout + result.stderr)
                self.assertEqual(exported, "")

    def test_shell_tracing_does_not_print_the_request_token(self):
        result, _ = self.run_script(trace=True)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("fixture-request-token", result.stdout + result.stderr)

    def test_invalid_ids_cannot_inject_environment_lines(self):
        result, exported = self.run_script(OIDC_SUBSCRIPTION_ID=ID + "\nARM_USE_CLI=true")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(exported, "")
