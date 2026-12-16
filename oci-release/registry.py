"""Resolve a single ACA runtime and its BuildKit evidence from an immutable ACR root."""

import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile

DIGEST = r"sha256:[0-9a-f]{64}"
COMMIT = r"[0-9a-f]{40}"
REGISTRY = r"[a-z0-9]+\.azurecr\.io"
TAG = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}"
REPOSITORY = r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
MANIFESTS = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
INDEXES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
SPDX = "https://spdx.dev/Document"
SLSA = "https://slsa.dev/provenance/v1"
BUILDKIT = "buildkit_metadata"
BUILD_TYPE = "https://github.com/moby/buildkit/blob/master/docs/attestations/slsa-definitions.md"
ATTESTATION = "application/vnd.docker.attestation.manifest.v1+json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def azure(*args):
    return json.loads(subprocess.run(
        ["az", "acr", "repository", *args, "--only-show-errors", "--output", "json"],
        check=True, stdout=subprocess.PIPE,
    ).stdout)


# Crane's public release assets. Install once per job without changing Docker auth.
CRANE_VERSION = "v0.22.1"
CRANE_CHECKSUMS = {
    ("Linux", "x86_64"): "0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0",
    ("Linux", "arm64"): "898c0cff975f898a33e8c4580bdafb0e7c02c7faa33374e946762f97c4ab7110",
    ("Darwin", "x86_64"): "6fedd06a648c11335f0e8b9547e4783002c30e9336047fec292942cd518bb799",
    ("Darwin", "arm64"): "2231fc8df8806d20d680ff1225db44e095a55dd6ac1ae8eced4faf4b278b78fb",
}
CRANE = Path(__file__).with_name("crane")
# ORAS copies an OCI image layout to the registry as the exact same graph: root digest and attestations are kept.
ORAS_VERSION = "1.4.0"
ORAS_CHECKSUMS = {
    ("Linux", "x86_64"): "d8e1dce2fd8ce996f1d901845b688eb0cf505a6082897606f053825bb47935d1",
    ("Linux", "arm64"): "0791fc200831563e498638d30e8ee8aac20ad1da2610760120fe3f770e12a8a4",
    ("Darwin", "x86_64"): "17d5c1b435023fe86c3a36bfbf048ac352c61484350c5250ce31131f104a2802",
    ("Darwin", "arm64"): "0a7f499bb28793a97bd0939de8654607e753ff6082fd72697a700868b9cdab53",
}
ORAS = Path(__file__).with_name("oras")


def install(binary, url, checksums, member):
    system, arch = platform.system(), platform.machine().replace("aarch64", "arm64")
    checksum = checksums.get((system, arch))
    require(checksum, f"No supported {binary.name} binary for this runner.")
    archive = binary.with_suffix(".tar.gz")
    try:
        subprocess.run(["curl", "-fsSL", "--retry", "2", "--max-time", "60", url(system, arch), "-o", str(archive)],
                       check=True)
        require(sha256(archive.read_bytes()) == "sha256:" + checksum, f"{binary.name} release checksum mismatch.")
        with tarfile.open(archive, "r:gz") as payload:
            with payload.extractfile(member) as content:
                binary.write_bytes(content.read())
        binary.chmod(0o700)
    finally:
        archive.unlink(missing_ok=True)


def install_crane():
    install(CRANE, lambda system, arch: "https://github.com/google/go-containerregistry/releases/download/"
            f"{CRANE_VERSION}/go-containerregistry_{system}_{arch}.tar.gz", CRANE_CHECKSUMS, "crane")


def install_tools():
    install_crane()
    oras_arch = {"x86_64": "amd64", "arm64": "arm64"}
    install(ORAS, lambda system, arch: "https://github.com/oras-project/oras/releases/download/"
            f"v{ORAS_VERSION}/oras_{ORAS_VERSION}_{system.lower()}_{oras_arch[arch]}.tar.gz", ORAS_CHECKSUMS, "oras")


class Registry:
    def __init__(self, host, repository):
        self.repository = f"{host}/{repository}"
        self.base = f"https://{host}/v2/{repository}"

    def lookup(self, tag):
        result = subprocess.run([CRANE, "digest", f"{self.repository}:{tag}"],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            # Pinned Crane reports HEAD status, then the OCI error code from GET.
            # Generic 404s, access denials and unexpected error formats all hold.
            url = f"{self.base}/manifests/{tag}"
            lines = result.stderr.splitlines()
            missing_http = any(f"HEAD {url}: unexpected status code 404 Not Found" in line for line in lines)
            missing_oci = any(line.startswith((f"Error: GET {url}: MANIFEST_UNKNOWN:",
                                               f"Error: GET {url}: NAME_UNKNOWN:")) for line in lines)
            require(missing_http and missing_oci, "Crane could not confirm the tag is absent. Check registry access.")
            return ""
        digest = result.stdout.strip()
        require(re.fullmatch(DIGEST, digest), "Crane did not return a valid root digest.")
        return digest

    def get(self, kind, reference):
        require(isinstance(reference, str) and re.fullmatch(DIGEST, reference), "Invalid OCI descriptor digest.")
        command = {"manifests": "manifest", "blobs": "blob"}[kind]
        result = subprocess.run([CRANE, command, f"{self.repository}@{reference}"],
                                capture_output=True, timeout=60)
        require(result.returncode == 0, f"Crane could not read OCI {kind} by digest.")
        require(sha256(result.stdout) == reference, "OCI bytes do not match the requested digest.")
        return reference, json.loads(result.stdout)

    def descriptor(self, kind, item):
        return self.get(kind, item.get("digest"))[1]


class Layout(Registry):
    """Read the same OCI graph from a local image layout before publication."""

    def __init__(self, host, repository, directory, root):
        super().__init__(host, repository)
        self.directory = Path(directory)
        index = json.loads((self.directory / "index.json").read_bytes())
        manifests = index.get("manifests") or []
        require(len(manifests) == 1 and manifests[0].get("digest") == root,
                "The OCI layout does not contain exactly the built root.")

    def get(self, kind, reference):
        require(isinstance(reference, str) and re.fullmatch(DIGEST, reference), "Invalid OCI descriptor digest.")
        data = (self.directory / "blobs" / "sha256" / reference.removeprefix("sha256:")).read_bytes()
        require(sha256(data) == reference, "OCI layout bytes do not match the requested digest.")
        return reference, json.loads(data)


def source_url(value):
    if not isinstance(value, str):
        return ""
    if value.startswith("git@github.com:"):
        value = "https://github.com/" + value.removeprefix("git@github.com:")
    if value.startswith("ssh://git@github.com/"):
        value = "https://github.com/" + value.removeprefix("ssh://git@github.com/")
    return value.split("#", 1)[0].removesuffix(".git").lower()


def verify_provenance(predicate, source, revision):
    definition = predicate["buildDefinition"]
    require(definition.get("buildType") == BUILD_TYPE, "Provenance is not native BuildKit SLSA v1.")
    details = predicate["runDetails"]
    metadata = details.get("metadata", {}).get(BUILDKIT, {})
    require(not definition.get("internalParameters", {}).get("buildConfig")
            and not metadata.get("source") and not metadata.get("layers"),
            "BuildKit provenance includes full-mode metadata.")
    request = definition.get("externalParameters", {}).get("request") or {}
    require(not request.get("secrets") and not request.get("ssh")
            and not any(key.startswith(("build-arg:", "label:")) for key in (request.get("args") or {})),
            "BuildKit provenance includes secret or build argument details.")

    config = definition.get("externalParameters", {}).get("configSource") or {}
    if config.get("uri"):
        require(source_url(config["uri"]) == source_url(source)
                and config.get("digest", {}).get("sha1") == revision,
                "BuildKit Git context does not match the expected source.")
    else:
        vcs = metadata.get("vcs") or {}
        require(source_url(vcs.get("source")) == source_url(source) and vcs.get("revision") == revision,
                "BuildKit provenance VCS metadata does not match the expected source.")


def attestation_evidence(registry, descriptors, runtime, source, revision):
    evidence = {}
    for descriptor in descriptors:
        manifest = registry.descriptor("manifests", descriptor)
        require(manifest.get("schemaVersion") == 2 and manifest.get("mediaType") in MANIFESTS,
                "Invalid BuildKit attestation manifest.")
        annotation = descriptor.get("annotations", {})
        subject = manifest.get("subject")
        legacy = annotation.get("vnd.docker.reference.type") == "attestation-manifest"
        require(
            (legacy and annotation.get("vnd.docker.reference.digest") == runtime)
            or (not legacy and isinstance(subject, dict)
                and manifest.get("artifactType") == ATTESTATION),
            "Attestation descriptor is not bound to the runtime manifest.",
        )
        require(not subject or subject.get("digest") == runtime, "Invalid OCI attestation subject.")

        layers = manifest.get("layers", [])
        require(layers, "BuildKit attestation manifest has no layers.")
        for layer in layers:
            require(layer.get("mediaType") == "application/vnd.in-toto+json", "Invalid attestation layer.")
            statement = registry.descriptor("blobs", layer)
            kind = statement.get("predicateType")
            require(statement.get("_type") in {"https://in-toto.io/Statement/v0.1",
                                               "https://in-toto.io/Statement/v1"}
                    and any(item.get("digest", {}).get("sha256") == runtime.removeprefix("sha256:")
                            for item in statement.get("subject", [])),
                    "Attestation statement does not name the runtime manifest.")
            declared_kind = layer.get("annotations", {}).get("in-toto.io/predicate-type")
            require(not declared_kind or declared_kind == kind, "Attestation predicate type mismatch.")
            if kind not in {SPDX, SLSA}:
                continue
            require(kind not in evidence, "Duplicate required attestation predicate.")
            predicate = statement["predicate"]
            if kind == SPDX:
                require(isinstance(predicate.get("spdxVersion"), str)
                        and predicate["spdxVersion"].startswith("SPDX-"),
                        "Attestation does not contain an SPDX document.")
            else:
                verify_provenance(predicate, source, revision)
            evidence[kind] = layer["digest"]
    require(evidence.keys() == {SPDX, SLSA}, "Required SPDX and SLSA v1 attestations are missing.")
    return evidence


def inspect(registry, reference, source, expected_sha, strict=False):
    digest, manifest = registry.get("manifests", reference)
    root_media = manifest.get("mediaType")
    require(manifest.get("schemaVersion") == 2, "Unsupported OCI schema version.")
    runtime = digest
    attestations = []
    if root_media in INDEXES:
        executable = []
        for descriptor in manifest["manifests"]:
            require(descriptor.get("mediaType") in MANIFESTS, "Unsupported OCI index descriptor.")
            platform = descriptor.get("platform") or {}
            identity = (platform.get("os"), platform.get("architecture"))
            if identity == ("linux", "amd64"):
                require(descriptor.get("annotations", {}).get("vnd.docker.reference.type")
                        != "attestation-manifest", "Attestation masquerades as a runtime.")
                executable.append(descriptor)
            else:
                require(identity in {("unknown", "unknown"), (None, None)},
                        "Unsupported executable platform in OCI index.")
                attestations.append(descriptor)
        require(len(executable) == 1, "OCI index must contain exactly one linux/amd64 runtime.")
        runtime = executable[0]["digest"]
        manifest = registry.descriptor("manifests", executable[0])
    require(manifest.get("schemaVersion") == 2 and manifest.get("mediaType") in MANIFESTS,
            "Unsupported runnable OCI manifest.")
    config = registry.descriptor("blobs", manifest["config"])
    if strict or root_media in INDEXES:
        require(config.get("os") == "linux" and config.get("architecture") == "amd64",
                "The runtime configuration is not linux/amd64.")
    labels = config.get("config", {}).get("Labels") or {}
    revision = labels.get("org.opencontainers.image.revision", "")
    require(labels.get("org.opencontainers.image.source") == source
            and re.fullmatch(COMMIT, revision) and (not expected_sha or revision == expected_sha),
            "Runtime source repository or revision does not match.")
    evidence = attestation_evidence(registry, attestations, runtime, source, revision) if strict else {}

    return {"digest": digest, "runtime_digest": runtime, "source": source, "revision": revision,
            "attestations": {kind: registry.base + "/blobs/" + blob
                             for kind, blob in evidence.items()}}


def manifest_data(artifact, image_ref):
    sha = artifact["revision"]
    return {
        "artifacts": {"state": "available", "items": [{
            "type": "container", "reference": image_ref, "digest": artifact["digest"],
            "release_sha": sha, "verification": "declared",
        }]},
        **{section: {"state": "available", "items": [{
            "reference": artifact["attestations"][kind], "release_sha": sha, "verification": "declared",
        }]} for section, kind in (("sbom", SPDX), ("provenance", SLSA))
            if kind in artifact["attestations"]},
    }


def main(args):
    if args == ["install-crane"]:
        install_crane()
        return
    if args == ["install-tools"]:
        install_tools()
        return
    command, host, repository, reference, *options = args
    require(re.fullmatch(REGISTRY, host) and re.fullmatch(REPOSITORY, repository),
            "Invalid ACR repository.")
    if command == "verify-lock":
        require(re.fullmatch(DIGEST, reference), "Invalid lock digest.")
        if options:
            tag, = options
            require(re.fullmatch(TAG, tag), "Invalid tag for ACR lock readback.")
            target = f"{repository}:{tag}"
        else:
            target = f"{repository}@{reference}"
        properties = azure("show", "--name", host.split(".")[0], "--image", target)
        attributes = properties.get("changeableAttributes", {})
        require(properties.get("digest") == reference and attributes.get("readEnabled") is True
                and attributes.get("writeEnabled") is False and attributes.get("deleteEnabled") is False,
                "ACR did not confirm readable, immutable attributes for the expected root.")
        return
    if command == "inspect-layout":
        require(re.fullmatch(DIGEST, reference), "Invalid OCI root digest.")
        source, expected_sha, policy, directory = options
        print(json.dumps(inspect(Layout(host, repository, directory, reference), reference, source, expected_sha,
                                 policy == "strict"), separators=(",", ":")))
        return
    registry = Registry(host, repository)
    if command == "lookup":
        require(re.fullmatch(TAG, reference), "Invalid OCI tag.")
        print(registry.lookup(reference))
    elif command == "inspect":
        require(re.fullmatch(DIGEST, reference), "Invalid OCI root digest.")
        source, expected_sha, policy = options
        print(json.dumps(inspect(registry, reference, source, expected_sha, policy == "strict"),
                         separators=(",", ":")))
    else:
        raise ValueError("Invalid OCI inspection command.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except ValueError as error:
        # Keep malformed remote payloads out of workflow logs.
        print(f"::error::{error}" if type(error) is ValueError else "::error::Invalid OCI response.",
              file=sys.stderr)
        sys.exit(1)
    except (OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, tarfile.TarError):
        print("::error::Could not obtain or inspect the ACR artifact.", file=sys.stderr)
        sys.exit(1)
