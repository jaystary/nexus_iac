#!/usr/bin/env python3
"""Plants one fault of each kind into consumers.py: a line nothing runs, and a mirror reference the list lacks.

    python3 infra/spiegel/consumers_test.py
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import consumers  # noqa: E402

D = "0" * 64
LISTING = "\n".join(["# comment", f"docker.io/library/used:1.0@sha256:{D}", *(f"{s}:1@sha256:{'1' * 64}" for s in consumers.LAYER)])
FILES = {"pod.yaml": f"image: 999988887777.dkr.ecr.eu-central-1.amazonaws.com/x/spiegel/docker.io/library/used@sha256:{D}\n"}


class Consumers(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(consumers.findings(LISTING, FILES), [])

    def test_digest_alone_is_a_consumer(self):
        self.assertEqual(consumers.findings(LISTING, {"values.yaml": f'tag: "sha256:{D}"\n'}), [])

    def test_unused_line(self):
        planted = LISTING + f"\ndocker.io/library/planted:2.0@sha256:{'2' * 64}"
        self.assertEqual(consumers.findings(planted, FILES), ["docker.io/library/planted: no consumer; delete the line or name what runs it"])

    def test_prefix_is_not_a_consumer(self):
        planted = LISTING + f"\ndocker.io/library/use:2.0@sha256:{'2' * 64}"
        self.assertEqual(consumers.findings(planted, FILES), ["docker.io/library/use: no consumer; delete the line or name what runs it"])

    def test_unlisted_reference(self):
        files = dict(FILES, **{"main.tf": 'repository = "${local.registry}/quay.io/planted/unlisted@sha256"\n'})
        self.assertEqual(consumers.findings(LISTING, files), ["main.tf: quay.io/planted/unlisted is not a source of the list"])

    def test_split_registry_value_is_skipped(self):
        files = dict(FILES, **{"values.yaml": "registry: 999988887777.dkr.ecr.eu-central-1.amazonaws.com/x/spiegel/ghcr.io\n"})
        self.assertEqual(consumers.findings(LISTING, files), [])


if __name__ == "__main__":
    unittest.main()
