import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "with-terraform-git-auth.sh"


class TerraformPrivateModuleAuthentication(unittest.TestCase):
    def test_oidc_uses_process_git_settings_without_creating_global_config(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {
                "PATH": os.pathsep.join([str(Path(shutil.which("git")).parent), os.defpath]),
                "HOME": directory,
                "AUTH_MODE": "oidc",
                "PRIVATE_MODULES_GITHUB_TOKEN": "synthetic-private-module-token",
            }
            result = subprocess.run(
                ["bash", str(SCRIPT), "git", "credential", "fill"],
                input="protocol=https\nhost=github.com\n\n",
                env=env,
                cwd=directory,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("password=synthetic-private-module-token", result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_legacy_executes_command_without_token_or_git_overrides(self):
        result = subprocess.run(
            ["bash", str(SCRIPT), "bash", "-c", 'printf "%s" "${GIT_CONFIG_COUNT:-unchanged}"'],
            env={"PATH": os.defpath},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "unchanged")
