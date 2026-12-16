"""Test the image contract without running Trivy or contacting a registry."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ACTION = Path(__file__).resolve().parents[1]
META = yaml.safe_load((ACTION / "action.yml").read_text())
IMAGE = "fixture.azurecr.io/example@sha256:" + "a" * 64


def step(step_id):
    return next(item["run"] for item in META["runs"]["steps"] if item.get("id") == step_id)


class ImageEvidence(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.directory = Path(fixture.name)
        self.report = self.directory / "result.sarif"
        self.output = self.directory / "output"
        self.env = {
            "PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(self.output),
            "GITHUB_ACTION_PATH": str(ACTION), "RUNNER_TEMP": str(self.directory),
            "IMAGE_REF": IMAGE, "IGNORE_UNFIXED": "false", "SEVERITY": "HIGH,CRITICAL",
            "EXIT_CODE": "1", "SCAN_TYPE": "image", "CONFIG": "", "IGNORE": "",
            "CONFIG_EXPLICIT": "false", "IGNORE_EXPLICIT": "false",
            "REPORT": str(self.report), "SCAN_OUTCOME": "success",
        }

    def run_evidence(self, **overrides):
        self.output.write_text("")
        subprocess.run([sys.executable, str(ACTION / "image-evidence.py")],
                       env={**self.env, **overrides}, check=True, cwd=self.directory)
        return dict(line.split("=", 1) for line in self.output.read_text().splitlines())

    def write_report(self, findings=(), image=IMAGE, pulled=IMAGE):
        self.report.write_text(json.dumps({"version": "2.1.0", "runs": [{
            "results": list(findings), "properties": {"imageName": image, "repoDigests": [pulled]},
        }]}))

    def test_records_clean_fixed_and_unfixed_results(self):
        self.write_report()
        clean = self.run_evidence()
        self.assertEqual("passed", clean["result"])
        policy = json.loads(clean["policy"])
        self.assertEqual("sha256:" + hashlib.sha256(self.report.read_bytes()).hexdigest(),
                         policy["report_digest"])
        self.assertIs(policy["ignore_unfixed"], False)
        for findings in [{"ruleId": "CVE-fixture-fixed"}, {"ruleId": "CVE-fixture-unfixed"}]:
            with self.subTest(findings=findings):
                self.write_report([findings])
                self.assertEqual("findings", self.run_evidence()["result"])
        self.assertIs(json.loads(self.run_evidence(IGNORE_UNFIXED="true")["policy"])["ignore_unfixed"], True)

    def test_failure_does_not_pass_even_with_previous_report(self):
        self.write_report()
        self.assertEqual({"result": "error"}, self.run_evidence(SCAN_OUTCOME="failure"))
        self.write_report(pulled=IMAGE[:-1] + "b")
        self.assertEqual({"result": "error"}, self.run_evidence())
        self.write_report(image=IMAGE + "b")
        self.assertEqual({"result": "error"}, self.run_evidence())
        self.report.write_text("{bad")
        self.assertEqual({"result": "error"}, self.run_evidence())
        self.report.unlink()
        self.assertEqual({"result": "error"}, self.run_evidence())

    def config(self, **overrides):
        return subprocess.run(["bash", "-c", step("config")], cwd=self.directory,
                              env={**self.env, **overrides}, capture_output=True, text=True)

    def test_explicit_config_and_scoped_ignore_work_on_a_clean_checkout(self):
        (self.directory / "config.yaml").write_text("{}")
        (self.directory / "ignore.yaml").write_text(
            "vulnerabilities:\n  - id: CVE-2026-1234\n    paths: ['application.deps.json']\n"
            "    statement: Reviewed exception, reference SEC-1\n    expired_at: 2027-01-31\n"
        )
        result = self.config(CONFIG="config.yaml", IGNORE="ignore.yaml")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse((self.directory / ".security-reports").exists())
        (self.directory / "ignore.yaml").write_text("vulnerabilities: [{id: CVE-2026-1234}]")
        self.assertNotEqual(0, self.config(CONFIG="config.yaml", IGNORE="ignore.yaml").returncode)

    def test_exception_document_requires_a_list(self):
        for value in ["{}", "''", "null"]:
            with self.subTest(value=value):
                (self.directory / "ignore.yaml").write_text(f"vulnerabilities: {value}\n")
                self.assertNotEqual(0, self.config(IGNORE="ignore.yaml").returncode)

    def test_exception_path_cannot_select_a_different_file_in_the_upstream_action(self):
        for name in ['ignore.yaml', ',ignore.yaml', ' ignore.yaml', 'ignore*.yaml']:
            (self.directory / name).write_text('vulnerabilities: []\n')
        self.assertEqual(0, self.config(IGNORE='ignore.yaml').returncode)
        for name in [',ignore.yaml', ' ignore.yaml', 'ignore*.yaml', './sub/../ignore.yaml']:
            with self.subTest(name=name):
                self.assertNotEqual(0, self.config(IGNORE=name).returncode)

    def test_inherited_image_policy_and_bad_reference_fail(self):
        large_env = {f"ZZ_FIXTURE_{number:04d}": "x" for number in range(2500)}
        self.assertNotEqual(0, self.config(TRIVY_IGNORE_STATUS="affected", **large_env).returncode)
        self.assertNotEqual(0, self.config(IMAGE_REF="fixture.azurecr.io/example:latest").returncode)

    def test_filesystem_defaults_and_report_path_still_work(self):
        self.assertEqual("fs", META["inputs"]["scan-type"]["default"])
        self.assertEqual("vuln,secret,misconfig", META["inputs"]["scanners"]["default"])
        self.assertEqual(".git,.terraform,.security-reports", META["inputs"]["skip-dirs"]["default"])
        result = self.config(SCAN_TYPE="fs", IMAGE_REF="", TRIVY_IGNORE_STATUS="affected")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("report=trivy-results.sarif", self.output.read_text())


if __name__ == "__main__":
    unittest.main()


class LayoutEvidence(unittest.TestCase):
    """A local OCI layout scan is bound to the exact image-ref manifest through its config digest."""

    setUp = ImageEvidence.setUp
    run_evidence = ImageEvidence.run_evidence
    write_report = ImageEvidence.write_report

    def layout(self):
        layout = self.directory / "layout"
        blobs = layout / "blobs" / "sha256"
        blobs.mkdir(parents=True)
        config = b'{"architecture":"amd64","os":"linux"}'
        config_digest = "sha256:" + hashlib.sha256(config).hexdigest()
        (blobs / config_digest[7:]).write_bytes(config)
        manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                               "config": {"digest": config_digest, "size": len(config)}, "layers": []}).encode()
        digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
        (blobs / digest[7:]).write_bytes(manifest)
        return layout, "fixture.azurecr.io/example@" + digest, config_digest

    def prepare(self, layout, image_ref):
        scan = Path(tempfile.mkdtemp(dir=self.directory))
        return scan, subprocess.run([sys.executable, str(ACTION / "image-evidence.py"), "layout", str(layout),
                                     image_ref, str(scan)], capture_output=True, text=True)

    def test_layout_scan_exposes_only_the_requested_manifest(self):
        layout, image_ref, config = self.layout()
        scan, result = self.prepare(layout, image_ref)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(config, result.stdout.strip())
        index = json.loads((scan / "index.json").read_text())
        self.assertEqual([image_ref.rsplit("@", 1)[1]], [item["digest"] for item in index["manifests"]])
        _, missing = self.prepare(layout, image_ref[:-1] + ("0" if image_ref[-1] != "0" else "1"))
        self.assertNotEqual(0, missing.returncode)

    def test_layout_evidence_requires_the_prepared_input_and_config(self):
        layout, image_ref, config = self.layout()
        scan, _ = self.prepare(layout, image_ref)
        env = {"IMAGE_REF": image_ref, "LAYOUT_INPUT": str(scan), "LAYOUT_CONFIG": config}

        def report(name, image_id):
            self.report.write_text(json.dumps({"version": "2.1.0", "runs": [{
                "results": [], "properties": {"imageName": name, "imageID": image_id, "repoDigests": None},
            }]}))

        report(str(scan), config)
        evidence = self.run_evidence(**env)
        self.assertEqual("passed", evidence["result"])
        policy = json.loads(evidence["policy"])
        self.assertEqual(("oci-layout", image_ref), (policy["source"], policy["image_ref"]))
        report(str(scan), "sha256:" + "c" * 64)
        self.assertEqual({"result": "error"}, self.run_evidence(**env))
        report(str(layout), config)
        self.assertEqual({"result": "error"}, self.run_evidence(**env))

    def test_registry_scans_still_record_their_source(self):
        self.write_report()
        self.assertEqual("registry", json.loads(self.run_evidence()["policy"])["source"])
