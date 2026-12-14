"""Test private Terraform module access without a network or a real token."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ACTION = Path(__file__).resolve().parents[1]
META = yaml.safe_load((ACTION / "action.yml").read_text())
SCRIPT = next(item["run"] for item in META["runs"]["steps"] if item.get("id") == "git")
REPOSITORY = "https://github.com/aardex/TerraformModules.git"
GIT = shutil.which("git")

# Stands in for the network check: resolves the credential through real Git
# and accepts only the fixture token.
LS_REMOTE_SHIM = f"""#!/usr/bin/env bash
if [[ "$1" == ls-remote ]]; then
  url="${{3%.git}}.git"; rest="${{url#https://github.com/}}"
  printf 'protocol=https\\nhost=github.com\\npath=%s\\n\\n' "$rest" |
    {GIT} credential fill 2>/dev/null | grep -qx 'password=fixture-token'
  exit $?
fi
exec {GIT} "$@"
"""


GIT_VARS = ["GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1"]


class PrivateModules(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        self.home = self.root / "home"
        self.home.mkdir()
        (self.home / ".gitconfig").write_text("[user]\n\tname = fixture-user\n")
        shim = self.root / "bin"
        shim.mkdir()
        (shim / "git").write_text(LS_REMOTE_SHIM)
        (shim / "git").chmod(0o755)
        self.output = self.root / "output"
        self.summary = self.root / "summary"
        self.env = {
            "PATH": f"{shim}:{os.environ['PATH']}", "HOME": str(self.home),
            "RUNNER_TEMP": str(self.root), "GITHUB_OUTPUT": str(self.output),
            "GITHUB_STEP_SUMMARY": str(self.summary), "SCAN_TYPE": "fs", "TOKEN": "",
            "REPOSITORY": REPOSITORY, "REQUIRED": "false", "PR_AUTHOR": "", "ACTOR": "someone",
        }

    def run_step(self, **overrides):
        self.output.write_text("")
        self.summary.write_text("")
        result = subprocess.run(["bash", "-c", SCRIPT], env={**self.env, **overrides},
                                capture_output=True, text=True)
        outputs = dict(line.split("=", 1) for line in self.output.read_text().splitlines())
        return result, outputs

    def scan_git(self, outputs, *args, stdin=None):
        """Run Git as the scan step would, with the step outputs as its environment."""
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "GIT_TERMINAL_PROMPT": "0",
               "GIT_ASKPASS": "/bin/false", "PRIVATE_MODULE_TOKEN": "fixture-token",
               **{name: outputs.get(name, "") for name in GIT_VARS}}
        return subprocess.run([GIT, *args], env=env, input=stdin, capture_output=True, text=True,
                              check=False).stdout

    def fill(self, outputs, path):
        return self.scan_git(outputs, "credential", "fill",
                             stdin=f"protocol=https\nhost=github.com\npath={path}\n\n")

    def test_without_token_nothing_is_configured(self):
        for scan_type in ["fs", "image"]:
            with self.subTest(scan_type=scan_type):
                result, outputs = self.run_step(SCAN_TYPE=scan_type)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual({}, outputs)
                self.assertEqual("fixture-user", self.scan_git(outputs, "config", "--get", "user.name").strip())
                self.assertNotIn("password=", self.fill(outputs, "aardex/TerraformModules.git"))

    def test_token_is_scoped_to_the_repository_and_not_stored(self):
        result, outputs = self.run_step(TOKEN="fixture-token")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("2", outputs["GIT_CONFIG_COUNT"])
        self.assertNotIn("fixture-token", self.output.read_text())
        self.assertIn("password=fixture-token", self.fill(outputs, "aardex/TerraformModules.git"))
        self.assertNotIn("password=", self.fill(outputs, "aardex/Other.git"))
        self.assertEqual("fixture-user", self.scan_git(outputs, "config", "--get", "user.name").strip())

    def test_unreadable_repository_fails(self):
        result, _ = self.run_step(TOKEN="wrong-token")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(f"Cannot read {REPOSITORY}", result.stdout)

    def test_invalid_repository_fails(self):
        for repository in ["git@github.com:aardex/TerraformModules.git",
                           "https://github.com/aardex/x.git\n[core]", "https://example.com/a/b.git"]:
            with self.subTest(repository=repository):
                result, _ = self.run_step(TOKEN="fixture-token", REPOSITORY=repository)
                self.assertNotEqual(0, result.returncode)

    def test_token_is_rejected_in_image_mode(self):
        result, _ = self.run_step(TOKEN="fixture-token", SCAN_TYPE="image")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("filesystem scans only", result.stdout)

    def test_required_token_fails_closed_except_for_dependabot(self):
        result, _ = self.run_step(REQUIRED="true")
        self.assertNotEqual(0, result.returncode)
        for author, actor in [("dependabot[bot]", "someone"), ("", "dependabot[bot]")]:
            with self.subTest(author=author, actor=actor):
                result, outputs = self.run_step(REQUIRED="true", PR_AUTHOR=author, ACTOR=actor)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("::warning::", result.stdout)
                self.assertIn("Dependabot", self.summary.read_text())
                self.assertEqual({}, outputs)

    def test_scan_step_uses_git_environment_configuration_only(self):
        scan = next(item for item in META["runs"]["steps"] if item.get("id") == "scan")["env"]
        for name in GIT_VARS:
            self.assertEqual(f"${{{{ steps.git.outputs.{name} || env.{name} }}}}", scan[name])
        self.assertNotIn("GIT_CONFIG_GLOBAL", scan)
        self.assertNotIn("Remove private module Git configuration",
                         [item.get("name") for item in META["runs"]["steps"]])


if __name__ == "__main__":
    unittest.main()
