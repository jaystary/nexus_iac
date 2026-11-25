#!/usr/bin/env python3
"""Plants faults into consumers.py: a line nothing runs, a mirror reference the list lacks, a digest the list does not hold,
and an empty render.

    python3 infra/spiegel/consumers_test.py
"""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import consumers  # noqa: E402

D = "0" * 64
MIRROR = "999988887777.dkr.ecr.eu-central-1.amazonaws.com/x/spiegel"
LISTING = f"# comment\ndocker.io/library/used:1.0@sha256:{D}"
FILES = {"pod.yaml": f"image: {MIRROR}/docker.io/library/used@sha256:{D}\n"}


class Consumers(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(consumers.findings(LISTING, FILES), [])

    def test_digest_alone_is_a_consumer(self):
        self.assertEqual(consumers.findings(LISTING, {"values.yaml": f"tag: {D}\n"}), [])

    def test_unused_line(self):
        planted = LISTING + f"\ndocker.io/library/planted:2.0@sha256:{'2' * 64}"
        self.assertEqual(consumers.findings(planted, FILES), ["docker.io/library/planted: no consumer; delete the line or name what runs it"])

    def test_prefix_is_not_a_consumer(self):
        planted = LISTING + f"\ndocker.io/library/use:2.0@sha256:{'2' * 64}"
        self.assertEqual(consumers.findings(planted, FILES), ["docker.io/library/use: no consumer; delete the line or name what runs it"])

    def test_unlisted_reference_of_a_root(self):
        files = dict(FILES, **{"main.tf": 'repository = "${local.registry}/quay.io/planted/unlisted@sha256"\n'})
        self.assertEqual(consumers.findings(LISTING, files), ["main.tf: quay.io/planted/unlisted is not a source of the list"])

    def test_unlisted_reference_of_a_render(self):
        files = dict(FILES, **{"r.yaml": f"image: {MIRROR}/quay.io/planted/unlisted:1.0@sha256:{D}\n"})
        self.assertEqual(consumers.findings(LISTING, files), ["r.yaml: quay.io/planted/unlisted is not a source of the list"])

    def test_digest_not_in_the_list(self):
        changed = "3" * 64
        files = dict(FILES, **{"r.yaml": f"image: {MIRROR}/docker.io/library/used@sha256:{changed}\n"})
        self.assertEqual(consumers.findings(LISTING, files), [f"r.yaml: docker.io/library/used@sha256:{changed} is not the digest of its line"])

    def test_stale_layer_entry(self):
        consumers.LAYER["docker.io/library/gone"] = "planted"
        try:
            self.assertEqual(consumers.findings(LISTING, FILES), ["LAYER names docker.io/library/gone, which is not a line of the list"])
        finally:
            del consumers.LAYER["docker.io/library/gone"]

    def test_split_registry_value_is_skipped(self):
        files = dict(FILES, **{"values.yaml": f"registry: {MIRROR}/ghcr.io\n"})
        self.assertEqual(consumers.findings(LISTING, files), [])

    def test_render_joins_the_proxy_image_and_counts_objects(self):
        with tempfile.TemporaryDirectory() as d:
            full, empty = pathlib.Path(d, "full.yaml"), pathlib.Path(d, "empty.yaml")
            full.write_text(f"kind: AgentgatewayParameters\nspec:\n  image: {{registry: {MIRROR}/quay.io, repository: planted/proxy, digest: 'sha256:{D}'}}\n")
            empty.write_text("# nothing\n")
            text, count = consumers.render(full)
            self.assertEqual(count, 1)
            self.assertEqual(consumers.findings(LISTING, dict(FILES, r=text)), ["r: quay.io/planted/proxy is not a source of the list"])
            self.assertEqual(consumers.render(empty)[1], 0)


if __name__ == "__main__":
    unittest.main()
