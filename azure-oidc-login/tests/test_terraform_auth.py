import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "validate-terraform-auth.sh"
SESSION = SCRIPT.with_name("terraform-session-context.sh")
CLIENT_ID = "00000000-0000-0000-0000-000000000001"
TENANT_ID = "00000000-0000-0000-0000-000000000002"
SUBSCRIPTION_ID = "00000000-0000-0000-0000-000000000003"


class TerraformOidcAuthentication(unittest.TestCase):
    def run_script(self, *, reuse=False, existing_profile=False, recorded=False, **overrides):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner_temp = root / "runner"
            profile = runner_temp / "profile"
            profile.mkdir(parents=True)
            if existing_profile:
                (profile / "azureProfile.json").touch()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            azure = bin_dir / "az"
            azure.write_text(
                '#!/bin/sh\n[ "$1 $2" = "account show" ] || exit 1\n'
                'printf "%s\\n" "$FIXTURE_ACCOUNT"\n'
            )
            azure.chmod(0o700)
            output = root / "github-env"
            account = {
                "id": SUBSCRIPTION_ID,
                "tenantId": TENANT_ID,
                "user": {"name": CLIENT_ID, "type": "servicePrincipal"},
            }
            env = {
                "PATH": os.pathsep.join([str(bin_dir), os.defpath, str(Path(shutil.which("jq")).parent)]),
                "AUTH_MODE": "oidc",
                "HAS_AZURE_CREDENTIALS": "false",
                "OIDC_CLIENT_ID": CLIENT_ID,
                "OIDC_TENANT_ID": TENANT_ID,
                "OIDC_SUBSCRIPTION_ID": SUBSCRIPTION_ID,
                "RUNNER_TEMP": str(runner_temp),
                "AZURE_CONFIG_DIR": str(profile),
                "ACTIONS_ID_TOKEN_REQUEST_URL": "https://example.invalid",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "fixture-request-token",
                "GITHUB_ENV": str(output),
                "GITHUB_REPOSITORY": "owner/repository",
                "GITHUB_RUN_ID": "813",
                "GITHUB_RUN_ATTEMPT": "2",
                "GITHUB_JOB": "reviewed_apply",
                "FIXTURE_ACCOUNT": json.dumps(account),
            }
            if reuse:
                env.update(
                    REUSE_OIDC_SESSION="true",
                    ARM_CLIENT_ID=CLIENT_ID,
                    ARM_TENANT_ID=TENANT_ID,
                    ARM_SUBSCRIPTION_ID=SUBSCRIPTION_ID,
                    ARM_USE_OIDC="true",
                    ARM_USE_AZUREAD="true",
                    ARM_USE_CLI="false",
                    ARM_USE_MSI="false",
                    ARM_USE_AKS_WORKLOAD_IDENTITY="false",
                    ARM_ENVIRONMENT="public",
                )
            if recorded:
                same_job = subprocess.run(
                    ["bash", str(SESSION)], env=env, check=True, capture_output=True, text=True
                )
                env["TF_AZURE_OIDC_SESSION"] = same_job.stdout.strip()
            env.update(overrides)
            result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
            self.assertFalse(output.exists(), "The preflight must leave the job environment unchanged")
            self.assertNotIn("fixture-request-token", result.stdout + result.stderr)
            return result

    def test_existing_legacy_inputs_pass_without_oidc_context(self):
        result = self.run_script(
            AUTH_MODE="legacy",
            HAS_AZURE_CREDENTIALS="true",
            OIDC_CLIENT_ID="",
            OIDC_TENANT_ID="",
            AZURE_CONFIG_DIR="",
            ACTIONS_ID_TOKEN_REQUEST_TOKEN="",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_oidc_requires_isolated_empty_profile(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        for overrides in (
            {"existing_profile": True},
            {"AZURE_CONFIG_DIR": ""},
            {"AZURE_CONFIG_DIR": "/"},
        ):
            with self.subTest(overrides=overrides):
                self.assertNotEqual(self.run_script(**overrides).returncode, 0)

    def test_oidc_rejects_mixed_credentials_and_missing_oidc_permission(self):
        for overrides in (
            {"HAS_AZURE_CREDENTIALS": "true"},
            {"ARM_CLIENT_SECRET": "fixture-secret"},
            {"ACTIONS_ID_TOKEN_REQUEST_TOKEN": ""},
        ):
            with self.subTest(overrides=overrides):
                result = self.run_script(**overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("fixture-secret", result.stdout + result.stderr)

    def test_reuse_accepts_only_matching_provider_and_cli_context(self):
        self.assertEqual(self.run_script(reuse=True, existing_profile=True, recorded=True).returncode, 0)
        for overrides in (
            {"GITHUB_RUN_ATTEMPT": "3"},
            {"GITHUB_JOB": "another_job"},
            {"ARM_USE_CLI": "true"},
            {"ARM_CLIENT_ID": TENANT_ID},
            {"FIXTURE_ACCOUNT": '{"user":{"type":"user"}}'},
        ):
            with self.subTest(overrides=overrides):
                self.assertNotEqual(self.run_script(reuse=True, existing_profile=True, recorded=True, **overrides).returncode, 0)

    def test_matching_cli_metadata_without_recorded_oidc_login_is_rejected(self):
        result = self.run_script(reuse=True, existing_profile=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Reuse requires the OIDC session", result.stderr)

    def test_unknown_auth_mode_and_invalid_reuse_fail(self):
        self.assertNotEqual(self.run_script(AUTH_MODE="auto").returncode, 0)
        self.assertNotEqual(self.run_script(REUSE_OIDC_SESSION="maybe").returncode, 0)
        self.assertNotEqual(self.run_script(REUSE_OIDC_SESSION="").returncode, 0)

    def test_direct_apply_signs_in_to_cli_after_native_init_and_before_claim(self):
        manifest = (SCRIPT.parents[1] / "terraform-apply-saved" / "action.yml").read_text()
        self.assertLess(manifest.index("Configure native Terraform OIDC"), manifest.index("Verify checkout and initialize"))
        self.assertLess(manifest.index("Verify checkout and initialize"), manifest.index("Authenticate deployment identity with OIDC"))
        self.assertLess(manifest.index("Authenticate deployment identity with OIDC"), manifest.index("Verify and claim reviewed plan"))
