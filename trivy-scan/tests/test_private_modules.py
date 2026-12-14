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


def git_section(item):
    return next(entry for entry in META["runs"]["steps"] if entry.get("id") == item)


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
            "REPOSITORIES": REPOSITORY, "REQUIRED": "false", "PR_AUTHOR": "", "ACTOR": "someone",
        }

    def run_step(self, **overrides):
        self.output.write_text("")
        self.summary.write_text("")
        result = subprocess.run(["bash", "-c", SCRIPT], env={**self.env, **overrides},
                                capture_output=True, text=True)
        outputs = dict(line.split("=", 1) for line in self.output.read_text().splitlines())
        return result, outputs

    def git_as_scan(self, config, *args):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "GIT_CONFIG_GLOBAL": config}
        return subprocess.run([GIT, *args], env=env, capture_output=True, text=True, check=False)

    def fill(self, config, path):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "GIT_CONFIG_GLOBAL": config,
               "PRIVATE_MODULE_TOKEN": "fixture-token", "GIT_TERMINAL_PROMPT": "0",
               "GIT_ASKPASS": "/bin/false"}
        return subprocess.run([GIT, "credential", "fill"], env=env, capture_output=True, text=True,
                              input=f"protocol=https\nhost=github.com\npath={path}\n\n").stdout

    def test_without_token_git_keeps_the_callers_global_config(self):
        result, outputs = self.run_step()
        self.assertEqual(0, result.returncode, result.stderr)
        config = outputs["config"]
        self.assertNotIn("credential", Path(config).read_text())
        self.assertEqual("fixture-user", self.git_as_scan(config, "config", "--get", "user.name").stdout.strip())

    def test_existing_global_config_override_is_included(self):
        custom = self.root / "custom.gitconfig"
        custom.write_text("[user]\n\tname = custom-user\n")
        result, outputs = self.run_step(GIT_CONFIG_GLOBAL=str(custom))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("custom-user",
                         self.git_as_scan(outputs["config"], "config", "--get", "user.name").stdout.strip())

    def test_token_is_scoped_to_listed_repositories_and_not_stored(self):
        result, outputs = self.run_step(TOKEN="fixture-token")
        self.assertEqual(0, result.returncode, result.stderr)
        config = outputs["config"]
        self.assertNotIn("fixture-token", Path(config).read_text())
        self.assertIn("password=fixture-token", self.fill(config, "aardex/TerraformModules.git"))
        self.assertNotIn("password=", self.fill(config, "aardex/Other.git"))
        self.assertEqual("fixture-user", self.git_as_scan(config, "config", "--get", "user.name").stdout.strip())

    def test_unreadable_repository_fails(self):
        result, _ = self.run_step(TOKEN="wrong-token")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(f"Cannot read {REPOSITORY}", result.stdout)

    def test_invalid_repository_fails(self):
        for repository in ["git@github.com:aardex/TerraformModules.git",
                           'https://github.com/aardex/x.git"\n[core]']:
            with self.subTest(repository=repository):
                result, _ = self.run_step(TOKEN="fixture-token", REPOSITORIES=repository)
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
                self.assertNotIn("credential", Path(outputs["config"]).read_text())

    def test_scan_step_reads_the_prepared_config(self):
        scan = git_section("scan")["env"]
        self.assertEqual("${{ steps.git.outputs.config }}", scan["GIT_CONFIG_GLOBAL"])
        self.assertEqual("${{ inputs.private-module-token }}", scan["PRIVATE_MODULE_TOKEN"])
        cleanup = META["runs"]["steps"][-1]
        self.assertIn("always()", cleanup["if"])


if __name__ == "__main__":
    unittest.main()
