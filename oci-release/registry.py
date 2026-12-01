"""Resolve a single ACA runtime and its BuildKit evidence from an immutable ACR root."""

import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

DIGEST = r"sha256:[0-9a-f]{64}"
COMMIT = r"[0-9a-f]{40}"
REGISTRY = r"[a-z0-9]+\.azurecr\.io"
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


class Registry:
    def __init__(self, host, repository):
        require(re.fullmatch(REGISTRY, host) and re.fullmatch(REPOSITORY, repository),
                "Invalid ACR repository.")
        self.base = f"https://{host}/v2/{repository}"
        refresh = json.loads(subprocess.run(
            ["az", "acr", "login", "--name", host.split(".")[0], "--expose-token",
             "--only-show-errors", "--output", "json"],
            check=True, stdout=subprocess.PIPE,
        ).stdout)["accessToken"]
        form = urllib.parse.urlencode({
            "grant_type": "refresh_token", "service": host,
            "scope": f"repository:{repository}:pull", "refresh_token": refresh,
        }).encode()
        with urllib.request.urlopen(f"https://{host}/oauth2/token", data=form, timeout=30) as response:
            self.token = json.load(response)["access_token"]

    def get(self, kind, reference, allow_missing=False):
        request = urllib.request.Request(f"{self.base}/{kind}/{reference}")
        request.add_unredirected_header("Authorization", "Bearer " + self.token)
        if kind == "manifests":
            request.add_header("Accept", ", ".join(sorted(MANIFESTS | INDEXES)))
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                maximum = 64 * 1024 * 1024
                raw = response.read(maximum + 1)
                require(len(raw) <= maximum, "OCI document exceeds inspection size limit.")
                declared = response.headers.get("Docker-Content-Digest")
        except urllib.error.HTTPError as error:
            if allow_missing and error.code == 404:
                try:
                    codes = {entry["code"] for entry in json.loads(error.read(65536))["errors"]}
                except (KeyError, TypeError, ValueError):
                    codes = set()
                if codes and codes <= {"MANIFEST_UNKNOWN", "NAME_UNKNOWN"}:
                    return None
            raise ValueError(f"ACR {kind} lookup failed with HTTP {error.code}.") from None

        digest = sha256(raw)
        require(not declared or declared == digest, "ACR digest header does not match the stored bytes.")
        if reference.startswith("sha256:"):
            require(reference == digest, "ACR bytes do not match the requested digest.")
        return digest, json.loads(raw)

    def descriptor(self, kind, item):
        digest = item.get("digest")
        require(isinstance(digest, str) and re.fullmatch(DIGEST, digest), "Invalid OCI descriptor digest.")
        return self.get(kind, digest)[1]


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
    command, host, repository, reference, *options = args
    require(re.fullmatch(REGISTRY, host) and re.fullmatch(REPOSITORY, repository),
            "Invalid ACR repository.")
    if command == "verify-lock":
        require(re.fullmatch(DIGEST, reference), "Invalid lock digest.")
        properties = azure("show", "--name", host.split(".")[0], "--image", f"{repository}@{reference}")
        attributes = properties.get("changeableAttributes", {})
        require(properties.get("digest") == reference and attributes.get("readEnabled") is True
                and attributes.get("writeEnabled") is False and attributes.get("deleteEnabled") is False,
                "ACR did not confirm the readable, immutable root digest.")
        return
    registry = Registry(host, repository)
    if command == "lookup":
        require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", reference), "Invalid OCI tag.")
        record = registry.get("manifests", reference, allow_missing=True)
        if record:
            print(record[0])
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
    except (OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        print("::error::Could not obtain or inspect the ACR artifact.", file=sys.stderr)
        sys.exit(1)
