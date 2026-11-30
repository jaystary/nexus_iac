#!/usr/bin/env python3
"""Offline contract and Helm render checks for the static dark-mode Nexus Keycloak login theme.

    python3 infra/zentrale/login_theme_test.py

Needs helm on PATH and PyYAML (make pre-ci puts the pinned ones there).
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
import xml.etree.ElementTree as ET

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "infra" / "zentrale"
THEME_ROOT = CHART / "themes" / "nexus" / "login"

EXPECTED_THEME_FILES = {
    "theme.properties": "theme.properties",
    "template.ftl": "template.ftl",
    "error.ftl": "error.ftl",
    "info.ftl": "info.ftl",
    "nexus.css": "resources/css/nexus.css",
    "messages_de.properties": "messages/messages_de.properties",
    "messages_en.properties": "messages/messages_en.properties",
}

EXPECTED_IMPORTMAP = {
    "imports": {
        "rfc4648": "${url.resourcesCommonPath}/vendor/rfc4648/rfc4648.js",
    }
}

REQUIRED_MESSAGE_KEYS = frozenset({
    "nexusWordmark",
    "loginAccountTitle",
    "loginTitle",
    "doLogIn",
    "usernameOrEmail",
    "username",
    "email",
    "password",
    "errorTitle",
    "infoTitle",
    "invalidCodeMessage",
    "staleCodeMessage",
    "expiredCodeMessage",
    "expiredActionMessage",
    "expiredActionTokenNoSessionMessage",
    "expiredActionTokenSessionExistsMessage",
    "alreadyLoggedIn",
    "cookieNotFoundMessage",
    "backToApplication",
    "proceedWithAction",
})


def _render_module():
    spec = importlib.util.spec_from_file_location("zentrale_render_test", CHART / "render_test.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_properties(text):
    out = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise AssertionError(f"malformed properties line: {line!r}")
        out[key.strip()] = value.strip()
    return out


def _render_chart_dir(chart_dir, values_dict):
    with tempfile.TemporaryDirectory() as tmp:
        values_path = pathlib.Path(tmp) / "values.json"
        values_path.write_text(json.dumps(values_dict), encoding="utf-8")
        return subprocess.run(
            ["helm", "template", "zentrale", str(chart_dir), "--namespace", "zentrale", "--values", str(values_path)],
            capture_output=True,
            text=True,
            check=False,
        )


def _load_objects(yaml_text):
    return [doc for doc in yaml.safe_load_all(yaml_text) if isinstance(doc, dict) and doc.get("kind")]


class LoginThemeContractTest(unittest.TestCase):
    def test_theme_tree_contains_only_expected_static_files(self):
        # Zero Java, JAR, or custom JS files anywhere under infra/zentrale/themes/.
        all_files = sorted(p.relative_to(CHART / "themes").as_posix() for p in (CHART / "themes").rglob("*") if p.is_file())
        self.assertEqual(all_files, sorted(f"nexus/login/{rel}" for rel in EXPECTED_THEME_FILES.values()))
        for rel in all_files:
            self.assertFalse(rel.endswith((".js", ".mjs", ".java", ".jar", ".class")), rel)

    def test_theme_properties_contract(self):
        props = _parse_properties((THEME_ROOT / "theme.properties").read_text(encoding="utf-8"))
        self.assertEqual(props.get("parent"), "keycloak.v2")
        self.assertEqual(props.get("import"), "common/keycloak")
        self.assertEqual(props.get("styles"), "css/styles.css css/nexus.css")
        self.assertEqual(props.get("kcHtmlClass"), "login-pf pf-v5-theme-dark nexus")
        self.assertNotIn("scripts", props)
        # Every stylesheet beyond the parent keycloak.v2 css/styles.css exists under resources/.
        for style in props["styles"].split():
            if style != "css/styles.css":
                self.assertTrue((THEME_ROOT / "resources" / style).is_file(), style)

    def test_template_ftl_structure_and_security_contract(self):
        template = (THEME_ROOT / "template.ftl").read_text(encoding="utf-8")

        # Required Keycloak 26.8.2 imports, macros, dark color-scheme, wordmark, WCAG locale attrs, and sections.
        for required in (
            '<#import "field.ftl" as field>',
            '<#import "footer.ftl" as loginFooter>',
            '<#import "theme-resources.ftl" as themeResourceTags>',
            "<#macro username>",
            '<#macro registrationLayout bodyClass="" displayInfo=false displayMessage=true displayRequiredFields=false>',
            '<meta name="color-scheme" content="dark">',
            '<p class="nexus-wordmark">${msg("nexusWordmark")}</p>',
            'class="nexus-locale-link" lang="${l.languageTag}" hreflang="${l.languageTag}"',
            '<#nested "header">',
            '<#nested "show-username">',
            '<#nested "form">',
            '<#nested "socialProviders">',
            '<#nested "info">',
            "<@loginFooter.content/>",
            "kc-feedback-text",
            "${message.summary}",
            'class="nexus-threshold"',
        ):
            self.assertIn(required, template)

        # Zero ?no_esc XSS sinks anywhere in template.ftl.
        self.assertNotIn("?no_esc", template)

        # Zero executable inline <script> tags: retain only upstream's declarative rfc4648 JSON importmap
        # and external <script src=...> references with empty bodies.
        script_blocks = re.findall(r"(?is)<script\b([^>]*)>(.*?)</script>", template)
        open_scripts = re.findall(r"(?i)<script\b", template)
        self.assertEqual(len(script_blocks), len(open_scripts), "every <script> tag must close cleanly")
        importmaps = []
        for attrs, body in script_blocks:
            type_match = re.search(r'(?i)\btype\s*=\s*"([^"]+)"', attrs)
            if type_match and type_match.group(1).lower() == "importmap":
                self.assertIsNone(re.search(r"(?i)\bsrc\s*=", attrs), "importmap must not carry src=")
                importmaps.append(json.loads(body))
                continue
            self.assertEqual(body.strip(), "", f"executable inline <script> body forbidden: {body!r}")
            src_match = re.search(r'(?i)\bsrc\s*=\s*"([^"]+)"', attrs)
            self.assertIsNotNone(src_match, f"<script> without src= forbidden: <script{attrs}>")
            src = src_match.group(1)
            self.assertTrue(
                src.startswith("${url.resourcesPath}/") or src == "${script}",
                f"unexpected script src: {src!r}",
            )
        self.assertEqual(importmaps, [EXPECTED_IMPORTMAP])

        # Zero inline event handlers (onclick=, onchange=, etc.) and zero javascript: URIs.
        self.assertIsNone(re.search(r"(?i)\bon[a-z]+\s*=", template))
        self.assertIsNone(re.search(r"(?i)javascript\s*:", template))

        # Zero hardcoded visible text in the frame: strip the verified declarative importmap, FreeMarker
        # comments/interpolations/directives, and HTML/SVG tags, then verify zero letters remain.
        frame = template
        for pattern in (
            r'(?is)<script\b[^>]*type\s*=\s*"importmap"[^>]*>.*?</script>',
            r"(?s)<#--.*?-->",
            r"\$\{[^}]*\}",
            r"</?[#@][^>]*>",
            r"<[^>]*>",
        ):
            frame = re.sub(pattern, " ", frame)
        letters = [ch for ch in frame if ch.isalpha()]
        self.assertEqual(letters, [], f"hardcoded letters found in template.ftl frame: {''.join(letters)!r}")

    def test_error_and_info_ftl_structure_and_security_contract(self):
        error_ftl = (THEME_ROOT / "error.ftl").read_text(encoding="utf-8")
        info_ftl = (THEME_ROOT / "info.ftl").read_text(encoding="utf-8")

        for name, ftl in (("error.ftl", error_ftl), ("info.ftl", info_ftl)):
            self.assertIn('<#import "template.ftl" as layout>', ftl, name)
            self.assertIn("<@layout.registrationLayout displayMessage=false; section>", ftl, name)
            self.assertIn("</@layout.registrationLayout>", ftl, name)
            self.assertNotIn("?no_esc", ftl, name)
            self.assertIsNone(re.search(r"(?i)<script\b", ftl), f"<script> forbidden in {name}")
            self.assertIsNone(re.search(r"(?i)\bon[a-z]+\s*=", ftl), f"inline event handler forbidden in {name}")
            self.assertIsNone(re.search(r"(?i)javascript\s*:", ftl), f"javascript: URI forbidden in {name}")
            self.assertIn('class="nx-btn nx-btn-primary"', ftl, name)
            # Zero hardcoded visible letters outside FreeMarker comments/interpolations/directives and HTML tags.
            frame = ftl
            for pattern in (
                r"(?s)<#--.*?-->",
                r"\$\{[^}]*\}",
                r"</?[#@][^>]*>",
                r"<[^>]*>",
            ):
                frame = re.sub(pattern, " ", frame)
            letters = [ch for ch in frame if ch.isalpha()]
            self.assertEqual(letters, [], f"hardcoded letters found in {name}: {''.join(letters)!r}")

        skip_guard = "<#if !(skipLink?? && (!skipLink?is_boolean || skipLink))"
        for required in (
            '${msg("errorTitle")}',
            'id="kc-error-message"',
            "${message.summary}",
            'id="traceId"',
            '${msg("traceIdSupportMessage", traceId)}',
            f"{skip_guard} && (client.baseUrl)?has_content>",
            'id="backToApplication" class="nx-btn nx-btn-primary" href="${client.baseUrl}">${msg("backToApplication")}</a>',
        ):
            self.assertIn(required, error_ftl)
        self.assertEqual(set(re.findall(r'(?i)\bhref\s*=\s*"([^"]*)"', error_ftl)), {"${client.baseUrl}"})

        for required in (
            "messageHeader?has_content",
            "${msg(messageHeader)}",
            '${msg("infoTitle")}',
            'id="kc-info-message"',
            "${message.summary}",
            "requiredActions?has_content",
            '${msg("requiredAction." + reqActionItem)}',
            f"{skip_guard}>",
            "pageRedirectUri?has_content",
            'id="backToApplication" class="nx-btn nx-btn-primary" href="${pageRedirectUri}">${msg("backToApplication")}</a>',
            "actionUri?has_content",
            'id="proceedWithAction" class="nx-btn nx-btn-primary" href="${actionUri}">${msg("proceedWithAction")}</a>',
            "(client.baseUrl)?has_content",
            'id="backToApplication" class="nx-btn nx-btn-primary" href="${client.baseUrl}">${msg("backToApplication")}</a>',
        ):
            self.assertIn(required, info_ftl)
        self.assertEqual(
            set(re.findall(r'(?i)\bhref\s*=\s*"([^"]*)"', info_ftl)),
            {"${pageRedirectUri}", "${actionUri}", "${client.baseUrl}"},
        )

    def test_nexus_css_structure_and_dark_mode_contract(self):
        css = (THEME_ROOT / "resources/css/nexus.css").read_text(encoding="utf-8")
        self.assertEqual(css.count("{"), css.count("}"), "unbalanced CSS braces")
        self.assertNotIn("@import", css.lower())

        for required in (
            "html.nexus {",
            "color-scheme: dark;",
            ".nexus-page {",
            ".nexus-main {",
            ".nexus-wordmark {",
            "@media (forced-colors: active)",
            ".nexus-threshold {",
            ".nexus-locale-link",
            ":focus-within",
            ":focus-visible",
            ":-webkit-autofill",
            ".pf-v5-c-alert.pf-m-danger",
            ".nexus-status {",
            ".nexus-page .nx-btn {",
            ".nexus-page .nx-btn-primary {",
            ":not(.nx-btn)",
        ):
            self.assertIn(required, css)

        wordmark_match = re.search(r"(?s)\.nexus-wordmark\s*\{.*?\n\}", css)
        self.assertIsNotNone(wordmark_match)
        logo_match = re.search(r'url\("data:image/svg\+xml,([^"]+)"\)', wordmark_match.group(0))
        self.assertIsNotNone(logo_match, "wordmark must embed self-contained data:image/svg+xml Nexus logo")
        svg_root = ET.fromstring(urllib.parse.unquote(logo_match.group(1)))
        self.assertEqual(svg_root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertTrue(svg_root.attrib.get("viewBox"))
        fills = {el.attrib.get("fill", "").upper() for el in svg_root.iter()}
        self.assertIn("#EC0016", fills, "wordmark SVG must retain Nexus red accent")

    def test_messages_de_and_en_contract(self):
        de = _parse_properties((THEME_ROOT / "messages/messages_de.properties").read_text(encoding="utf-8"))
        en = _parse_properties((THEME_ROOT / "messages/messages_en.properties").read_text(encoding="utf-8"))

        self.assertEqual(set(de), set(en))
        self.assertTrue(REQUIRED_MESSAGE_KEYS.issubset(de))
        for key in REQUIRED_MESSAGE_KEYS:
            self.assertTrue(de[key], f"empty German message for {key}")
            self.assertTrue(en[key], f"empty English message for {key}")
        self.assertEqual(de["nexusWordmark"], "Nexus")
        self.assertEqual(en["nexusWordmark"], "Nexus")
        self.assertNotEqual(de["doLogIn"], en["doLogIn"])
        self.assertNotEqual(de["password"], en["password"])
        self.assertEqual(en["backToApplication"], "Continue to application")
        self.assertEqual(de["backToApplication"], "Weiter zur Anwendung")
        for lang, bundle in (("en", en), ("de", de)):
            combined = "\n".join(bundle.values()).lower()
            self.assertNotIn("we are sorry", combined, lang)
            self.assertNotIn("please login again through your application", combined, lang)
            self.assertNotIn("es tut uns leid", combined, lang)

    def test_zero_external_urls_and_zero_legacy_leftovers(self):
        legacy_pattern = re.compile(
            r"(?i)\bfabrik\b|factory-picker|factoryLogins|fabrikFactory|DelegationMapper|BrokerClient"
        )
        for rel in EXPECTED_THEME_FILES.values():
            text = (THEME_ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(legacy_pattern.search(text), f"legacy token in {rel}")
            # Allow only the standard SVG XML namespace inside data:image/svg+xml in nexus.css; forbid all external URLs.
            scrubbed = text.replace("xmlns='http://www.w3.org/2000/svg'", "")
            self.assertIsNone(re.search(r"(?i)https?://", scrubbed), f"external URL found in {rel}")
            self.assertIsNone(re.search(r"(?i)(?:url|href|src)\s*\(?\s*['\"]?//", scrubbed), f"protocol-relative URL in {rel}")


class LoginThemeHelmAndTofuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.render_mod = _render_module()
        cls.names = sorted(p.stem for p in (CHART / "eingabe").glob("*.yaml"))

    def test_helm_render_mounts_read_only_theme_configmap_and_checksum(self):
        self.assertTrue(self.names)
        for name in self.names:
            docs = self.render_mod.render(name)
            objs = [yaml.safe_load(d) for d in docs]
            objs = [o for o in objs if isinstance(o, dict) and o.get("kind")]

            theme_cms = [o for o in objs if (o["kind"], o["metadata"]["name"]) == ("ConfigMap", "keycloak-login-theme")]
            self.assertEqual(len(theme_cms), 1, name)
            cm = theme_cms[0]
            self.assertIn("fabrik.example.org/factory", cm["metadata"].get("labels") or {})
            data = cm.get("data") or {}
            self.assertEqual(set(data), set(EXPECTED_THEME_FILES))
            total_bytes = 0
            for key, rel in EXPECTED_THEME_FILES.items():
                want = (THEME_ROOT / rel).read_text(encoding="utf-8")
                self.assertEqual(data[key], want, f"{name}: ConfigMap key {key} differs from {rel}")
                total_bytes += len(data[key].encode("utf-8"))
            self.assertLess(total_bytes, 256 * 1024, "theme ConfigMap must stay well under Kubernetes 1 MiB limit")

            realm_cms = [o for o in objs if (o["kind"], o["metadata"]["name"]) == ("ConfigMap", "keycloak-realm")]
            self.assertEqual(len(realm_cms), 1, name)
            realm_json = json.loads(realm_cms[0]["data"]["realm.json"])
            self.assertEqual(realm_json.get("loginTheme"), "nexus", name)
            self.assertEqual(realm_json.get("accessTokenLifespan"), 900, name)
            self.assertEqual(realm_json.get("accessCodeLifespanLogin"), 900, name)
            forgejo_clients = [c for c in realm_json.get("clients") or [] if c.get("clientId") == "forgejo"]
            self.assertEqual(len(forgejo_clients), 1, name)
            self.assertEqual(forgejo_clients[0].get("baseUrl"), "https://forgejo.zentrale.svc.cluster.local:8444/", name)

            deployments = [o for o in objs if (o["kind"], o["metadata"]["name"]) == ("Deployment", "keycloak")]
            self.assertEqual(len(deployments), 1, name)
            dep = deployments[0]
            annotations = dep["spec"]["template"]["metadata"].get("annotations") or {}
            checksum = annotations.get("checksum/login-theme", "")
            self.assertRegex(checksum, r"^[0-9a-f]{64}$", name)

            pod_spec = dep["spec"]["template"]["spec"]
            pod_sc = pod_spec.get("securityContext") or {}
            self.assertIs(pod_sc.get("runAsNonRoot"), True, name)
            self.assertEqual(pod_sc.get("runAsUser"), 1000, name)
            self.assertEqual(pod_sc.get("fsGroup"), 1000, name)
            self.assertEqual((pod_sc.get("seccompProfile") or {}).get("type"), "RuntimeDefault", name)

            kc_container = [c for c in pod_spec["containers"] if c["name"] == "keycloak"][0]
            mounts = {m["name"]: m for m in kc_container.get("volumeMounts") or []}
            self.assertIn("login-theme", mounts, name)
            self.assertEqual(mounts["login-theme"]["mountPath"], "/opt/keycloak/themes/nexus/login")
            self.assertIs(mounts["login-theme"].get("readOnly"), True)
            self.assertNotIn("subPath", mounts["login-theme"])

            volumes = {v["name"]: v for v in pod_spec.get("volumes") or []}
            self.assertIn("login-theme", volumes, name)
            cm_vol = volumes["login-theme"]["configMap"]
            self.assertEqual(cm_vol["name"], "keycloak-login-theme")
            self.assertEqual(cm_vol["defaultMode"], 0o444)
            items_by_key = {item["key"]: item["path"] for item in cm_vol.get("items") or []}
            self.assertEqual(items_by_key, EXPECTED_THEME_FILES)
            for path in items_by_key.values():
                self.assertFalse(path.startswith("/"), path)
                self.assertNotIn("..", pathlib.PurePosixPath(path).parts, path)

    def test_database_phase_omits_login_theme_configmap(self):
        name = self.names[0]
        docs = self.render_mod.render(name, phase="database")
        objs = [o for o in (yaml.safe_load(d) for d in docs) if isinstance(o, dict) and o.get("kind")]
        self.assertEqual([o for o in objs if o["metadata"]["name"] == "keycloak-login-theme"], [])

    def test_checksum_changes_on_theme_edit_and_missing_file_fails_closed(self):
        name = self.names[0]
        vals = self.render_mod.values(name)
        with tempfile.TemporaryDirectory() as tmp:
            copy_dir = pathlib.Path(tmp) / "zentrale"
            shutil.copytree(
                CHART,
                copy_dir,
                ignore=shutil.ignore_patterns("wurzel", "eingabe", "keycloak", ".terraform", "__pycache__", "*.pyc", "*_test.py", "*.md"),
            )
            base_res = _render_chart_dir(copy_dir, vals)
            self.assertEqual(base_res.returncode, 0, base_res.stderr)
            base_dep = [o for o in _load_objects(base_res.stdout) if (o["kind"], o["metadata"]["name"]) == ("Deployment", "keycloak")][0]
            base_sha = base_dep["spec"]["template"]["metadata"]["annotations"]["checksum/login-theme"]

            css_path = copy_dir / "themes/nexus/login/resources/css/nexus.css"
            css_path.write_text(css_path.read_text(encoding="utf-8") + "\n/* checksum probe */\n", encoding="utf-8")
            mutated_res = _render_chart_dir(copy_dir, vals)
            self.assertEqual(mutated_res.returncode, 0, mutated_res.stderr)
            mutated_dep = [o for o in _load_objects(mutated_res.stdout) if (o["kind"], o["metadata"]["name"]) == ("Deployment", "keycloak")][0]
            mutated_sha = mutated_dep["spec"]["template"]["metadata"]["annotations"]["checksum/login-theme"]
            self.assertNotEqual(base_sha, mutated_sha)

            # Removing any required theme file must fail Helm template closed.
            for rel, err_needle in (
                ("themes/nexus/login/error.ftl", "error.ftl is required"),
                ("themes/nexus/login/info.ftl", "info.ftl is required"),
                ("themes/nexus/login/messages/messages_en.properties", "messages_en.properties is required"),
            ):
                p = copy_dir / rel
                saved = p.read_text(encoding="utf-8")
                p.unlink()
                missing_res = _render_chart_dir(copy_dir, vals)
                self.assertNotEqual(missing_res.returncode, 0, rel)
                self.assertIn(err_needle, missing_res.stderr, rel)
                p.write_text(saved, encoding="utf-8")

    def test_opentofu_roots_wire_login_theme_and_chart_hash(self):
        keycloak_tf = (CHART / "keycloak/main.tf").read_text(encoding="utf-8")
        realm_block = re.search(r'(?s)resource\s+"keycloak_realm"\s+"realm"\s*\{.*?\n\}', keycloak_tf)
        self.assertIsNotNone(realm_block)
        self.assertRegex(realm_block.group(0), r'(?m)^\s*login_theme\s*=\s*"nexus"\s*$')
        self.assertRegex(realm_block.group(0), r'(?m)^\s*access_code_lifespan_login\s*=\s*"15m"\s*$')

        connect_block = re.search(r'(?s)resource\s+"keycloak_openid_client"\s+"connect"\s*\{.*?\n\}', keycloak_tf)
        self.assertIsNotNone(connect_block)
        self.assertRegex(connect_block.group(0), r'(?m)^\s*base_url\s*=\s*"\$\{local\.connect_origin\}/"\s*$')

        wurzel_tf = (CHART / "wurzel/main.tf").read_text(encoding="utf-8")
        self.assertIn('fileset(local.chart, "themes/**")', wurzel_tf)

        helmignore = (CHART / ".helmignore").read_text(encoding="utf-8")
        self.assertNotRegex(helmignore, r"(?m)^/?themes/?$")
        self.assertRegex(helmignore, r"(?m)^__pycache__/$")
        self.assertRegex(helmignore, r"(?m)^\*\.pyc$")


if __name__ == "__main__":
    unittest.main()
