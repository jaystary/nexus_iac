# SPIRE trust root (`infra/spire`)

Each installation runs its own SPIRE trust root (specification sections 4.5 and 6.5). One declarative writer owns the
in-cluster workloads (`infra/host/chart/vorlagen/spire/application.yaml`, synced by Argo CD) and one OpenTofu root owns
the AWS backup resources (`infra/spire/aws/`).

## What runs

- **In the cluster (host chart, `vorlagen/spire/`):** the hardened upstream chart `spiffe/helm-charts-hardened` `spire`
  0.31.0 from the installation's ECR mirror by digest (`infra/spiegel/images.txt`), with CRDs in
  `vorlagen/spire/crds.yaml` and chart hooks off.
  - `spire-server` 1.16.0: 1 replica (`sqlite3` datastore and `disk` key manager on a 1 GiB `gp3-retain` PVC
    `spire-data-spire-server-0`, encrypted with the installation's EBS KMS key).
  - `spire-controller-manager` 0.8.1: sidecar reconciling classless `ClusterSPIFFEID` objects for the workspace layer.
  - `spire-agent` 1.16.0: DaemonSet on every node (`tolerations: [{operator: Exists}]`) with `rebootstrap_mode = "never"`
    so an agent never silently trusts a different trust root after storage loss.
  - `spiffe-csi-driver` 0.3.0: DaemonSet and ephemeral `CSIDriver/csi.spiffe.io`.
  - Public trust bundle: published by `spire-server` into ConfigMap `spire/spire-bundle` under key `bundle.crt` (PEM,
    matched by `spire-agent.trustBundleFormat: pem`).
- **In AWS (`infra/spire/aws/`):** an AWS Data Lifecycle Manager (DLM) policy taking hourly snapshots (48 retained) of
  the SPIRE server volume, plus its minimal execution IAM role and permissions boundary. Because DLM ORs `target_tags`
  across the account, `StorageClass/gp3-retain` (`infra/host/chart/vorlagen/speicher/speicherklassen.yaml`) tags each
  volume with `fabrik.example.org/installation-pvc = <installation>/<namespace>/<pvc>` via `tagSpecification_1`, and DLM
  targets only `fabrik.example.org/installation-pvc = <installation>/spire/spire-data-spire-server-0` so it never
  touches Cell 01 or another installation in the same AWS account. The execution role:
  - narrows `ec2:CreateSnapshot` on volumes to `fabrik.example.org/installation`, `fabrik.example.org/installation-pvc`,
    `kubernetes.io/created-for/pvc/namespace = spire`, and `kubernetes.io/created-for/pvc/name = spire-data-spire-server-0`;
  - narrows `ec2:CreateSnapshot` and `ec2:CreateTags` on snapshots to `aws:RequestTag/fabrik.example.org/installation`
    (with `ec2:CreateAction = CreateSnapshot` on `CreateTags`) so the role cannot mutate tags on foreign snapshots
    *(proposal: `tagSpecification_1` interpolation and the snapshot creation/tagging IAM conditions are proven by the
    first DLM tick in B2)*;
  - grants KMS snapshot encryption/decryption (`kms:ViaService = ec2.<region>.amazonaws.com`) on the installation's
    EBS KMS key (`ebs_kms_key_arn` from `infra/cell`) only;
  - narrows `ec2:DeleteSnapshot` to snapshots tagged with the policy ID, installation tag, and trust-domain tag (with
    the permissions boundary enforcing installation and trust-domain tags).
  `aws_kms_key.secrets` stays disabled with `prevent_destroy = true` and is excluded (`-exclude`) from every destroy run
  in `terragrunt.hcl`, so no KMS key is ever deleted.
- **Outputs of `infra/spire/aws/`:** `trust_domain`, `bundle_configmap` (`spire/spire-bundle`), `dlm_policy_id`.

## Configuration and rollout

Inputs come from `infra/installationen/<installation>.yaml`:

- `spec.trustDomain` (required for permanent installations; disposable rebuilds inherit their owner's)
- `spec.spireSchluessel` (optional, default and only active value `disk` under single-server decision 4)

Roll out after `infra/cell` as part of `make ausrollen INSTALLATION=<installation>`, or alone:

```sh
TG_FILTER=./infra/spire/aws make ausrollen-plan INSTALLATION=<installation>
TG_FILTER=./infra/spire/aws make ausrollen INSTALLATION=<installation>
```

The offline data-loss guard runs in `make pre-ci`:

```sh
python3 infra/spire/aws/destroy_exclude_test.py
```

## Backup, restore, and probe teardown

DLM takes crash-consistent hourly snapshots of the live SQLite `gp3-retain` EBS volume and keeps the latest 48
(SQLite recovers from its journal/WAL on restart, and `spire-controller-manager` reconciles `ClusterSPIFFEID` entries).
Existing X.509 SVIDs stay valid until expiry (chart default `default_x509_svid_ttl` 4 h; upstream server default 1 h,
CA TTL 24 h); a restore should complete before workload SVIDs expire. The exact restore procedure — tagging any
pre-existing SPIRE volume that predates `tagSpecification_1`, pausing Argo CD auto-sync, deleting pod `spire-server-0`
and PVC `spire-data-spire-server-0`, untagging the retired volume immediately, importing the newest DLM snapshot with
`deletionPolicy: Retain`, creating the restored PVC, restarting the server, running `kubectl -n spire rollout restart
ds/spire-agent` so agents clear their `emptyDir` state and re-attest cleanly under `rebootstrap_mode = "never"`,
re-enabling sync, and verifying identical `spire/spire-bundle` fingerprint and SVID renewal — is listed in
[`tools/ausrollen/ausserhalb-iac.md`](../../tools/ausrollen/ausserhalb-iac.md) under B2.

Destroying a throw-away probe's DLM policy does not delete snapshots already taken; every SPIRE DLM snapshot carries
`fabrik.example.org/installation`, so `Teardown of an installation` step `4` in
[`tools/ausrollen/ausserhalb-iac.md`](../../tools/ausrollen/ausserhalb-iac.md) deletes them after `make abbauen`, and
the EBS CSI role's `ebs_restore` policy (`infra/cell/speicher.tf`) covers creating the restored volume from them.

## Upgrade order

SPIRE Servers must be upgraded before SPIRE Agents, and each upgrade is limited to a jump of at most one minor version
(upstream SPIRE `doc/upgrading.md` at `v1.16.0`). When bumping the SPIRE pin in `infra/spiegel/images.txt` and
`infra/host/chart/vorlagen/spire/application.yaml`, advance by at most one minor version at a time and roll
`spire-server` first (wait until `pod/spire-server-0` is `Ready` on the new version) before updating the `spire-agent`
image digest and rolling the agent DaemonSet.

## Mode C operation

The OpenTofu root, DLM schedule, Argo CD Application, and restore procedure are deterministic and require no model.
`rebootstrap_mode = "never"` fails closed if the server ever starts with an empty datastore instead of a restored
snapshot, preventing silent trust-root replacement.
