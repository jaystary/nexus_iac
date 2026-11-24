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
  `spec.kubernetes.addons.<key>`. The network policy agent of `vpc-cni` is off, because Cilium, chained to it by
  `infra/cell-addons`, enforces policy; with `spec.netz.cni: eni` the add-on `vpc-cni` is not created.
- **Nodes** (`eks.tf`, `steuerung.tf`): the managed node groups `system-ondemand` (`spec.systemKnoten` nodes of the size
  class, untainted) and `steuerung-ondemand` (`spec.knoten.steuerung`, label and `NoSchedule` taint
  `<spec.workspaces.labelPrefix>/pool=steuerung`). Both launch templates carry IMDSv2 with hop limit 1, a root volume
  under the installation's key, and the kubelet `podPidsLimit` of `spec.knoten.podPidsLimit` in an AL2023 `NodeConfig`.
- **Karpenter's AWS side** (`karpenter.tf`): the cluster's OIDC provider, the controller role for the service account
  `karpenter/karpenter`, the node instance profile, the grant for Spot root volumes. The controller, the NodePools and
  the `EC2NodeClass` objects come from the host chart.
- **Storage** (`speicher.tf`): the installation's KMS key and the EBS CSI role with its boundary, limited to volumes
  and snapshots that carry the installation tag.
- **Registry** (`spiegel.tf`): with `spec.registry.art: eigen`, one repository `<pfad>spiegel/<image>` per line of
  [`infra/spiegel/images.txt`](../spiegel/images.txt) and `<pfad>paket/host-chart`, tags immutable. The output
  `registry` is the ECR host with `spec.registry.pfad`. A throw-away installation deletes its repositories with their
  images at its teardown; a permanent one never deletes a repository that still holds images.
- **Cost export** (`kosten.tf`): a CUR 2.0 export of this installation's lines into its own bucket; none in an account
  whose file says `kontoObjekte: vorhanden`, where the cost report belongs to another repository.

## Start

`INSTALLATION=<installation> terragrunt plan|apply` in this directory, or the make targets of the repository for every
unit. The unit [`terragrunt.hcl`](terragrunt.hcl) sets backend, workspace and data directory. A destroy excludes the KMS
keys (`aws_kms_key.ebs`, `aws_kms_key.ebs_disposable`); `prevent_destroy` holds the permanent key in every other plan.

## Outputs

`cluster_name`, `oidc_issuer_url`, `private_subnet_cidrs`, `api_service_ip`, `ebs_kms_key_arn`, `node_role_name`,
`registry` and `steuerung_selector` are what `installation.yaml` is computed from. `cluster`, `ebs_key_arn`,
`karpenter_subnet_id`, `nat_instance`, `betrieb`, `kosten` and `cell_identity` stay for the roots and checks that read
them today.

## Versions

`spec.kubernetes.minor` is the cluster's minor. Each add-on version and the node image release are keys of the manifest,
read from AWS when they are pinned:

```sh
aws eks describe-addon-versions --kubernetes-version <minor> --addon-name <add-on> \
  --query 'addons[0].addonVersions[].[addonVersion,compatibilities[0].defaultVersion]' --output text
aws ssm get-parameter --query Parameter.Value --output text \
  --name /aws/service/eks/optimized-ami/<minor>/amazon-linux-2023/arm64/standard/recommended/release_version
```

The first command prints every version for the minor; the line ending in `True` is AWS's default. A key that is absent leaves the choice to EKS: its default version for the minor at creation, which later plans keep.

## Without a model

No step of this root needs a model.
