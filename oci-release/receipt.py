"""Write an EN-45 publication receipt and verify it through GitHub Actions."""

import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

from registry import COMMIT, DIGEST, manifest_data, require, sha256

SCHEMA = "aardex.oci-publication/v1"
PUBLISHER_REPOSITORY = "aardex/AardexActions"
PUBLISHER = PUBLISHER_REPOSITORY + "/.github/workflows/oci-publish.yml"
LOCATOR = r"([1-9][0-9]{0,19})/([1-9][0-9]{0,9})/([1-9][0-9]{0,19})"
WORKFLOW = r"\.github/workflows/[a-zA-Z0-9_.-]+\.ya?ml"


def digest(value):
    return value if value.startswith("sha256:") else "sha256:" + value


def artifact_name(kind, attempt, repository):
    return f"oci-{kind}-{attempt}-{sha256(repository.encode()).split(':')[1]}"


def verify_policy(scan, runtime_ref):
    # A pre-publication scan of the local OCI layout counts only for the manifest digest that was then published:
    # image_ref must name the registry runtime digest read back after publication, whatever the scan source.
    require(scan.get("scanner") == "trivy" and scan.get("scanner_version") == "v0.70.0"
            and scan.get("source", "registry") in {"registry", "oci-layout"}
            and scan.get("image_ref") == runtime_ref
            and sorted(scan.get("severity", [])) == ["CRITICAL", "HIGH"]
            and scan.get("blocking") is True and scan.get("ignore_unfixed") is False
            and scan.get("config_digest") is None
            and (scan.get("ignore_digest") is None or re.fullmatch(DIGEST, scan["ignore_digest"]))
            and re.fullmatch(DIGEST, scan.get("report_digest", "")),
            "Publication scan did not meet the strict policy.")


def create():
    env = os.environ
    scan = json.loads(env["SCAN_POLICY"])
    image = json.loads(env["INSPECTION"])
    root = env["IMAGE_REF"]
    runtime_ref = root.rsplit("@", 1)[0] + "@" + image["runtime_digest"]
    verify_policy(scan, runtime_ref)
    require(env["LOCK_VERIFIED"] == "true" and env["SCAN_RESULT"] == "passed",
            "Strict publication did not pass scan and lock.")
    report_id = int(env["REPORT_ID"])
    report_digest = digest(env["REPORT_DIGEST"])
    require(report_id > 0 and re.fullmatch(DIGEST, report_digest), "Invalid retained scan report.")
    workflow = env["GITHUB_WORKFLOW_REF"].split("@", 1)[0].split("/", 2)[2]
    require(re.fullmatch(WORKFLOW, workflow) and re.fullmatch(COMMIT, env["PUBLISHER_SHA"]),
            "GitHub workflow identity is unavailable.")
    document = {
        "schema": SCHEMA, "image_ref": root, "image": image,
        "lock_verified": True,
        "scan": {**scan, "result": "passed", "artifact": {"id": report_id, "digest": report_digest}},
        "producer": {
            "repository": env["GITHUB_REPOSITORY"], "workflow": workflow,
            "workflow_sha": env["PUBLISHER_SHA"], "run_id": int(env["GITHUB_RUN_ID"]),
            "attempt": int(env["GITHUB_RUN_ATTEMPT"]), "head_sha": env["GITHUB_SHA"],
        },
    }
    Path(env["RECEIPT"]).write_text(json.dumps(document, separators=(",", ":")) + "\n", encoding="utf-8")


class GitHub:
    def __init__(self, repository):
        self.base = f"repos/{repository}/actions"

    def get(self, path):
        command = ["gh", "api", f"{self.base}/{path}"]
        if path.endswith("/zip"):
            # Capture the binary response without printing it to the runner.
            command.append("--allow-escape-sequences")
        return subprocess.run(command, capture_output=True, check=True, timeout=30).stdout

    def json(self, path):
        return json.loads(self.get(path))

    def is_ancestor(self, older, newer):
        # True when the older publisher commit is in the history of the promoter's own reviewed commit.
        command = ["gh", "api", f"repos/{PUBLISHER_REPOSITORY}/compare/{older}...{newer}", "--jq", ".status"]
        status = subprocess.run(command, capture_output=True, check=True, timeout=30, text=True).stdout.strip()
        return status in {"ahead", "identical"}


def check_artifact(meta, artifact_id, name, run_id, repository_id, head_sha):
    run = meta.get("workflow_run") or {}
    require(meta.get("id") == artifact_id and meta.get("expired") is False
            and meta.get("name") == name and re.fullmatch(DIGEST, meta.get("digest") or "")
            and run.get("id") == run_id and run.get("head_sha") == head_sha
            and run.get("repository_id") == repository_id and run.get("head_repository_id") == repository_id,
            "The GitHub artifact does not belong to this publication.")


def verify(api, env):
    parsed = re.fullmatch(LOCATOR, env["RECEIPT_LOCATOR"])
    require(parsed and re.fullmatch(COMMIT, env["PUBLISHER_SHA"]), "Invalid publication receipt locator or pin.")
    run_id, attempt, artifact_id = map(int, parsed.groups())
    same_run = run_id == int(env["GITHUB_RUN_ID"])
    current_workflow = env["GITHUB_WORKFLOW_REF"].split("@", 1)[0].split("/", 2)[2]
    workflow = current_workflow if same_run else env["EXPECTED_WORKFLOW"]
    require(re.fullmatch(WORKFLOW, workflow), "Set the reviewed stage workflow path for separate-stage promotion.")
    repository = env["GITHUB_REPOSITORY"]
    repository_id = int(env["GITHUB_REPOSITORY_ID"])
    attempt_path = f"runs/{run_id}/attempts/{attempt}"
    run = api.json(attempt_path)
    head_sha = run.get("head_sha", "")
    require(run.get("id") == run_id and run.get("run_attempt") == attempt
            and run.get("path") == workflow and re.fullmatch(COMMIT, head_sha)
            and (not env["EXPECTED_SHA"] or head_sha == env["EXPECTED_SHA"])
            and run.get("head_branch") == env["DEFAULT_BRANCH"]
            and run.get("event") in {"push", "workflow_dispatch"}
            and run.get("repository", {}).get("id") == repository_id
            and run.get("head_repository", {}).get("id") == repository_id,
            "Receipt run is not the expected protected-branch publication.")
    if same_run:
        require(attempt <= int(env["GITHUB_RUN_ATTEMPT"]), "Receipt refers to a future run attempt.")
    else:
        require(run.get("status") == "completed" and run.get("conclusion") == "success",
                "The separate publication run or attempt did not succeed.")
    # Build once: a digest published by an earlier immutable publisher pin stays promotable after the promoter's pin
    # moves forward, provided that publisher commit is in the promoter's own reviewed AardexActions history.
    publishers = [item.get("sha") for item in (run.get("referenced_workflows") or [])
                  if re.fullmatch(COMMIT, item.get("sha") or "") and item.get("path") == PUBLISHER + "@" + item["sha"]]
    require(len(publishers) == 1 and (publishers[0] == env["PUBLISHER_SHA"]
                                      or api.is_ancestor(publishers[0], env["PUBLISHER_SHA"])),
            "Receipt run did not use the approved immutable EN-45 publisher.")
    publisher_sha = publishers[0]

    image_ref = env["IMAGE_REF"]
    image_repository = image_ref.split("/", 1)[1].split("@", 1)[0]
    meta = api.json(f"artifacts/{artifact_id}")
    check_artifact(meta, artifact_id, artifact_name("receipt", attempt, image_repository),
                   run_id, repository_id, head_sha)
    require(0 < meta.get("size_in_bytes", 0) <= 64 * 1024, "Publication receipt archive is too large.")
    archive = api.get(f"artifacts/{artifact_id}/zip")
    require(len(archive) == meta["size_in_bytes"] and sha256(archive) == meta["digest"],
            "Publication receipt download does not match GitHub's artifact identity.")
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        entries = zipped.infolist()
        require(len(entries) == 1 and entries[0].filename == "publication-receipt.json"
                and 0 < entries[0].file_size <= 16 * 1024,
                "Invalid publication receipt contents.")
        receipt = json.loads(zipped.read(entries[0]))
    image = receipt["image"]
    require(receipt.get("schema") == SCHEMA and receipt.get("image_ref") == image_ref
            and receipt.get("lock_verified") is True and image.get("digest") == image_ref.rsplit("@", 1)[1]
            and image.get("source") == env["EXPECTED_SOURCE"] and image.get("revision") == head_sha
            and re.fullmatch(DIGEST, image.get("runtime_digest", "")),
            "Publication receipt does not match the requested root and source.")
    require(receipt.get("producer") == {
        "repository": repository, "workflow": workflow, "workflow_sha": publisher_sha,
        "run_id": run_id, "attempt": attempt, "head_sha": head_sha,
    }, "Publication receipt producer does not match GitHub's run identity.")
    scan = receipt.get("scan", {})
    verify_policy(scan, image_ref.rsplit("@", 1)[0] + "@" + image["runtime_digest"])
    require(scan.get("result") == "passed", "Publication scan did not pass.")
    report = scan["artifact"]
    report_id = report["id"]
    require(type(report_id) is int and report_id > 0, "Invalid scan artifact ID.")
    report_meta = api.json(f"artifacts/{report_id}")
    check_artifact(report_meta, report_id, artifact_name("scan", attempt, image_repository),
                   run_id, repository_id, head_sha)
    require(report_meta["digest"] == report["digest"], "Retained SARIF artifact has changed.")
    return image


def write_outputs(image_ref, raw, locator):
    image = json.loads(raw)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print("image-ref=" + image_ref, file=output)
        print("digest=" + image["digest"], file=output)
        print("publication-receipt=" + locator, file=output)
        print("manifest-data=" + json.dumps(manifest_data(image, image_ref), separators=(",", ":")), file=output)


def main():
    if sys.argv[1:] == ["create"]:
        create()
    elif sys.argv[1:] == ["verify"]:
        print(json.dumps(verify(GitHub(os.environ["GITHUB_REPOSITORY"]), os.environ), separators=(",", ":")))
    elif sys.argv[1:2] == ["outputs"]:
        write_outputs(*sys.argv[2:])
    else:
        raise ValueError("Invalid publication receipt command.")


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        print(f"::error::{error}" if type(error) is ValueError else "::error::Invalid publication evidence.",
              file=sys.stderr)
        sys.exit(1)
    except (OSError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, subprocess.SubprocessError):
        print("::error::Could not obtain or verify GitHub publication evidence.", file=sys.stderr)
        sys.exit(1)
