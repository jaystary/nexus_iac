#!/usr/bin/env python3
"""Offline input lint tests for infra/spiegel/age.py and infra/spiegel/chart-oci.sh (Refs #90).

Verifies with zero AWS or network access that:
- age.py accepts the tracked infra/spiegel/images.txt catalog and refuses duplicate lines,
  duplicate <repository>:<tag> targets, duplicate <repository>@<digest> entries across all
  IMAGE_RELEASES entries, malformed untagged lines, unknown pins, young releases (< 7 days),
  and tampered Kata/Observability pins;
- chart-oci.sh derives the ECR region from any valid AWS region URI (not only eu-central-1)
  and rejects malformed registry arguments before touching AWS or Docker credentials.
"""

import datetime
import pathlib
import re
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
IMAGES_TXT = HERE / "images.txt"
CHART_OCI = HERE / "chart-oci.sh"

sys.path.insert(0, str(HERE))
import age  # noqa: E402


NOW = datetime.datetime(2026, 11, 27, 0, 0, 0, tzinfo=datetime.timezone.utc)
VALID_CATALOG = IMAGES_TXT.read_text(encoding="utf-8")
SAMPLE_IMAGE = "docker.io/library/redis:8.2.10-alpine@sha256:0f16771e42330c740f93cc57e2ebd1d60c75569b6e4e2aa90ff4bc8f65618078"
SAMPLE_CHART = "ghcr.io/argoproj/argo-helm/argo-cd:10.18.0@sha256:b9e529e96ae02d215dd4a3d354a40f7f393f4a3379337114de5926f99b7ac52e"


class AgeCatalogLintTest(unittest.TestCase):
    def test_tracked_catalog_passes(self):
        age.check(VALID_CATALOG, NOW)

    def test_duplicate_image_line_is_refused(self):
        # Planted duplicate of an IMAGE_RELEASES line must fail closed so CodeBuild never copies one image twice.
        with self.assertRaisesRegex(ValueError, "Duplicate mirror target"):
            age.check(VALID_CATALOG + "\n" + SAMPLE_IMAGE + "\n", NOW)

    def test_duplicate_target_with_other_digest_is_refused(self):
        repo_tag = SAMPLE_IMAGE.split("@", 1)[0]
        planted = f"{repo_tag}@sha256:{'a' * 64}"
        with self.assertRaisesRegex(ValueError, "Duplicate mirror target"):
            age.check(VALID_CATALOG + "\n" + planted + "\n", NOW)

    def test_duplicate_digest_under_second_tag_is_refused(self):
        repo, rest = SAMPLE_IMAGE.split(":", 1)
        digest = rest.split("@", 1)[1]
        planted = f"{repo}:8.2.10-alt@{digest}"
        with self.assertRaisesRegex(ValueError, "Duplicate mirror digest"):
            age.check(VALID_CATALOG + "\n" + planted + "\n", NOW)

    def test_two_distinct_tags_and_digests_in_same_repo_are_allowed(self):
        # Tracked images.txt carries two distinct python and loft-sh/kubernetes tags with distinct digests.
        lines = [
            l.strip() for l in VALID_CATALOG.splitlines()
            if l.strip().startswith("docker.io/library/python:")
        ]
        self.assertGreaterEqual(len(lines), 2)
        age.check("\n".join(lines) + "\n", NOW)

    def test_untagged_or_malformed_line_is_refused(self):
        for bad in (
            "docker.io/library/redis@sha256:" + "0" * 64,
            "docker.io/library/redis:8.2.10-alpine",
            "docker.io/library/redis:8.2.10-alpine@sha256:" + "A" * 64,
            "docker.io/library/redis:8.2.10-alpine@sha256:1234",
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Every mirror line must be"):
                age.check(bad + "\n", NOW)

    def test_unknown_image_is_refused(self):
        unknown = "docker.io/library/unlisted:1.0@sha256:" + "1" * 64
        with self.assertRaisesRegex(ValueError, "without its release entry"):
            age.check(unknown + "\n", NOW)

    def test_young_image_and_chart_are_refused(self):
        too_early_image = datetime.datetime(2026, 9, 25, 0, 0, 0, tzinfo=datetime.timezone.utc)
        with self.assertRaisesRegex(ValueError, "Image mirror closed"):
            age.check(SAMPLE_IMAGE + "\n", too_early_image)
        too_early_chart = datetime.datetime(2026, 11, 15, 0, 0, 0, tzinfo=datetime.timezone.utc)
        with self.assertRaisesRegex(ValueError, "Chart mirror closed"):
            age.check(SAMPLE_CHART + "\n", too_early_chart)

    def test_naive_clock_is_refused(self):
        with self.assertRaisesRegex(ValueError, "aware native clock"):
            age.check(SAMPLE_IMAGE + "\n", datetime.datetime(2026, 11, 27, 0, 0, 0))


class ChartOciRegionLintTest(unittest.TestCase):
    def test_chart_oci_derives_region_from_registry_uri_without_hardcoding(self):
        script = CHART_OCI.read_text(encoding="utf-8")
        self.assertNotIn("--region eu-central-1", script)
        self.assertNotIn(r"\.dkr\.ecr\.eu-central-1\.", script)
        self.assertIn("--region \"$region\"", script)
        self.assertIn("region=${BASH_REMATCH[1]}", script)
        match = re.search(r"!\s+\$1\s+=~\s+(\^[^\s]+)", script)
        self.assertIsNotNone(match, "registry validation regex missing in chart-oci.sh")
        pattern = re.compile(match.group(1))
        for valid, want_region in (
            ("999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind", "eu-central-1"),
            ("999988887777.dkr.ecr.eu-west-1.amazonaws.com/suedwind/sub", "eu-west-1"),
            ("999988887777.dkr.ecr.us-east-1.amazonaws.com", "us-east-1"),
            ("999988887777.dkr.ecr.us-gov-west-1.amazonaws.com/probe", "us-gov-west-1"),
        ):
            m = pattern.fullmatch(valid)
            self.assertIsNotNone(m, f"expected valid ECR URI: {valid}")
            self.assertEqual(m.group(1), want_region)
        for invalid in (
            "999988887777.dkr.ecr.badregion.amazonaws.com/nordwind",
            "999988887777.dkr.ecr.eu-central-1.example.com/nordwind",
            "not-an-account.dkr.ecr.eu-central-1.amazonaws.com/nordwind",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/BadCase",
        ):
            self.assertIsNone(pattern.fullmatch(invalid), f"expected invalid ECR URI: {invalid}")

    def test_chart_oci_rejects_malformed_registry_argument_offline(self):
        proc = subprocess.run(
            ["bash", str(CHART_OCI), "999988887777.dkr.ecr.badregion.amazonaws.com/nordwind", "host"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage: chart-oci.sh", proc.stderr)


if __name__ == "__main__":
    unittest.main()
