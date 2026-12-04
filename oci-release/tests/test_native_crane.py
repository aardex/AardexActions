"""Exercise the pinned CLI in a credential-free, loopback-only registry fixture."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import registry


@unittest.skipUnless(os.environ.get("EN45_TEST_CRANE"), "pinned Crane binary was not installed")
class NativeCrane(unittest.TestCase):
    def test_tag_resolution_and_exact_native_reads(self):
        manifest = b'{"schemaVersion":2,"mediaType":"application/vnd.oci.image.manifest.v1+json"}'
        blob = b'{"fixture":true}'
        root = registry.sha256(manifest)
        blob_digest = registry.sha256(blob)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                status, content, media, digest = 200, b"", "application/json", None
                if self.path.endswith(("/present", f"/manifests/{root}")):
                    content, media, digest = manifest, "application/vnd.oci.image.manifest.v1+json", root
                elif self.path.endswith(f"/blobs/{blob_digest}"):
                    content, digest = blob, blob_digest
                elif self.path != "/v2/":
                    tag = self.path.rsplit("/", 1)[-1]
                    status, code = {
                        "missing": (404, "MANIFEST_UNKNOWN"),
                        "new-repository": (404, "NAME_UNKNOWN"),
                        "denied": (403, "DENIED"),
                        "untyped": (404, None),
                        "gateway": (502, None),
                    }.get(tag, (404, None))
                    content = json.dumps({"errors": [{"code": code, "message": "fixture"}]}).encode() if code else b""
                self.send_response(status)
                self.send_header("Content-Type", media)
                self.send_header("Content-Length", str(len(content)))
                if digest:
                    self.send_header("Docker-Content-Digest", digest)
                self.end_headers()
                if self.command == "GET" and content:
                    self.wfile.write(content)

            do_GET = answer
            do_HEAD = answer

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            listener = threading.Thread(target=server.serve_forever)
            listener.start()
            try:
                host = f"127.0.0.1:{server.server_port}"
                repo = registry.Registry(host, "fixture")
                repo.base = f"http://{host}/v2/fixture"
                with patch.object(registry, "CRANE", os.environ["EN45_TEST_CRANE"]):
                    self.assertEqual(root, repo.lookup("present"))
                    self.assertEqual("", repo.lookup("missing"))
                    self.assertEqual("", repo.lookup("new-repository"))
                    for tag in ("denied", "untyped", "gateway"):
                        with self.subTest(tag=tag), self.assertRaises(ValueError):
                            repo.lookup(tag)
                    self.assertEqual(root, repo.get("manifests", root)[0])
                    self.assertEqual((blob_digest, {"fixture": True}), repo.get("blobs", blob_digest))
            finally:
                server.shutdown()
                listener.join()
