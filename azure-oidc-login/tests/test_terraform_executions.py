from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
OIDC_LOGIN = "aardex/AardexActions/azure-oidc-login@"


def action(name):
    return (ROOT / name / "action.yml").read_text()


def step(text, name):
    marker = f"    - name: {name}\n"
    return text.split(marker, 1)[1].split("\n    - name: ", 1)[0]


class TerraformExecutionAuthentication(unittest.TestCase):
    def test_all_actions_default_to_legacy_validate_and_reuse_shared_login(self):
        for name in ("terraform-deploy", "terraform-apply-saved", "terraform-destroy"):
            with self.subTest(name=name):
                text = action(name)
                self.assertIn("  auth-mode:\n    required: false\n    default: 'legacy'", text)
                self.assertIn("validate-terraform-auth.sh", step(text, "Validate Azure authentication"))
                self.assertEqual(text.count(OIDC_LOGIN), 1)
                self.assertIn("inputs.auth-mode == 'oidc'", step(text, "Authenticate deployment identity with OIDC"))

    def test_oidc_keeps_runner_global_git_config_untouched(self):
        cases = (
            ("terraform-deploy", "Configure Git credential URL", "Terraform Init"),
            ("terraform-destroy", "Configure Git credential URL", "Terraform Init"),
            ("terraform-apply-saved", "Configure private module access", "Verify checkout and initialize"),
        )
        for name, legacy_config, init in cases:
            with self.subTest(name=name):
                text = action(name)
                self.assertIn("inputs.auth-mode == 'legacy'", step(text, legacy_config))
                init_step = step(text, init)
                self.assertIn("with-terraform-git-auth.sh", init_step)
                self.assertIn("PRIVATE_MODULES_GITHUB_TOKEN: ${{ inputs.github-token }}", init_step)

    def test_reviewed_apply_does_not_repeat_oidc_login(self):
        deploy = action("terraform-deploy")
        old_delegate = step(deploy, "Apply reviewed saved plan")
        self.assertIn("inputs.auth-mode == 'legacy'", old_delegate)
        self.assertIn("@d0c20d15e770478582e1c51c6d74cdae9add7688", old_delegate)
        self.assertIn("azure-credentials", old_delegate)
        new_delegate = step(deploy, "Apply reviewed saved plan with OIDC")
        self.assertIn("inputs.auth-mode == 'oidc'", new_delegate)
        self.assertIn("terraform-apply-saved@d0c20d15e770478582e1c51c6d74cdae9add7688", new_delegate)
        self.assertIn("reuse-oidc-session: 'true'", new_delegate)
        self.assertNotIn("azure-credentials", new_delegate)
        self.assertIn("inputs.auth-mode == 'legacy'", step(deploy, "Authenticate for reviewed plan lookup"))
        self.assertLess(deploy.index("Authenticate deployment identity with OIDC"), deploy.index("Record the OIDC session for reviewed apply"))
        self.assertLess(deploy.index("Record the OIDC session for reviewed apply"), deploy.index("Resolve reviewed plan metadata"))
        self.assertLess(deploy.index("Terraform Plan"), deploy.index("Authenticate deployment identity with OIDC"))
        self.assertLess(deploy.index("Authenticate deployment identity with OIDC"), deploy.index("Store reviewed plan"))
        self.assertRegex(step(deploy, "Setup Terraform"), r"hashicorp/setup-terraform@[0-9a-f]{40}\b")
        self.assertRegex(step(deploy, "Checkout reviewed commit"), r"actions/checkout@[0-9a-f]{40}\b")

        saved = action("terraform-apply-saved")
        self.assertIn("inputs.reuse-oidc-session == 'false'", step(saved, "Authenticate deployment identity with OIDC"))
        self.assertIn("inputs.auth-mode == 'legacy'", step(saved, "Authenticate deployment identity"))
        self.assertLess(saved.index("Verify checkout and initialize"), saved.index("Verify and claim reviewed plan"))
        self.assertLess(saved.index("Verify and claim reviewed plan"), saved.index("Apply reviewed plan"))

    def test_destroy_keeps_legacy_artifacts_and_uses_counts_for_oidc(self):
        destroy = action("terraform-destroy")
        self.assertIn("inputs.auth-mode == 'legacy'", step(destroy, "Upload Destroy Plan Artifact"))
        self.assertIn("inputs.auth-mode == 'legacy'", step(destroy, "Extract Azure credentials"))
        self.assertIn("plan -destroy", step(destroy, "Terraform Plan Destroy"))
        self.assertIn("inputs.auth-mode == 'oidc'", step(destroy, "Summarize OIDC destroy plan"))
        self.assertIn("inputs.apply == 'true'", step(destroy, "Terraform Apply Destroy"))
        self.assertIn("terraform_wrapper: ${{ inputs.auth-mode == 'legacy' }}", step(destroy, "Setup Terraform"))
        self.assertIn('mktemp -d "$RUNNER_TEMP/terraform-destroy.XXXXXX"', step(destroy, "Prepare private OIDC destroy files"))
        self.assertIn('rm -rf -- "$DESTROY_FILES"', step(destroy, "Remove local OIDC destroy files"))
