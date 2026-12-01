"""Classify a completed Trivy image scan and identify the exact retained report."""

import hashlib
import json
import os
from pathlib import Path


def digest(path):
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def classify(report, outcome, image_ref):
    if outcome != "success":
        return "error"
    try:
        sarif = json.loads(report.read_bytes())
        runs = sarif["runs"]
        if sarif["version"] != "2.1.0" or not isinstance(runs, list) or not runs:
            return "error"
        expected_digest = image_ref.rsplit("@", 1)[1]
        for run in runs:
            properties = run["properties"]
            if (properties["imageName"] != image_ref
                    or not any(ref.rsplit("@", 1)[-1] == expected_digest
                               for ref in properties["repoDigests"])):
                return "error"
        results = [run["results"] for run in runs]
        if not all(
            isinstance(items, list) and all(isinstance(item, dict) for item in items)
            for items in results
        ):
            return "error"
        return "findings" if any(results) else "passed"
    except (OSError, ValueError, KeyError, TypeError):
        return "error"


def main():
    report = Path(os.environ["REPORT"])
    result = classify(report, os.environ["SCAN_OUTCOME"], os.environ["IMAGE_REF"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"result={result}", file=output)
        if result == "error":
            return

        policy = {
            "image_ref": os.environ["IMAGE_REF"],
            "scanner": "trivy",
            "scanner_version": "v0.70.0",
            "severity": os.environ["SEVERITY"].split(","),
            "ignore_unfixed": os.environ["IGNORE_UNFIXED"] == "true",
            "blocking": os.environ["EXIT_CODE"] == "1",
            "config_digest": digest(Path(os.environ["CONFIG"])) if os.environ["CONFIG_EXPLICIT"] == "true" else None,
            "ignore_digest": digest(Path(os.environ["IGNORE"])) if os.environ["IGNORE_EXPLICIT"] == "true" else None,
            "report_digest": digest(report),
        }
        print("policy=" + json.dumps(policy, separators=(",", ":")), file=output)
        print(f"report={report}", file=output)


if __name__ == "__main__":
    main()
