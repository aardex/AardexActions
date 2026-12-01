"""Write an EN-45 publication receipt and verify it through GitHub Actions."""

import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

from registry import COMMIT, DIGEST, manifest_data, require, sha256

SCHEMA = "aardex.oci-publication/v1"
PUBLISHER = "aardex/AardexActions/.github/workflows/oci-publish.yml"
UPLOAD = "Retain the qualified publication receipt"
FINALIZE = "Finalize qualified publication"
LOCATOR = r"([1-9][0-9]{0,19})/([1-9][0-9]{0,9})/([1-9][0-9]{0,19})"
WORKFLOW = r"\.github/workflows/[a-zA-Z0-9_.-]+\.ya?ml"


def digest(value):
    return value if value.startswith("sha256:") else "sha256:" + value


def artifact_name(kind, attempt, repository):
    return f"oci-{kind}-{attempt}-{sha256(repository.encode()).split(':')[1]}"


def verify_policy(scan, runtime_ref):
    require(scan.get("scanner") == "trivy" and scan.get("scanner_version") == "v0.70.0"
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

    def get(self, path, pages=False):
        command = ["gh", "api", f"{self.base}/{path}"]
        if path.endswith(("/logs", "/zip")):
            # Raw bytes are captured for validation and never printed to the runner.
            command.append("--allow-escape-sequences")
        if pages:
            command.extend(["--paginate", "--slurp"])
        return subprocess.run(command, capture_output=True, check=True, timeout=30).stdout

    def json(self, path, pages=False):
        return json.loads(self.get(path, pages))


def check_artifact(meta, artifact_id, name, run_id, repository_id, head_sha):
    run = meta.get("workflow_run") or {}
    require(meta.get("id") == artifact_id and meta.get("expired") is False
            and meta.get("name") == name and re.fullmatch(DIGEST, meta.get("digest") or "")
            and run.get("id") == run_id and run.get("head_sha") == head_sha
            and run.get("repository_id") == repository_id and run.get("head_repository_id") == repository_id,
            "The GitHub artifact does not belong to this publication.")


def verify_upload(api, attempt_path, run_id, attempt, artifact_id, artifact_digest, head_sha, publisher_sha):
    jobs = [job for page in api.json(attempt_path + "/jobs?per_page=100", pages=True)
            for job in page["jobs"]]
    eligible = []
    for job in jobs:
        steps = {step["name"]: step["conclusion"] for step in (job.get("steps") or [])}
        if (job.get("run_id") == run_id and job.get("run_attempt") == attempt
                and job.get("head_sha") == head_sha and job.get("conclusion") == "success"
                and steps.get(UPLOAD) == steps.get(FINALIZE) == "success"):
            eligible.append(job["id"])
    marker = f"EN45_RECEIPT_ARTIFACT {artifact_id} {artifact_digest}".encode()
    for job_id in eligible:
        for retry in range(3):
            try:
                logs = api.get(f"jobs/{job_id}/logs")
                break
            except subprocess.CalledProcessError:
                if retry == 2:
                    raise
                time.sleep(2)
        # The runner writes its native reusable-workflow identity before any step
        # can log. A different job in the caller run can upload its own artifact.
        lines = [match[1] for line in logs.splitlines()
                 if (match := re.match(rb"^\d{4}-\d\d-\d\dT[^ ]+ (.*)$", line))]
        setup = []
        for line in lines:
            if line.startswith((b"Complete job name: ", b"##[group]Run ")):
                break
            setup.append(line)
        else:
            continue
        if not line.startswith(b"Complete job name: "):
            continue
        callee = next((line for line in setup if line.startswith(b"Uses: ")), b"")
        expected = f"Uses: {PUBLISHER}@{publisher_sha}".encode()
        if callee not in {expected, expected + f" ({publisher_sha})".encode()}:
            continue
        markers = [line for line in lines if line.startswith(b"EN45_RECEIPT_ARTIFACT ")]
        if markers == [marker]:
            return
    raise ValueError("No successful EN-45 publisher job bound this receipt artifact.")


def verify(api, env, image):
    parsed = re.fullmatch(LOCATOR, env["RECEIPT_LOCATOR"])
    workflow = env["EXPECTED_WORKFLOW"]
    require(parsed and re.fullmatch(WORKFLOW, workflow)
            and re.fullmatch(COMMIT, env["PUBLISHER_SHA"]),
            "Strict promotion requires a valid receipt and reviewed publication workflow.")
    run_id, attempt, artifact_id = map(int, parsed.groups())
    repository = env["GITHUB_REPOSITORY"]
    repository_id = int(env["GITHUB_REPOSITORY_ID"])
    head_sha = image["revision"]
    attempt_path = f"runs/{run_id}/attempts/{attempt}"
    run = api.json(attempt_path)
    require(run.get("id") == run_id and run.get("run_attempt") == attempt
            and run.get("path") == workflow and run.get("head_sha") == head_sha
            and run.get("head_branch") == env["DEFAULT_BRANCH"]
            and run.get("event") in {"push", "workflow_dispatch"}
            and run.get("repository", {}).get("id") == repository_id
            and run.get("head_repository", {}).get("id") == repository_id,
            "Receipt run is not the expected protected-branch publication.")
    if run_id == int(env["GITHUB_RUN_ID"]):
        require(attempt <= int(env["GITHUB_RUN_ATTEMPT"]), "Receipt refers to a future run attempt.")
    else:
        require(run.get("status") == "completed" and run.get("conclusion") == "success",
                "The separate publication run or attempt did not succeed.")
    expected_ref = PUBLISHER + "@" + env["PUBLISHER_SHA"]
    require(any(item.get("sha") == env["PUBLISHER_SHA"] and item.get("path") == expected_ref
                for item in (run.get("referenced_workflows") or [])),
            "Receipt run did not use the approved immutable EN-45 publisher.")

    image_ref = env["IMAGE_REF"]
    image_repository = image_ref.split("/", 1)[1].split("@", 1)[0]
    meta = api.json(f"artifacts/{artifact_id}")
    check_artifact(meta, artifact_id, artifact_name("receipt", attempt, image_repository),
                   run_id, repository_id, head_sha)
    verify_upload(api, attempt_path, run_id, attempt, artifact_id, meta["digest"], head_sha, env["PUBLISHER_SHA"])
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
    require(receipt.get("schema") == SCHEMA and receipt.get("image_ref") == image_ref
            and receipt.get("image") == image and receipt.get("lock_verified") is True,
            "Publication receipt does not match the inspected artifact.")
    require(receipt.get("producer") == {
        "repository": repository, "workflow": workflow, "workflow_sha": env["PUBLISHER_SHA"],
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


def write_outputs(image_ref, raw, locator):
    image = json.loads(raw)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print("image-ref=" + image_ref, file=output)
        print("digest=" + image["digest"], file=output)
        print("runtime-digest=" + image["runtime_digest"], file=output)
        print("publication-receipt=" + locator, file=output)
        print("manifest-data=" + json.dumps(manifest_data(image, image_ref), separators=(",", ":")), file=output)


def main():
    if sys.argv[1:] == ["create"]:
        create()
    elif sys.argv[1:] == ["verify"]:
        verify(GitHub(os.environ["GITHUB_REPOSITORY"]), os.environ, json.loads(os.environ["INSPECTION"]))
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
