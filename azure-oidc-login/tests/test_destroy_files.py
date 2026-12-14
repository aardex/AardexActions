import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


PLAN = Path(__file__).resolve().parents[2] / "terraform-destroy" / "plan-oidc-destroy.sh"


class OidcDestroyFilesTest(unittest.TestCase):
    def test_detailed_exitcode_and_diagnostics_stay_in_the_private_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / "scratch"
            scratch.mkdir(mode=0o700)
            repo = root / "checkout"
            repo.mkdir()
            untouched = root / "untouched.txt"
            untouched.write_text("existing contents")
            (repo / "result.txt").symlink_to(untouched)
            (repo / "tfdestroy.tfplan").write_text("existing plan")
            terraform = root / "terraform"
            terraform.write_text(
                '#!/bin/bash\n'
                'printf "synthetic diagnostic: %s\\n" "$*" >&2\n'
                'for arg; do\n'
                '  if [[ "$arg" == -out=* ]]; then printf "saved plan" > "${arg#-out=}"; fi\n'
                'done\n'
                'exit "$TEST_TERRAFORM_STATUS"\n'
            )
            terraform.chmod(0o700)
            env = {
                "PATH": str(root) + os.pathsep + os.defpath,
                "DESTROY_FILES": str(scratch),
                "PLAN_ARGS": "-detailed-exitcode -var=synthetic_value",
            }
            for exit_code in (0, 2, 1):
                with self.subTest(terraform_exit=exit_code):
                    result = subprocess.run(
                        ["bash", str(PLAN)],
                        cwd=repo,
                        env={**env, "TEST_TERRAFORM_STATUS": str(exit_code)},
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0 if exit_code == 2 else exit_code)
                    self.assertNotIn("synthetic_value", result.stdout + result.stderr)
            self.assertEqual(untouched.read_text(), "existing contents")
            self.assertEqual((repo / "tfdestroy.tfplan").read_text(), "existing plan")
            self.assertIn("synthetic_value", (scratch / "plan.txt").read_text())
            self.assertEqual(stat.S_IMODE((scratch / "plan.txt").stat().st_mode), 0o600)
            self.assertEqual((scratch / "tfdestroy.tfplan").read_text(), "saved plan")
