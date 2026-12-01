"""Registry and Actions fixtures for EN-45. No registry, Azure or GitHub access."""

import copy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import receipt
import registry

SOURCE = "https://github.com/aardex/fixture"
SHA = "a" * 40
WORKFLOW_SHA = "b" * 40
REPOSITORY = "example/service"
HOST = "fixture.azurecr.io"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
INDEX = "application/vnd.oci.image.index.v1+json"


class Store:
    base = f"https://{HOST}/v2/{REPOSITORY}"

    def __init__(self):
        self.items = {}

    def add(self, document, media=None):
        data = json.dumps(document, sort_keys=True).encode()
        digest = registry.sha256(data)
        self.items[digest] = document
        descriptor = {"digest": digest, "size": len(data)}
        if media:
            descriptor["mediaType"] = media
        return descriptor

    def get(self, kind, digest):
        return digest, self.items[digest]

    descriptor = registry.Registry.descriptor


def artifact(attested=True, wrong_subject=False, revision=SHA, provenance_sha=SHA,
             runtime_platform="amd64", extra_platform=False, full_mode=False):
    store = Store()
    config = store.add({"os": "linux", "architecture": runtime_platform, "config": {"Labels": {
        "org.opencontainers.image.source": SOURCE,
        "org.opencontainers.image.revision": revision,
    }}})
    runtime = store.add({"schemaVersion": 2, "mediaType": MANIFEST, "config": config, "layers": []}, MANIFEST)
    if not attested:
        return store, runtime["digest"], runtime["digest"]
    platform = {**runtime, "platform": {"os": "linux", "architecture": "amd64"}}
    subject = [{"digest": {"sha256": "f" * 64 if wrong_subject else runtime["digest"][7:]}}]
    build = {
        "buildType": registry.BUILD_TYPE,
        "externalParameters": {"configSource": {"path": "Dockerfile"},
                               "request": {"args": {"target": "final"}}},
        "internalParameters": {"builderPlatform": "linux/amd64"},
    }
    if full_mode:
        build["internalParameters"]["buildConfig"] = {"llbDefinition": []}
    provenance = {"buildDefinition": build, "runDetails": {"metadata": {
        registry.BUILDKIT: {"vcs": {"source": SOURCE + ".git", "revision": provenance_sha}},
    }}}
    layers = [
        store.add({"_type": "https://in-toto.io/Statement/v0.1", "predicateType": kind,
                   "subject": subject, "predicate": predicate}, "application/vnd.in-toto+json")
        for kind, predicate in [(registry.SPDX, {"spdxVersion": "SPDX-2.3"}), (registry.SLSA, provenance)]
    ]
    attestation = store.add({"schemaVersion": 2, "mediaType": MANIFEST, "layers": layers}, MANIFEST)
    attestation.update(platform={"os": "unknown", "architecture": "unknown"}, annotations={
        "vnd.docker.reference.type": "attestation-manifest",
        "vnd.docker.reference.digest": runtime["digest"],
    })
    members = [platform, attestation] + ([platform] if extra_platform else [])
    root = store.add({"schemaVersion": 2, "mediaType": INDEX, "manifests": members})
    return store, root["digest"], runtime["digest"]


class OCIInspection(unittest.TestCase):
    def test_existing_single_manifest_keeps_the_same_identity(self):
        store, root, runtime = artifact(attested=False)
        image = registry.inspect(store, root, SOURCE, SHA)
        self.assertEqual(root, runtime)
        self.assertEqual(root, image["runtime_digest"])
        self.assertEqual({}, image["attestations"])
        with self.assertRaisesRegex(ValueError, "attestations are missing"):
            registry.inspect(store, root, SOURCE, SHA, strict=True)

    def test_index_preserves_root_and_binds_both_attestations(self):
        store, root, runtime = artifact()
        image = registry.inspect(store, root, SOURCE, SHA, strict=True)
        self.assertEqual(root, image["digest"])
        self.assertEqual(runtime, image["runtime_digest"])
        self.assertNotEqual(root, runtime)
        for kind in (registry.SPDX, registry.SLSA):
            self.assertRegex(image["attestations"][kind], store.base + "/blobs/" + registry.DIGEST)

    def test_rejects_mismatched_runtime_and_evidence(self):
        cases = [
            ({"wrong_subject": True}, "does not name"),
            ({"revision": "c" * 40}, "revision does not match"),
            ({"provenance_sha": "c" * 40}, "VCS metadata does not match"),
            ({"runtime_platform": "arm64"}, "configuration is not linux/amd64"),
            ({"extra_platform": True}, "exactly one"),
            ({"full_mode": True}, "full-mode"),
        ]
        for options, error in cases:
            with self.subTest(options=options):
                store, root, _ = artifact(**options)
                with self.assertRaisesRegex(ValueError, error):
                    registry.inspect(store, root, SOURCE, SHA, strict=True)
        store, root, _ = artifact()
        with self.assertRaisesRegex(ValueError, "repository or revision"):
            registry.inspect(store, root, SOURCE + "-other", SHA, strict=True)

    def test_only_confirmed_missing_tag_can_trigger_a_build(self):
        client = object.__new__(registry.Registry)
        client.base, client.token = Store.base, "synthetic-token"
        cases = [(404, "MANIFEST_UNKNOWN", True), (404, "NAME_UNKNOWN", True),
                 (404, "DENIED", False), (401, "UNAUTHORIZED", False), (500, "UNKNOWN", False)]
        for status, code, missing in cases:
            with self.subTest(status=status, code=code):
                error = HTTPError(Store.base, status, "", {}, io.BytesIO(
                    json.dumps({"errors": [{"code": code}]}).encode()))
                with patch("urllib.request.urlopen", side_effect=error):
                    if missing:
                        self.assertIsNone(client.get("manifests", "fixture", allow_missing=True))
                    else:
                        with self.assertRaises(ValueError):
                            client.get("manifests", "fixture", allow_missing=True)
        with patch("urllib.request.urlopen", side_effect=URLError("synthetic connection failure")):
            with self.assertRaises(URLError):
                client.get("manifests", "fixture", allow_missing=True)


class GitHubFixture:
    def __init__(self, data):
        self.data = data

    def get(self, path, pages=False):
        return self.data[path]

    def json(self, path, pages=False):
        return self.data[path]


class PublicationReceipt(unittest.TestCase):
    def fixture(self):
        store, root, runtime = artifact()
        image = registry.inspect(store, root, SOURCE, SHA, strict=True)
        ref = f"{HOST}/{REPOSITORY}@{root}"
        env = {
            "RECEIPT_LOCATOR": "8/1/11", "EXPECTED_WORKFLOW": ".github/workflows/image-stage.yml",
            "PUBLISHER_SHA": WORKFLOW_SHA, "GITHUB_REPOSITORY": "aardex/fixture",
            "GITHUB_REPOSITORY_ID": "7", "DEFAULT_BRANCH": "main", "IMAGE_REF": ref,
            "GITHUB_RUN_ID": "9", "GITHUB_RUN_ATTEMPT": "1",
        }
        run = {
            "id": 8, "run_attempt": 1, "path": env["EXPECTED_WORKFLOW"], "head_sha": SHA,
            "head_branch": "main", "event": "workflow_dispatch", "repository": {"id": 7},
            "head_repository": {"id": 7}, "status": "completed", "conclusion": "success",
            "referenced_workflows": [{"path": f"{receipt.PUBLISHER}@{WORKFLOW_SHA}", "sha": WORKFLOW_SHA}],
        }
        producer = {"repository": "aardex/fixture", "workflow": env["EXPECTED_WORKFLOW"],
                    "workflow_sha": WORKFLOW_SHA, "run_id": 8, "attempt": 1, "head_sha": SHA}
        report_digest = "sha256:" + "d" * 64
        evidence = {
            "schema": receipt.SCHEMA, "image_ref": ref, "image": image,
            "lock_verified": True, "producer": producer, "scan": {
                "image_ref": ref.rsplit("@", 1)[0] + "@" + runtime, "scanner": "trivy", "scanner_version": "v0.70.0",
                "severity": ["HIGH", "CRITICAL"], "blocking": True, "ignore_unfixed": False,
                "config_digest": None, "ignore_digest": None, "report_digest": "sha256:" + "e" * 64,
                "result": "passed", "artifact": {"id": 12, "digest": report_digest},
            },
        }
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w") as archive:
            archive.writestr("publication-receipt.json", json.dumps(evidence))
        archive = memory.getvalue()
        artifact_digest = registry.sha256(archive)
        owner = {"id": 8, "head_sha": SHA, "repository_id": 7, "head_repository_id": 7}
        data = {
            "runs/8/attempts/1": run,
            "runs/8/attempts/1/jobs?per_page=100": [{"jobs": [{
                "id": 99, "run_id": 8, "run_attempt": 1, "head_sha": SHA, "conclusion": "success",
                "steps": [{"name": step, "conclusion": "success"} for step in (receipt.UPLOAD, receipt.FINALIZE)],
            }]}],
            "jobs/99/logs": (
                f"2026-12-01T10:00:00Z Uses: {receipt.PUBLISHER}@{WORKFLOW_SHA} ({WORKFLOW_SHA})\n"
                "2026-12-01T10:00:00Z Complete job name: publish / publish\n"
                f"2026-12-01T10:01:00Z EN45_RECEIPT_ARTIFACT 11 {artifact_digest}\n"
            ).encode(),
            "artifacts/11": {"id": 11, "name": receipt.artifact_name("receipt", 1, REPOSITORY),
                             "expired": False, "digest": artifact_digest,
                             "workflow_run": owner, "size_in_bytes": len(archive)},
            "artifacts/11/zip": archive,
            "artifacts/12": {"id": 12, "name": receipt.artifact_name("scan", 1, REPOSITORY),
                             "expired": False, "digest": report_digest, "workflow_run": owner},
        }
        return env, image, data

    def test_separate_stage_and_same_run_use_the_same_receipt(self):
        env, image, data = self.fixture()
        receipt.verify(GitHubFixture(data), env, image)
        data["runs/8/attempts/1"].update(status="in_progress", conclusion=None)
        with self.assertRaisesRegex(ValueError, "did not succeed"):
            receipt.verify(GitHubFixture(data), env, image)
        receipt.verify(GitHubFixture(data), {**env, "GITHUB_RUN_ID": "8"}, image)
        data["runs/8/attempts/1"].update(status="completed", conclusion="failure")
        receipt.verify(GitHubFixture(data), {**env, "GITHUB_RUN_ID": "8", "GITHUB_RUN_ATTEMPT": "2"}, image)

    def test_rejects_unqualified_spoofed_or_unavailable_receipts(self):
        env, image, data = self.fixture()
        for key, update, error in [
            ("runs/8/attempts/1", {"referenced_workflows": []}, "approved immutable"),
            ("runs/8/attempts/1", {"path": ".github/workflows/untrusted.yml"}, "protected-branch"),
            ("artifacts/11", {"expired": True}, "does not belong"),
            ("artifacts/12", {"digest": "sha256:" + "f" * 64}, "has changed"),
        ]:
            with self.subTest(key=key, update=update):
                bad = copy.deepcopy(data)
                bad[key].update(update)
                with self.assertRaisesRegex(ValueError, error):
                    receipt.verify(GitHubFixture(bad), env, image)
        with self.assertRaisesRegex(ValueError, "valid receipt"):
            receipt.verify(GitHubFixture(data), {**env, "RECEIPT_LOCATOR": ""}, image)
        spoof = b"2026-12-01T10:00:00Z ##[group]Run fake step\n" + data["jobs/99/logs"]
        data["jobs/99/logs"] = spoof
        with self.assertRaisesRegex(ValueError, "No successful EN-45"):
            receipt.verify(GitHubFixture(data), env, image)

    def test_verifies_the_scan_policy_instead_of_trusting_a_boolean(self):
        env, image, data = self.fixture()
        with zipfile.ZipFile(io.BytesIO(data["artifacts/11/zip"])) as archive:
            evidence = json.loads(archive.read("publication-receipt.json"))
        scan = evidence["scan"]
        for mutation in [{"ignore_unfixed": True}, {"blocking": False}, {"severity": ["CRITICAL"]},
                         {"image_ref": env["IMAGE_REF"]}, {"config_digest": "sha256:" + "a" * 64}]:
            with self.subTest(mutation=mutation):
                with self.assertRaisesRegex(ValueError, "strict policy"):
                    receipt.verify_policy({**scan, **mutation}, scan["image_ref"])
