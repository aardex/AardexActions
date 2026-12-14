"""Check image exceptions and record the result of the native Trivy scan."""

from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sarif_summary import read_runs


def digest(path):
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def validate_ignore(value):
    # The upstream action splits this argument. Keep it a single, literal YAML path.
    path = Path(value)
    if (not re.fullmatch(r"[.A-Za-z0-9_][A-Za-z0-9_./-]*\.ya?ml", value)
            or ".." in path.parts or not path.resolve(strict=True).is_relative_to(Path.cwd())):
        raise ValueError("Use one source-relative Trivy ignore YAML filename without separators or globs.")

    data = json.loads(subprocess.run(["yq", "-o=json", ".", value],
                                    capture_output=True, check=True, timeout=15).stdout)
    if not isinstance(data, dict) or set(data) - {"vulnerabilities", "misconfigurations", "secrets"} or any(
        data.get(section, []) != [] for section in ("misconfigurations", "secrets")
    ):
        raise ValueError("Image exceptions must be in the Trivy vulnerabilities list.")
    entries = data.get("vulnerabilities", [])
    if not isinstance(entries, list):
        raise ValueError("Trivy vulnerabilities must be a YAML list.")
    for item in entries:
        if (set(item) != {"id", "paths", "statement", "expired_at"}
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", item["id"])
                or not isinstance(item["paths"], list) or not item["paths"]
                or any(not name.strip() or re.search(r"[*?\[\]{}]", name) for name in item["paths"])
                or not item["statement"].strip()
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", item["expired_at"])):
            raise ValueError("Image exceptions need an ID, literal paths, review statement and expiry.")
        date.fromisoformat(item["expired_at"])  # Trivy applies the expiry itself.


def classify(report, outcome, image_ref):
    if outcome != "success":
        return "error"
    try:
        runs = read_runs(report)
        if not runs:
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
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "error"


def main():
    if len(sys.argv) == 2:
        try:
            validate_ignore(sys.argv[1])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            sys.exit("Image exceptions require one source-relative YAML file with scoped, reviewed, expiring vulnerabilities.")
        return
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
