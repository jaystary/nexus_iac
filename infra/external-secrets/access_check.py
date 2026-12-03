#!/usr/bin/env python3
"""The access rule of each Secrets Manager store, as declared data (issue #10): the role of namespace <ns> reads only
fabrik/<factory>/<installation>/<ns>/*, and every store, ExternalSecret and PushSecret of a render stays inside the prefix of
its own namespace. Fails with one line per finding when a store may read a path outside it.

    access_check.py INSTALLATION RENDER...

INSTALLATION names infra/external-secrets/eingabe/<INSTALLATION>.yaml and its manifest; each RENDER is a rendered chart of
that installation (make pre-ci passes the host chart's committed render and the release zentrale), and each must hold at
least one object of External Secrets. Its planted counter-examples are access_check_test.py. Needs PyYAML.
"""
import pathlib
import re
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
NAME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
# Every line of the root that grants or bounds access, whitespace folded. A change of any of them, a new one, or one in
# another file of the root fails until it is written here too, where the review sees it.
GRANT = re.compile(r'\b(Action|Resource|Condition|Principal|StringEquals|StringLike|permissions_boundary|policy_arn|managed_policy_arns|'
                   r'actions|resources|principals)\b|:sub"|:aud"|rds_instanz *=|kern_views_key_name *=|kern_subject_hmac_keys_name *=|enterprise_seal_key_name *=|'
                   r'enterprise_assertion_key_core_name *=|enterprise_assertion_key_adapter_name *=|core_gateway_model_prefix *=|'
                   r'rule_store_seal_key_name *=|rule_store_t6_seal_key_name *=|'
                   r'enterprise_adapter_ns *=|kms_key_id *=|each\.key == "(?:zentrale|core|core-gateway|rule-store)"|each\.key == local\.enterprise_adapter_ns|kms:ViaService|kms:EncryptionContext')
GRANTS = sorted([
    'core_gateway_model_prefix = "fabrik/${local.spec.factory}/${local.installation}/core-gateway/"',
    'enterprise_adapter_ns = local.has_enterprise_db ? "adapter-${local.enterprise_rds_adapters[0].name}" : null',
    'enterprise_assertion_key_adapter_name = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/enterprise-assertion-keys" : null',
    'enterprise_assertion_key_core_name = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/core/adapter-assertion-keys" : null',
    'enterprise_seal_key_name = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/enterprise-seal-key" : null',
    'kern_subject_hmac_keys_name = "fabrik/${local.spec.factory}/${local.installation}/core/kern-subject-hmac-keys"',
    'kern_views_key_name = "fabrik/${local.spec.factory}/${local.installation}/core/kern-views-key"',
    'rule_store_seal_key_name = local.has_rule_store_db ? "fabrik/${local.spec.factory}/${local.installation}/rule-store/rule-store-seal-key" : null',
    'rule_store_t6_seal_key_name = local.has_rule_store_db ? "fabrik/${local.spec.factory}/${local.installation}/rule-store/rule-store-t6-seal-key" : null',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'kms_key_id = data.terraform_remote_state.cell[0].outputs.ebs_key_arn',
    'rds_instanz = "arn:aws:rds:${local.spec.region}:${local.spec.account}:db:${local.installation}-zentrale"',
    'Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]',
    'Resource = ["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:${each.value}*"]',
    '{ Sid = "EcrToken", Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = ["*"] },',
    'Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]',
    'Resource = flatten([for p in local.ecr[each.key] : [for r in [p, "${p}/*"] : "arn:aws:ecr:${local.spec.region}:${local.spec.account}:repository/'
    '${try(local.spec.registry.pfad, yamldecode(file("${path.module}/../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.registry.pfad, "")}${r}"]])',
    'Action = concat(["secretsmanager:CreateSecret", "secretsmanager:TagResource"], var.endet ? ["secretsmanager:DeleteSecret"] : [])',
    'Resource = [for n in local.uebernahme[each.key] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:${each.value}${n}-??????"]',
    '[for statement in(local.rds_master && each.key == "zentrale" ? [jsonencode({',
    'Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]',
    'Resource = ["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:rds!db-*"]',
    'Condition = { StringLike = { "secretsmanager:ResourceTag/aws:rds:primaryDBInstanceArn" = [local.rds_instanz, "${local.rds_instanz}-????????????"] } }',
    'Action = ["kms:Decrypt"]',
    'Resource = ["arn:aws:kms:${local.spec.region}:${local.spec.account}:key/*"]',
    'Condition = {',
    'StringEquals = { "kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com" }',
    'StringLike = { "kms:EncryptionContext:SecretARN" = "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:rds!db-*" }',
    'local.has_core && each.key == "zentrale" ? [{',
    'Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]',
    'Resource = [for n in ["kern-migration-db", "kern-node-db"] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/core/${n}-??????"]',
    'local.has_enterprise_db && each.key == "zentrale" ? [{',
    'Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]',
    'Resource = [for n in ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/${n}-??????"]',
    'local.has_rule_store_db && each.key == "zentrale" ? [{',
    'Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]',
    'Resource = [for n in local.rule_store_db_secret_names : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/rule-store/${n}-??????"]',
    'local.has_core && each.key == "core" ? [{',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.kern_views_key[0].arn',
    'local.has_core && each.key == "core" ? [{',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = concat(local.kern_subject_hmac_uses_v1 ? [aws_secretsmanager_secret.kern_subject_hmac_keys[0].arn] : [], [for v in sort(tolist(local.kern_subject_hmac_versioned_secrets)) : aws_secretsmanager_secret.kern_subject_hmac_key_version[v].arn])',
    'local.has_enterprise_db && each.key == "core" ? [{',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.kern_adapter_assertion_keys[0].arn',
    'local.has_enterprise_db && each.key == local.enterprise_adapter_ns ? [{',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.enterprise_seal_key[0].arn',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.enterprise_assertion_keys[0].arn',
    'length(local.core_gateway_model_secrets) > 0 && each.key == "core-gateway" ? [{',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = [for k in sort(tolist(local.core_gateway_model_secrets)) : aws_secretsmanager_secret.core_gateway_model[k].arn]',
    'local.has_rule_store_db && each.key == "rule-store" ? [{',
    'Action = ["kms:Decrypt"]',
    'Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]',
    'Condition = {',
    'StringEquals = {',
    '"kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com"',
    '"kms:EncryptionContext:SecretARN" = [aws_secretsmanager_secret.rule_store_seal_key[0].arn, aws_secretsmanager_secret.rule_store_t6_seal_key[0].arn]',
    'permissions_boundary = aws_iam_policy.leser[each.key].arn',
    'Action = "sts:AssumeRoleWithWebIdentity"',
    'Principal = { Federated = data.aws_iam_openid_connect_provider.host.arn }',
    'Condition = { StringEquals = {',
    '"${local.oidc}:sub" = "system:serviceaccount:${each.key}:external-secrets"',
    '"${local.oidc}:aud" = "sts.amazonaws.com"',
    'policy_arn = aws_iam_policy.leser[each.key].arn',
])
# The ServiceAccounts infra/cell-addons declares beside the renders (host.tf: Argo CD's access to the registry and the declaration repository).
HOST_SA = re.compile(r'metadata = \{ name = "external-secrets", namespace = "([a-z0-9-]+)", annotations = \{ "eks\.amazonaws\.com/role-arn" = '
                     r'"arn:aws:iam::\$\{local\.spec\.account\}:role/\$\{var\.installation\}-eso-\1" \} \}')
CLUSTER = {"ClusterSecretStore", "ClusterExternalSecret", "ClusterPushSecret"}
ESO = {"SecretStore", "ExternalSecret", "PushSecret"} | CLUSTER


def fold(text):
    return [s for s in (re.sub(r"\s+", " ", line.strip()) for line in text.splitlines()) if s and not s.startswith("#")]


def root_findings(tfs):
    """tfs maps each .tf file of the root to its text. The root grants each namespace's role its own prefix and nothing else of
    Secrets Manager except (for zentrale only) the RDS master of its installation and, when spec.core is declared, the two kernel
    DB role passwords (core/kern-migration-db, core/kern-node-db) for the ephemeral datenbank-rollen hook Job, and (for core only)
    kms:Decrypt on the installation's KMS key (ebs_key_arn) scoped strictly through Secrets Manager to core/kern-views-key and
    core/kern-subject-hmac-keys (plus core/adapter-assertion-keys when kind: schema-pg-rds is declared), and
    only to each namespace's ServiceAccount."""
    out, tf = [], " ".join(fold(tfs.get("main.tf", "")))
    if 'ns => "fabrik/${local.spec.factory}/${local.installation}/${ns}/" }' not in tf:
        out.append("main.tf: local.praefix is not fabrik/<factory>/<installation>/<namespace>/ with its closing slash")
    if 'resource "aws_iam_policy" "leser" { for_each = local.praefix name = "${local.installation}-eso-${each.key}"' not in tf:
        out.append("main.tf: aws_iam_policy.leser is not one policy per namespace of local.praefix")
    for datei, text in sorted(tfs.items()):
        have = sorted(s for s in fold(text) if GRANT.search(s))
        want = GRANTS if datei == "main.tf" else []
        out += [f"{datei}: grant line not declared in access_check.py: {s}" for s in have if have.count(s) > want.count(s)]
        out += [f"{datei}: declared grant line missing: {s}" for s in want if have.count(s) < want.count(s)]
    return sorted(set(out))


def input_findings(e):
    out, spaces = [], set(e.get("namensraeume") or {})
    for key in ("uebernahme", "erzeugen", "ecr"):
        out += [f"input {key}: {ns} is no namespace of namensraeume" for ns in (e.get(key) or {}) if ns not in spaces]
    if e.get("rdsMaster") and "zentrale" not in spaces:
        out.append("input rdsMaster: true without the namespace zentrale")
    # A version raise must still write a value: an entry without fields would write "{}" over the key (docs/SPEC.md 6.8).
    for ns, names in (e.get("erzeugen") or {}).items():
        for n, s in (names or {}).items():
            s = s or {}
            if not NAME.fullmatch(n):
                out.append(f"input erzeugen.{ns}: {n} is no DNS label")
            if not s.get("zufall") and not s.get("fest"):
                out.append(f"input erzeugen.{ns}.{n}: neither zufall nor fest, a new version would write an empty value")
            v = s.get("version", 1)
            if type(v) is not int or v < 1:
                out.append(f"input erzeugen.{ns}.{n}: version {v!r} is no integer of at least 1")
    return out


def render_findings(e, spec, docs, host_tf=""):
    out, inst, spaces = [], e["installation"], set(e.get("namensraeume") or {})
    prefix = lambda ns: f"fabrik/{spec['factory']}/{inst}/{ns}/"  # noqa: E731
    master = re.compile(rf"^arn:aws:secretsmanager:{re.escape(spec['region'])}:{spec['account']}:secret:rds!db-[0-9a-f-]+-[A-Za-z0-9]{{6}}$")
    konten = {(d["metadata"].get("namespace"), d["metadata"]["name"]): d for d in docs if d["kind"] == "ServiceAccount"}
    deklariert = set(HOST_SA.findall(" ".join(fold(host_tf))))
    fremd = lambda refs: [r for r in refs if r and r.get("kind", "SecretStore") != "SecretStore"]  # noqa: E731
    for d in docs:
        kind, ns = d["kind"], d["metadata"].get("namespace")
        s, where = d.get("spec") or {}, f"{d['kind']} {ns}/{d['metadata']['name']}"
        if kind in CLUSTER:
            out.append(f"{where}: a cluster-wide object reads or writes for every namespace")
        elif kind == "SecretStore":
            aws = (s.get("provider") or {}).get("aws")
            if aws is None:
                out.append(f"{where}: no AWS provider")
                continue
            if ns not in spaces:
                out.append(f"{where}: namespace without a role in the input's namensraeume")
            if "role" in aws or set(aws.get("auth") or {}) != {"jwt"}:
                out.append(f"{where}: authenticates otherwise than as its namespace's ServiceAccount (role, or auth other than jwt)")
            if aws.get("region") != spec["region"]:
                out.append(f"{where}: region {aws.get('region')} is not {spec['region']}")
            ref = ((aws.get("auth") or {}).get("jwt") or {}).get("serviceAccountRef") or {}
            if ref.get("name") != "external-secrets" or ref.get("namespace", ns) != ns:
                out.append(f"{where}: authenticates as {ref}, not as its namespace's external-secrets")
            konto = konten.get((ns, "external-secrets"))
            arn = ((konto or {}).get("metadata", {}).get("annotations") or {}).get("eks.amazonaws.com/role-arn")
            if konto is None and ns not in deklariert:
                out.append(f"{where}: no ServiceAccount external-secrets in its namespace, neither rendered nor in infra/cell-addons/host.tf")
            elif konto is not None and arn != f"arn:aws:iam::{spec['account']}:role/{inst}-eso-{ns}":
                out.append(f"{where}: its ServiceAccount takes the role {arn or 'none'}, not {inst}-eso-{ns} of account {spec['account']}")
        elif kind == "ExternalSecret":
            items = (s.get("data") or []) + (s.get("dataFrom") or [])
            out += [f"{where}: reads through a {r['kind']}" for r in fremd([s.get("secretStoreRef")] + [(x.get("sourceRef") or {}).get("storeRef") for x in items])]
            keys = [x["remoteRef"]["key"] for x in s.get("data") or []]
            for x in s.get("dataFrom") or []:
                if "find" in x:
                    out.append(f"{where}: dataFrom.find reads by path or pattern, not by a key")
                if "extract" in x:
                    keys.append(x["extract"]["key"])
            anns = (d.get("metadata") or {}).get("annotations") or {}
            delete_policies = {p.strip() for p in str(anns.get("helm.sh/hook-delete-policy", "")).split(",")}
            target = s.get("target") or {}
            is_ephemeral_hook = (
                anns.get("helm.sh/hook") == "pre-install,pre-upgrade"
                and {"hook-succeeded", "hook-failed"} <= delete_policies
                and target.get("creationPolicy") == "Owner"
                and target.get("deletionPolicy") == "Delete"
            )
            kern_db_keys = {prefix("core") + "kern-migration-db", prefix("core") + "kern-node-db"}
            rds_adapters = [
                a for a in ((spec.get("core") or {}).get("adapters") or [])
                if isinstance(a, dict) and a.get("kind") == "schema-pg-rds" and isinstance(a.get("name"), str)
            ]
            enterprise_db_keys = {
                prefix(f"adapter-{a['name']}") + leaf
                for a in rds_adapters
                for leaf in ("enterprise-owner-db", "enterprise-api-db", "catalog-writer-db")
            }
            has_rule_store = isinstance((spec.get("core") or {}).get("ruleStore"), dict)
            rule_store_db_keys = {
                prefix("rule-store") + leaf
                for leaf in (
                    "rule-store-migrator-db",
                    "rule-store-auditor-db",
                    "rs-writer-db",
                    "rs-reader-db",
                    "rs-idp-sync-db",
                    "rs-declass-db",
                    "t6-rs-writer-db",
                    "t6-rs-reader-db",
                    "t6-declass-db",
                    "vertrag-writer-db",
                    "vertrag-reader-db",
                    "receipt-registrar-db",
                    "cohort-publisher-db",
                    "gate-batch-prover-db",
                    "audit-verifikator-db",
                )
            }
            for key in keys:
                rds = ns == "zentrale" and e.get("rdsMaster") and is_ephemeral_hook and master.match(key)
                kern_db = ns == "zentrale" and spec.get("core") is not None and is_ephemeral_hook and key in kern_db_keys
                enterprise_db = ns == "zentrale" and bool(rds_adapters) and is_ephemeral_hook and key in enterprise_db_keys
                rule_store_db = ns == "zentrale" and has_rule_store and is_ephemeral_hook and key in rule_store_db_keys
                if not key.startswith(prefix(ns)) and not rds and not kern_db and not enterprise_db and not rule_store_db:
                    out.append(f"{where}: reads {key} outside {prefix(ns)}")
        elif kind == "PushSecret":
            out += [f"{where}: writes through a {r['kind']}" for r in fremd(list(s.get("secretStoreRefs") or []) + [x.get("storeRef") for x in s.get("dataTo") or []])]
            if s.get("updatePolicy") != "IfNotExists":
                out.append(f"{where}: updatePolicy {s.get('updatePolicy')!r} must be 'IfNotExists' so PushSecret never overwrites existing secrets")
            del_policy = s.get("deletionPolicy")
            if spec.get("lebensdauer") == "dauerhaft" or "wiederaufbauVon" in spec:
                if del_policy != "None":
                    out.append(f"{where}: deletionPolicy {del_policy!r} must be 'None' on a permanent or rebuild installation")
            elif del_policy not in ("None", "Delete"):
                out.append(f"{where}: deletionPolicy {del_policy!r} must be 'None' or 'Delete'")
            keys = [x["remoteKey"] for x in s.get("dataTo") or []]
            keys += [x["match"]["remoteRef"]["remoteKey"] for x in s.get("data") or []]
            for key in keys:
                if not key.startswith(prefix(ns)) or key[len(prefix(ns)):] not in (e.get("uebernahme") or {}).get(ns, []):
                    out.append(f"{where}: writes {key}, which is not an entry of uebernahme.{ns}")
    return out


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    e = yaml.safe_load((HERE / "eingabe" / f"{argv[0]}.yaml").read_text(encoding="utf-8"))
    spec = yaml.safe_load((HERE.parent / "installationen" / f"{argv[0]}.yaml").read_text(encoding="utf-8"))["spec"]
    renders = {path: [d for d in yaml.safe_load_all(pathlib.Path(path).read_text(encoding="utf-8")) if d] for path in argv[1:]}
    docs = [d for ds in renders.values() for d in ds]
    tfs = {p.name: p.read_text(encoding="utf-8") for p in sorted(HERE.glob("*.tf"))}
    host_tf = (HERE.parent / "cell-addons" / "host.tf").read_text(encoding="utf-8")
    out = root_findings(tfs) + input_findings(e) + render_findings(e, spec, docs, host_tf)
    out += [f"{path}: no object of External Secrets in this render, nothing was checked" for path, ds in renders.items()
            if not any(d["kind"] in ESO for d in ds)]
    for line in out:
        print(line)
    print(f"access rules of {argv[0]}: " + ("FAILED" if out else f"ok, {sum(d['kind'] in ESO for d in docs)} objects"))
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
