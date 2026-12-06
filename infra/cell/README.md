# infra/cell: the host of an installation

The OpenTofu root of one installation's AWS base and host cluster ([`docs/SPEC.md`](../../docs/SPEC.md) 4.1, 4.3, 4.9).
The workspace is the installation's name; every value comes from its manifest
[`infra/installationen/<installation>.yaml`](../installationen/README.md). No name stands in the code
(`no_name_literals_test.py`). The directory keeps the name of the starting material.

## What it writes

- **Network** (`netz.tf`): a VPC with two private subnets and one public subnet, an internet gateway, one NAT instance
  (`spec.natTyp`), the S3 gateway endpoint. Nothing inbound.
- **Cluster** (`eks.tf`): EKS at `spec.kubernetes.minor` with a private endpoint and `API` authentication; an access entry
  with `AmazonEKSClusterAdminPolicy` for each `spec.zugang.admins` (the deploy identity) and for
  `spec.zugang.breakGlassRole`; the add-ons `vpc-cni`, `kube-proxy`, `coredns`, `eks-pod-identity-agent`,
  `aws-ebs-csi-driver` with its snapshotter, `snapshot-controller` and `cert-manager`, each at
  `spec.kubernetes.addons.<key>`. The network policy agent of `vpc-cni` is off from birth on purpose: Cilium, chained
  to it by `infra/cell-addons`, is the one enforcer, and a fresh installation holds no network policy before Cilium
  comes. `vpc-cni` assigns /28 prefixes (`ENABLE_PREFIX_DELEGATION`, `WARM_PREFIX_TARGET=1`), so EKS gives every node
  of both groups 110 pods instead of its ENI arithmetic. `spec.netz.cni: eni` is refused by a precondition: ENI mode is not built, and without it the nodes would join
  without a CNI.
- **Nodes** (`eks.tf`, `steuerung.tf`): the managed node groups `system-ondemand` (`spec.systemKnoten` nodes of the size
  class, untainted; every base pod that is not a DaemonSet selects it by `eks.amazonaws.com/nodegroup`, and so do the
  EKS add-ons' controllers, `docs/SPEC.md` 4.1) and `steuerung-ondemand` (`spec.knoten.steuerung`, label and `NoSchedule` taint
  `<spec.workspaces.labelPrefix>/pool=steuerung`). Both launch templates carry IMDSv2 with hop limit 1, a root volume
  under the installation's key, and the kubelet `podPidsLimit` of `spec.knoten.podPidsLimit` in an AL2023 `NodeConfig`.
  Both groups follow `spec.kubernetes.minor` and `nodeRelease`. Limit: a change of `spec.knoten.steuerung.typ` (or of the
  system size class) replaces its node group, and the fixed group names let the provider only delete the old group
  before it creates the new one: the Stream control planes are down until the new node is ready. Other tools read
  the names `system-ondemand` and `steuerung-ondemand` (`infra/tunnel.sh`, `infra/installationen/schlaf.py`), so a name
  prefix with `create_before_destroy` is a change of its own.
- **Karpenter's AWS side** (`karpenter.tf`): the cluster's OIDC provider, the controller role for the service account
  `karpenter/karpenter` under a permissions boundary (its own statements, nothing outside the region but IAM reads and
  the price list), launching only into the installation's private subnets and cluster security group with its own
  instance profile (read-only `iam:GetInstanceProfile` covers both that declared profile and Karpenter v1.15.0's
  legacy `<installation>_*` cleanup check during `EC2NodeClass` finalization), the node instance profile, the grant
  for Spot root volumes. The controller, the NodePools and the `EC2NodeClass` objects come from the host chart.
- **Storage** (`speicher.tf`): the installation's KMS key and the EBS CSI role with its boundary, limited to volumes
  and snapshots that carry the installation tag.
- **Registry** (`spiegel.tf`): with `spec.registry.art: eigen`, one repository `<pfad>spiegel/<image>` per line of
  [`infra/spiegel/images.txt`](../spiegel/images.txt), `<pfad>paket/host-chart`, `<pfad>paket/observability`, and
  immutable own-artifact repositories (`nexus-workspaces/*`, `nexus-v2/*`, plus `spec.core`-gated `nexus-enterprise/*`
  and `nexus-decision-intelligence/*`, `spec.components.normen`-gated `nexus-normen/*`, and `spec.kosten`-gated
  `nexus-iac/kosten-publisher`, all excluded from the CodeBuild push policy and explicitly denied by its permissions
  boundary), tags immutable. The output
  `registry` is the ECR host with `spec.registry.pfad` (a throw-away rebuild takes its owner's path). The repositories
  carry no `prevent_destroy`, so a line retired from the mirror list is an ordinary plan and apply. An installation
  with an end deletes them with their images (`force_delete`); for a permanent one AWS refuses to delete a repository
  that still holds images, which a person deletes first ([A1 step 8](../../tools/ausrollen/ausserhalb-iac.md)).
  Beside them the CodeBuild project `<installation>-spiegel`, its role, log group and security group: `make spiegel`
  starts it, and it copies the lines of the list inside AWS, out through the NAT instance (`docs/SPEC.md` 4.9).
- **Cost export** (`kosten.tf`): a CUR 2.0 export of this installation's lines into its own bucket; none in an account
  whose file says `kontoObjekte: vorhanden`, where the cost report belongs to another repository.

## Start

This unit alone, from the repository root: `TG_FILTER=./infra/cell make ausrollen-plan|ausrollen|abbauen-plan|abbauen
INSTALLATION=<installation>`; without `TG_FILTER` the make targets run every unit of the installation. The unit
[`terragrunt.hcl`](terragrunt.hcl) sets backend, workspace and data directory. A destroy, `plan -destroy` and
`apply -destroy` exclude the KMS keys (`aws_kms_key.ebs`, `aws_kms_key.ebs_disposable`); `prevent_destroy` holds the
permanent key in every other plan.

## Outputs

`cluster_name`, `oidc_issuer_url`, `private_subnet_cidrs`, `api_service_ip`, `ebs_kms_key_arn`, `node_role_name`,
`registry` and `steuerung_selector` are what `installation.yaml` is computed from. `cluster`, `ebs_key_arn`,
`karpenter_subnet_id`, `nat_instance`, `betrieb`, `kosten` and `cell_identity` stay for the roots and checks that read
them today.

## Versions

`spec.kubernetes.minor` is the cluster's minor. Each add-on version and the node image release are required keys of the
manifest, read from AWS when they are pinned:

```sh
aws eks describe-addon-versions --kubernetes-version <minor> --addon-name <add-on> \
  --query 'addons[0].addonVersions[].[addonVersion,compatibilities[0].defaultVersion]' --output text
aws ssm get-parameter --query Parameter.Value --output text \
  --name /aws/service/eks/optimized-ami/<minor>/amazon-linux-2023/arm64/standard/recommended/release_version
```

The first command prints every version for the minor; the line ending in `True` is AWS's default. A version is taken
when its upstream release is at least 7 days old; the node release when its release notes in `awslabs/amazon-eks-ami`
are. A missing key stops the plan: EKS never picks a version nobody pinned.

## Without a model

No step of this root needs a model.
