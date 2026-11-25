"""Offline checks of fetch.py: a download with the wrong sha256 and an archive member that leaves its directory are refused."""

import hashlib
import importlib.util
import io
import json
import os
import pathlib
import tarfile
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent


def load(cache):
    os.environ["NEXUS_IAC_CACHE"] = str(cache)
    spec = importlib.util.spec_from_file_location("fetch", HERE / "fetch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fetch = load(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def cached(self, tool, data, sha256):
        """A tool whose download already lies in the cache, so nothing goes to the network."""
        entry = {"url": "https://example.org/x.tar.gz", "sha256": sha256, "member": "pkg/"}
        path = self.fetch.CACHE / "downloads" / f"{tool['name']}-{tool['version']}-test-x.tar.gz"
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        return entry

    def test_a_checksum_mismatch_is_refused(self):
        tool = {"name": "t", "version": "1"}
        entry = self.cached(tool, b"changed", hashlib.sha256(b"pinned").hexdigest())
        with self.assertRaisesRegex(self.fetch.Failed, "has sha256"):
            self.fetch.download(tool, "test", entry)

    def test_a_member_that_leaves_its_directory_is_refused(self):
        data = archive({"pkg/ok.py": b"x", "pkg/../../evil.py": b"y"})
        tool = {"name": "t", "version": "1"}
        entry = self.cached(tool, data, hashlib.sha256(data).hexdigest())
        with self.assertRaisesRegex(self.fetch.Failed, "leaves its directory"):
            self.fetch.members(tool, entry, self.fetch.download(tool, "test", entry))

    def test_a_target_outside_the_directory_is_refused(self):
        base = pathlib.Path(self.tmp.name) / "toolchain"
        with self.assertRaisesRegex(self.fetch.Failed, "resolves outside"):
            self.fetch.inside(base, pathlib.PurePosixPath("python/../../evil"))

    def test_versions_json_needs_https_and_a_digest(self):
        tool = {"name": "t", "version": "1", "released": "2026-01-01", "source": "s", "checksums": "c"}
        with self.assertRaisesRegex(self.fetch.Failed, "https"):
            self.fetch.tools({"tools": [dict(tool, platforms={"any": {"url": "http://x", "sha256": "0" * 64}})]})
        with self.assertRaisesRegex(self.fetch.Failed, "64 lowercase hex"):
            self.fetch.tools({"tools": [dict(tool, platforms={"any": {"url": "https://x", "sha256": "abc"}})]})

    def test_committed_versions_json_pins_jv_and_passes_checks(self):
        doc = json.loads(self.fetch.VERSIONS.read_text(encoding="utf-8"))
        names = {t["name"]: t for t in self.fetch.tools(doc)}
        self.assertIn("tofu", names)
        self.assertEqual(names["tofu"]["version"], "1.12.12")
        self.assertEqual(set(names["tofu"]["platforms"]), {"linux_amd64", "linux_arm64", "darwin_arm64"})
        self.assertIn("jv", names)
        self.assertEqual(names["jv"]["version"], "6.0.3")
        self.assertTrue({"linux_amd64", "linux_arm64", "darwin_arm64"} <= set(names["jv"]["platforms"]))

    def test_committed_versions_json_pins_otelcol_contrib_matching_mirror_catalog(self):
        repo = HERE.parents[1]
        doc = json.loads(self.fetch.VERSIONS.read_text(encoding="utf-8"))
        names = {t["name"]: t for t in self.fetch.tools(doc)}
        self.assertIn("otelcol-contrib", names)
        tool = names["otelcol-contrib"]
        self.assertEqual(set(tool["platforms"]), {"linux_amd64", "linux_arm64", "darwin_amd64", "darwin_arm64"})

        images = (repo / "infra/spiegel/images.txt").read_text(encoding="utf-8").splitlines()
        prefix = "docker.io/otel/opentelemetry-collector-contrib:"
        matches = [line.strip() for line in images if line.strip().startswith(prefix)]
        self.assertEqual(len(matches), 1, f"expected one collector pin in images.txt, got {matches}")
        catalog_version = matches[0][len(prefix):].split("@", 1)[0]
        self.assertEqual(tool["version"], catalog_version)

        upstream = json.loads((repo / "infra/host/observability/upstream.json").read_text(encoding="utf-8"))
        self.assertEqual(tool["version"], upstream["components"]["collector"]["version"])


if __name__ == "__main__":
    unittest.main()
