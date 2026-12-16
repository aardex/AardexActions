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


MANIFESTS = {"application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"}


def prepare_layout(layout, image_ref, directory):
    """Expose only the image-ref manifest of a local OCI layout to Trivy and return its config digest."""
    expected = image_ref.rsplit("@", 1)[1]
    blobs = Path(layout).resolve(strict=True) / "blobs"
    data = (blobs / "sha256" / expected.removeprefix("sha256:")).read_bytes()
    if digest_bytes(data) != expected:
        raise ValueError("The OCI layout manifest does not match image-ref.")
    manifest = json.loads(data)
    media_type = manifest.get("mediaType")
    config = manifest.get("config", {}).get("digest", "")
    if media_type not in MANIFESTS or not re.fullmatch(r"sha256:[0-9a-f]{64}", config):
        raise ValueError("image-ref must name a runnable manifest in the OCI layout.")
    scan = Path(directory)
    (scan / "blobs").symlink_to(blobs, target_is_directory=True)
    (scan / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}', encoding="utf-8")
    index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
             "manifests": [{"mediaType": media_type, "digest": expected, "size": len(data)}]}
    (scan / "index.json").write_text(json.dumps(index), encoding="utf-8")
    return config


def digest_bytes(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def bound(properties, image_ref, layout_input, layout_config):
    if layout_input:
        # Trivy names a local layout by path and identifies it by the config of the only manifest it was given.
        return properties["imageName"] == layout_input and properties["imageID"] == layout_config
    expected_digest = image_ref.rsplit("@", 1)[1]
    return (properties["imageName"] == image_ref
            and any(ref.rsplit("@", 1)[-1] == expected_digest for ref in properties["repoDigests"]))


def classify(report, outcome, image_ref, layout_input="", layout_config=""):
    if outcome != "success":
        return "error"
    try:
        runs = read_runs(report)
        if not runs:
            return "error"
        for run in runs:
            if not bound(run["properties"], image_ref, layout_input, layout_config):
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
    if sys.argv[1:2] == ["layout"]:
        try:
            print(prepare_layout(*sys.argv[2:]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            sys.exit("image-layout must contain the exact image-ref manifest.")
        return
    if len(sys.argv) == 2:
        try:
            validate_ignore(sys.argv[1])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            sys.exit("Image exceptions require one source-relative YAML file with scoped, reviewed, expiring vulnerabilities.")
        return
    report = Path(os.environ["REPORT"])
    layout_input = os.environ.get("LAYOUT_INPUT", "")
    result = classify(report, os.environ["SCAN_OUTCOME"], os.environ["IMAGE_REF"],
                      layout_input, os.environ.get("LAYOUT_CONFIG", ""))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"result={result}", file=output)
        if result == "error":
            return

        policy = {
            "image_ref": os.environ["IMAGE_REF"],
            "source": "oci-layout" if layout_input else "registry",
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
