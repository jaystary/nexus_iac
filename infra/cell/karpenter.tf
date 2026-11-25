# The AWS side of Karpenter for every installation; controller, NodePools and EC2NodeClass come from the host chart.
# This root owns the OIDC provider because it owns the cluster.
# shortcut: no SQS interruption queue, a Spot loss only fails the Pod and retryStrategy repeats it once; add the queue when long-running Pods must drain on a Spot warning.
locals {
  karpenter_oidc          = trimprefix(aws_eks_cluster.cell.identity[0].oidc[0].issuer, "https://")
  karpenter_owned_tag     = "kubernetes.io/cluster/${local.name}"
  karpenter_nodepool_like = { "aws:ResourceTag/karpenter.sh/nodepool" = "*" }
  karpenter_launch_resources = [
    for kind in ["fleet", "instance", "volume", "network-interface", "launch-template", "spot-instances-request"] : "${local.ec2_resource_prefix}:${kind}/*"
  ]
  karpenter_request_owned = {
    "aws:RequestTag/${local.karpenter_owned_tag}" = "owned"
    "aws:RequestTag/eks:eks-cluster-name"         = local.name
  }
  karpenter_request_nodepool_like = { "aws:RequestTag/karpenter.sh/nodepool" = "*" }
}

# No thumbprint list: AWS validates the EKS issuer itself.
resource "aws_iam_openid_connect_provider" "host" {
  url            = aws_eks_cluster.cell.identity[0].oidc[0].issuer
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "karpenter" {
  name                 = "${local.name}-karpenter"
  permissions_boundary = aws_iam_policy.karpenter_boundary.arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = aws_iam_openid_connect_provider.host.arn }
      Condition = {
        StringEquals = {
          "${local.karpenter_oidc}:sub" = "system:serviceaccount:karpenter:karpenter"
          "${local.karpenter_oidc}:aud" = "sts.amazonaws.com"
        }
      }
    }]
  })
}

# The documented controller policy of Karpenter 1.15.0 without interruption queue, zonal shift and instance profile management,
# narrowed to this installation's subnets, security group and instance profile.
locals {
  karpenter_statements = [
    {
      Sid    = "AllowScopedEC2InstanceAccessActions"
      Effect = "Allow"
      Action = ["ec2:RunInstances", "ec2:CreateFleet"]
      Resource = [
        "arn:aws:ec2:${local.spec.region}::image/*",
        "arn:aws:ec2:${local.spec.region}::snapshot/*",
        # Only this installation's network: the cluster security group and the private subnets, never another VPC's.
        "${local.ec2_resource_prefix}:security-group/${aws_eks_cluster.cell.vpc_config[0].cluster_security_group_id}",
        aws_subnet.private[0].arn,
        aws_subnet.private[1].arn,
        "${local.ec2_resource_prefix}:capacity-reservation/*",
        "${local.ec2_resource_prefix}:placement-group/*",
      ]
    },
    {
      Sid      = "AllowScopedEC2LaunchTemplateAccessActions"
      Effect   = "Allow"
      Action   = ["ec2:RunInstances", "ec2:CreateFleet"]
      Resource = "${local.ec2_resource_prefix}:launch-template/*"
      Condition = {
        StringEquals = { "aws:ResourceTag/${local.karpenter_owned_tag}" = "owned" }
        StringLike   = local.karpenter_nodepool_like
      }
    },
    {
      Sid      = "AllowScopedEC2InstanceActionsWithTags"
      Effect   = "Allow"
      Action   = ["ec2:RunInstances", "ec2:CreateFleet", "ec2:CreateLaunchTemplate"]
      Resource = local.karpenter_launch_resources
      Condition = {
        StringEquals = local.karpenter_request_owned
        StringLike   = local.karpenter_request_nodepool_like
      }
    },
    {
      Sid      = "AllowScopedResourceCreationTagging"
      Effect   = "Allow"
      Action   = "ec2:CreateTags"
      Resource = local.karpenter_launch_resources
      Condition = {
        StringEquals = merge(local.karpenter_request_owned, { "ec2:CreateAction" = ["RunInstances", "CreateFleet", "CreateLaunchTemplate"] })
        StringLike   = local.karpenter_request_nodepool_like
      }
    },
    {
      Sid      = "AllowScopedResourceTagging"
      Effect   = "Allow"
      Action   = "ec2:CreateTags"
      Resource = "${local.ec2_resource_prefix}:instance/*"
      Condition = {
        StringEquals                = { "aws:ResourceTag/${local.karpenter_owned_tag}" = "owned" }
        StringLike                  = local.karpenter_nodepool_like
        StringEqualsIfExists        = { "aws:RequestTag/eks:eks-cluster-name" = local.name }
        "ForAllValues:StringEquals" = { "aws:TagKeys" = ["eks:eks-cluster-name", "karpenter.sh/nodeclaim", "Name"] }
      }
    },
    {
      Sid    = "AllowScopedDeletion"
      Effect = "Allow"
      Action = ["ec2:TerminateInstances", "ec2:DeleteLaunchTemplate"]
      Resource = [
        "${local.ec2_resource_prefix}:instance/*",
        "${local.ec2_resource_prefix}:launch-template/*",
      ]
      Condition = {
        StringEquals = { "aws:ResourceTag/${local.karpenter_owned_tag}" = "owned" }
        StringLike   = local.karpenter_nodepool_like
      }
    },
    {
      Sid       = "AllowPassingInstanceRole"
      Effect    = "Allow"
      Action    = "iam:PassRole"
      Resource  = aws_iam_role.node.arn
      Condition = { StringEquals = { "iam:PassedToService" = "ec2.amazonaws.com" } }
    },
    {
      Sid      = "AllowAPIServerEndpointDiscovery"
      Effect   = "Allow"
      Action   = "eks:DescribeCluster"
      Resource = aws_eks_cluster.cell.arn
    },
    {
      Sid    = "AllowRegionalReadActions"
      Effect = "Allow"
      Action = [
        "ec2:DescribeCapacityReservations",
        "ec2:DescribeImages",
        "ec2:DescribeInstances",
        "ec2:DescribeInstanceStatus",
        "ec2:DescribeInstanceTypeOfferings",
        "ec2:DescribeInstanceTypes",
        "ec2:DescribeLaunchTemplates",
        "ec2:DescribePlacementGroups",
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeSpotPriceHistory",
        "ec2:DescribeSubnets",
      ]
      Resource  = "*"
      Condition = { StringEquals = { "aws:RequestedRegion" = local.spec.region } }
    },
    {
      Sid      = "AllowSSMReadActions"
      Effect   = "Allow"
      Action   = "ssm:GetParameter"
      Resource = "arn:aws:ssm:${local.spec.region}::parameter/aws/service/*"
    },
    {
      Sid      = "AllowPricingReadActions"
      Effect   = "Allow"
      Action   = "pricing:GetProducts"
      Resource = "*"
    },
    {
      Sid      = "AllowInstanceProfileList"
      Effect   = "Allow"
      Action   = "iam:ListInstanceProfiles"
      Resource = "*"
    },
    {
      Sid    = "AllowInstanceProfileRead"
      Effect = "Allow"
      Action = "iam:GetInstanceProfile"
      # Declared instance profile plus Karpenter v1.15.0's legacy generated profile name (<clusterName>_<hash>,
      # pkg/apis/v1/ec2nodeclass.go LegacyInstanceProfileName), which EC2NodeClass finalization unconditionally checks
      # with iam:GetInstanceProfile expecting NoSuchEntity rather than 403 AccessDenied.
      Resource = [
        aws_iam_instance_profile.karpenter_node.arn,
        "arn:aws:iam::${local.spec.account}:instance-profile/${local.name}_*",
      ]
    },
    {
      Sid      = "AllowCellVolumeKey"
      Effect   = "Allow"
      Action   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
      Resource = local.installation_ebs_key.arn
    },
    {
      Sid       = "AllowCellVolumeKeyGrants"
      Effect    = "Allow"
      Action    = "kms:CreateGrant"
      Resource  = local.installation_ebs_key.arn
      Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" } }
    },
  ]
}

resource "aws_iam_role_policy" "karpenter" {
  name   = "karpenter-controller"
  role   = aws_iam_role.karpenter.name
  policy = jsonencode({ Version = "2012-10-17", Statement = local.karpenter_statements })
}

# The same ceiling as the other roles of this root: the controller's statements, and nothing outside the region but the
# global IAM reads and the price list.
resource "aws_iam_policy" "karpenter_boundary" {
  name = "${local.name}-karpenter-boundary"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(local.karpenter_statements, [
      merge(local.eks_regional_deny, { NotAction = ["iam:GetInstanceProfile", "iam:ListInstanceProfiles", "iam:PassRole", "pricing:GetProducts"] }),
    ])
  })
}

# The existing node role already has its EC2_LINUX access entry; a fixed profile saves Karpenter any profile rights.
resource "aws_iam_instance_profile" "karpenter_node" {
  name = "${local.name}-karpenter-node"
  role = aws_iam_role.node.name
}

# Spot launches decrypt the root volume key as this service-linked role, which the key policy does not name.
resource "aws_kms_grant" "spot_volumes" {
  name              = "${local.name}-ec2-spot"
  key_id            = local.installation_ebs_key.arn
  grantee_principal = "arn:aws:iam::${local.spec.account}:role/aws-service-role/spot.amazonaws.com/AWSServiceRoleForEC2Spot"
  operations        = ["Decrypt", "Encrypt", "GenerateDataKey", "GenerateDataKeyWithoutPlaintext", "CreateGrant", "DescribeKey", "ReEncryptFrom", "ReEncryptTo"]
}
