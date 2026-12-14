"""Plan and apply fixtures use only Terraform's built-in local provider."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ACTION = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('terraform'), 'Terraform is not installed')
class TerraformObservabilityTests(unittest.TestCase):
    def test_real_apply_success_and_failure_obfuscate_provider_values(self):
        for failure in (False, True):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                provisioner = '''
  provisioner "local-exec" {
    command = "printf SYNTHETIC_PROVISIONER_SECRET >&2; exit 4"
  }
''' if failure else ''
                (root / 'main.tf').write_text('''
resource "terraform_data" "fixture" {
  input = sensitive("SYNTHETIC_SENSITIVE")
''' + provisioner + '''
}
output "fixture" {
  value = "SYNTHETIC_UNMARKED"
}
''')
                (root / 'terraform.rc').write_text('disable_checkpoint = true\n')
                env = {'PATH': os.environ['PATH'], 'HOME': temp, 'TMPDIR': temp,
                       'TF_CLI_CONFIG_FILE': str(root / 'terraform.rc'),
                       'GITHUB_STEP_SUMMARY': str(root / 'summary'),
                       'GITHUB_OUTPUT': str(root / 'output')}
                def run(*cmd, **updates):
                    return subprocess.run(cmd, cwd=root, env={**env, **updates},
                                          capture_output=True, text=True)
                self.assertEqual(run('terraform', 'init', '-backend=false', '-get=false').returncode, 0)
                self.assertEqual(run('terraform', 'plan', '-out=tfplan.tfplan').returncode, 0)
                result = run('bash', str(ACTION / 'run-terraform.sh'), 'apply',
                             'terraform', 'apply', '-json', 'tfplan.tfplan')
                self.assertEqual(result.returncode, int(failure))
                self.assertIn('output-ready=true', (root / 'output').read_text())
                render = run('python3', str(ACTION / 'summarize-apply.py'),
                             APPLY_OUTCOME='failure' if failure else 'success',
                             APPLY_EXIT_CODE=str(result.returncode), APPLY_OUTPUT_READY='true')
                self.assertEqual(render.returncode, 0)
                report = (root / 'summary').read_text()
                self.assertIn('terraform_data.fixture', report)
                if failure:
                    self.assertIn('Terraform provisioner failed', report)
                    self.assertIn('main.tf:', report)
                else:
                    self.assertIn('1 added, 0 changed, 0 destroyed', report)
                self.assertNotIn('SYNTHETIC_', report + result.stdout + result.stderr)
