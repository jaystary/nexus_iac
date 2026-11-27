#!/usr/bin/env python3
"""Offline input lint tests for infra/spiegel/age.py and infra/spiegel/chart-oci.sh (Refs #90).

Verifies with zero AWS or network access that:
- age.py accepts the tracked infra/spiegel/images.txt catalog against the live UTC clock,
  normalizes trimmed lines when printing the validated catalog, enforces strict OCI
  repository/tag/digest syntax (rejecting invalid tags, shell metacharacters, :port hosts,
  and path traversal segments), and refuses duplicate lines, duplicate <repository>:<tag>
  targets, duplicate <repository>@<digest> entries across IMAGE_RELEASES, unknown pins,
  young releases (< 7 days), and tampered or duplicate Kata/Observability pins;
- chart-oci.sh derives the ECR region from commercial .amazonaws.com ECR URIs (not only
  eu-central-1), rejects malformed registry URIs (including .. segments) before touching AWS
  or Docker credentials, and fails closed on digest conflicts or non-MANIFEST_UNKNOWN errors.
"""

import datetime
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
IMAGES_TXT = HERE / "images.txt"
CHART_OCI = HERE / "chart-oci.sh"

sys.path.insert(0, str(HERE))
import age  # noqa: E402


FIXED_NOW = datetime.datetime(2026, 11, 27, 0, 0, 0, tzinfo=datetime.timezone.utc)
VALID_CATALOG = IMAGES_TXT.read_text(encoding="utf-8")
SAMPLE_IMAGE = "docker.io/library/redis:8.2.10-alpine@sha256:0f16771e42330c740f93cc57e2ebd1d60c75569b6e4e2aa90ff4bc8f65618078"
SAMPLE_IMAGE_2 = "docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
SAMPLE_IMAGE_2_ALT = "docker.io/library/python:3.13.18-alpine3.24@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e"
SAMPLE_CHART = "ghcr.io/argoproj/argo-helm/argo-cd:10.18.0@sha256:b9e529e96ae02d215dd4a3d354a40f7f393f4a3379337114de5926f99b7ac52e"


class AgeCatalogLintTest(unittest.TestCase):
    def test_tracked_catalog_passes_live_utc_clock(self):
        age.check(VALID_CATALOG, datetime.datetime.now(datetime.timezone.utc))

    def test_duplicate_image_line_is_refused(self):
        fixture = f"{SAMPLE_IMAGE}\n{SAMPLE_IMAGE}\n"
        with self.assertRaisesRegex(ValueError, "Duplicate mirror target"):
            age.check(fixture, FIXED_NOW)

    def test_duplicate_target_with_other_digest_is_refused(self):
        repo_tag = SAMPLE_IMAGE.split("@", 1)[0]
        planted = f"{repo_tag}@sha256:{'a' * 64}"
        with self.assertRaisesRegex(ValueError, "Duplicate mirror target"):
            age.check(f"{SAMPLE_IMAGE}\n{planted}\n", FIXED_NOW)

    def test_duplicate_digest_under_second_tag_is_refused(self):
        repo, rest = SAMPLE_IMAGE.split(":", 1)
        digest = rest.split("@", 1)[1]
        planted = f"{repo}:8.2.10-alt@{digest}"
        with self.assertRaisesRegex(ValueError, "Duplicate mirror digest"):
            age.check(f"{SAMPLE_IMAGE}\n{planted}\n", FIXED_NOW)

    def test_two_distinct_tags_and_digests_in_same_repo_are_allowed(self):
        age.check(f"{SAMPLE_IMAGE_2}\n{SAMPLE_IMAGE_2_ALT}\n", FIXED_NOW)

    def test_malformed_or_shell_special_lines_are_refused(self):
        repo, rest = SAMPLE_IMAGE.split(":", 1)
        digest = rest.split("@", 1)[1]
        for bad in (
            f"{repo}@{digest}",
            f"{repo}:8.2.10-alpine",
            f"{repo}:8.2.10-alpine@sha256:{'A' * 64}",
            f"{repo}:8.2.10-alpine@sha256:1234",
            f"{repo}:invalid!@{digest}",
            f"{repo}:*@{digest}",
            f"{repo}:.leading-dot@{digest}",
            f"{repo}:-leading-dash@{digest}",
            f"{repo}:{'a' * 129}@{digest}",
            f"registry.example.com:5000/library/redis:8.2.10-alpine@{digest}",
            f"docker.io/library..bad/redis:8.2.10-alpine@{digest}",
            f"docker.io/Library/redis:8.2.10-alpine@{digest}",
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Every mirror line must be"):
                age.check(bad + "\n", FIXED_NOW)

    def test_unknown_image_is_refused(self):
        unknown = "docker.io/library/unlisted:1.0@sha256:" + "1" * 64
        with self.assertRaisesRegex(ValueError, "without its release entry"):
            age.check(unknown + "\n", FIXED_NOW)

    def test_young_image_and_chart_are_refused(self):
        too_early_image = datetime.datetime(2026, 9, 25, 0, 0, 0, tzinfo=datetime.timezone.utc)
        with self.assertRaisesRegex(ValueError, "Image mirror closed"):
            age.check(SAMPLE_IMAGE + "\n", too_early_image)
        too_early_chart = datetime.datetime(2026, 11, 15, 0, 0, 0, tzinfo=datetime.timezone.utc)
        with self.assertRaisesRegex(ValueError, "Chart mirror closed"):
            age.check(SAMPLE_CHART + "\n", too_early_chart)

    def test_tampered_and_duplicate_kata_pin_are_refused(self):
        age.check(age.KATA_PIN + "\n", FIXED_NOW)
        tampered = f"{age.KATA_REPOSITORY}:4.3.1@sha256:{'b' * 64}"
        with self.assertRaisesRegex(ValueError, "without its release entry|Kata4.3.1"):
            age.check(tampered + "\n", FIXED_NOW)
        with self.assertRaisesRegex(ValueError, "Duplicate mirror target|Kata4.3.1"):
            age.check(f"{age.KATA_PIN}\n{age.KATA_PIN}\n", FIXED_NOW)

    def test_tampered_and_duplicate_observability_pins_are_refused(self):
        age.check("\n".join(age.OBSERVABILITY_PINS) + "\n", FIXED_NOW)
        obs = age.OBSERVABILITY_PINS[0]
        obs_repo = obs.split(":", 1)[0]
        tampered = f"{obs_repo}:0.164.0@sha256:{'c' * 64}"
        with self.assertRaisesRegex(ValueError, "E-36 mirror pin"):
            age.check(tampered + "\n", FIXED_NOW)
        with self.assertRaisesRegex(ValueError, "E-36 mirror pin"):
            age.check(f"{obs}\n{obs}\n", FIXED_NOW)

    def test_naive_clock_is_refused(self):
        with self.assertRaisesRegex(ValueError, "aware native clock"):
            age.check(SAMPLE_IMAGE + "\n", datetime.datetime(2026, 11, 27, 0, 0, 0))

    def test_cli_normalizes_leading_and_trailing_whitespace(self):
        with tempfile.TemporaryDirectory() as td:
            catalog_path = pathlib.Path(td) / "images.txt"
            catalog_path.write_text(f"  {SAMPLE_IMAGE}  \n\t{SAMPLE_CHART}\t\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(HERE / "age.py"), str(catalog_path)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, f"{SAMPLE_IMAGE}\n{SAMPLE_CHART}\n")


class ChartOciRegionLintTest(unittest.TestCase):
    def test_chart_oci_derives_commercial_region_and_guards_crane_digest(self):
        script = CHART_OCI.read_text(encoding="utf-8")
        self.assertNotIn("--region eu-central-1", script)
        self.assertNotIn(r"\.dkr\.ecr\.eu-central-1\.", script)
        self.assertIn('--region "$region"', script)
        self.assertIn("region=${BASH_REMATCH[1]}", script)
        self.assertIn("*MANIFEST_UNKNOWN*", script)
        self.assertIn("immutable target $dst already exists", script)
        match = re.search(r"!\s+\$1\s+=~\s+(\^[^\s]+)", script)
        self.assertIsNotNone(match, "registry validation regex missing in chart-oci.sh")
        pattern = re.compile(match.group(1))
        for valid, want_region in (
            ("999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind", "eu-central-1"),
            ("999988887777.dkr.ecr.eu-west-1.amazonaws.com/suedwind/sub_1", "eu-west-1"),
            ("999988887777.dkr.ecr.us-east-1.amazonaws.com", "us-east-1"),
            ("999988887777.dkr.ecr.ap-northeast-1.amazonaws.com/team.prod-1", "ap-northeast-1"),
        ):
            m = pattern.fullmatch(valid)
            self.assertIsNotNone(m, f"expected valid ECR URI: {valid}")
            self.assertEqual(m.group(1), want_region)
        for invalid in (
            "999988887777.dkr.ecr.badregion.amazonaws.com/nordwind",
            "999988887777.dkr.ecr.eu-central-1.example.com/nordwind",
            "not-an-account.dkr.ecr.eu-central-1.amazonaws.com/nordwind",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/BadCase",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/team..prod",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/team--prod",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/.hidden",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/trailing-",
        ):
            self.assertIsNone(pattern.fullmatch(invalid), f"expected invalid ECR URI: {invalid}")

    def test_chart_oci_rejects_malformed_registry_argument_offline(self):
        for bad in (
            "999988887777.dkr.ecr.badregion.amazonaws.com/nordwind",
            "999988887777.dkr.ecr.eu-central-1.amazonaws.com/team..prod",
        ):
            with self.subTest(bad=bad):
                proc = subprocess.run(
                    ["bash", str(CHART_OCI), bad, "host"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("usage: chart-oci.sh", proc.stderr)


if __name__ == "__main__":
    unittest.main()
