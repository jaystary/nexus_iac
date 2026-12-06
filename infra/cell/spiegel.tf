# ECR: one mirror repository per listed image, which make spiegel fills by digest, and paket/ for what this repository
# delivers itself, the host chart and the observability chart. Tags are immutable in both.

locals {
  spiegel = [
    for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l)
    if trimspace(l) != "" && !startswith(trimspace(l), "#")
  ]
  # regex fails the plan on a line without tag and digest, so nothing unpinned gets a repository.
  spiegel_repos = toset([for i in local.spiegel : "spiegel/${regex("^([^@]+):[^:/@]+@sha256:[0-9a-f]{64}$", i)[0]}"])
  # The cost ledger's publisher, built from ledger/Dockerfile by hand (tools/ausrollen/ausserhalb-iac.md, Issue #86).
  kosten_abbild = local.kosten ? ["spiegel/nexus-iac/kosten-publisher"] : []
  # Enterprise and decision-intelligence OCI artifacts built from nexus-enterprise and nexus-decision-intelligence
  # until published to an upstream registry (SPEC 4.9); created strictly when spec.core is declared.
  core_enterprise_repos = [
    "spiegel/nexus-enterprise/charts/werkbank",
    "spiegel/nexus-enterprise/charts/intake-broker",
    "spiegel/nexus-enterprise/werkbank-bff",
    "spiegel/nexus-enterprise/werkbank-spa",
    "spiegel/nexus-enterprise/mcp",
    "spiegel/nexus-enterprise/schedule-ticker",
    "spiegel/nexus-enterprise/intake-broker",
    "spiegel/nexus-enterprise/dokument-leser",
  ]
  core_di_repos = [
    "spiegel/nexus-decision-intelligence/charts/nexus-di",
    "spiegel/nexus-decision-intelligence/nexus-di-gateway",
    "spiegel/nexus-decision-intelligence/nexus-di-verifier",
    "spiegel/nexus-decision-intelligence/nexus-di-distiller",
    "spiegel/nexus-decision-intelligence/nexus-di-lab",
    "spiegel/nexus-decision-intelligence/nexus-di-renderer",
    "spiegel/nexus-decision-intelligence/nexus-di-ui",
  ]
  ecr_repos = setunion(local.spiegel_repos, concat([
    "paket/host-chart",
    "paket/observability",
    # Workspace-layer OCI artifacts built from nexus-workspaces until published to an upstream registry (SPEC 4.9).
    "spiegel/nexus-workspaces/charts/installation",
    "spiegel/nexus-workspaces/charts/boundary",
    "spiegel/nexus-workspaces/charts/terminal-workbench",
    "spiegel/nexus-workspaces/workspace-controller",
    "spiegel/nexus-workspaces/terminal-workbench",
    "spiegel/nexus-workspaces/desktop-workbench",
    "spiegel/nexus-workspaces/terminal-session-codex",
    # Kernel OCI artifacts built from nexus_v2 until published to an upstream registry (SPEC 4.11, Issue #13).
    "spiegel/nexus-v2/charts/nexus-kernel",
    "spiegel/nexus-v2/kernel-node",
  ], try(local.spec.core, null) != null ? concat(["spiegel/nexus-workspaces/charts/adapter", "spiegel/nexus-workspaces/charts/scheduler", "spiegel/nexus-v2/schema-pg-adapter", "spiegel/nexus-normen/rule-store-ddl"], local.core_enterprise_repos, local.core_di_repos) : [], try(local.spec.components.normen, null) != null ? ["spiegel/nexus-normen/charts/normen", "spiegel/nexus-normen/normen-api", "spiegel/nexus-normen/normen-intake"] : [], local.kosten_abbild))
  # The base every image and chart reference starts with: the ECR host and the installation's pfad, without a trailing slash.
  registry = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${local.ecr_praefix}", "/")
}

resource "aws_ecr_repository" "spiegel" {
  for_each             = local.registry_eigen ? local.ecr_repos : toset([])
  name                 = "${local.ecr_praefix}${each.key}"
  image_tag_mutability = "IMMUTABLE"
  # The repositories are the installation's own (pfad), and a line retired from images.txt is an ordinary plan, so no
  # prevent_destroy: a throw-away installation deletes them with their images; for a permanent one AWS refuses to delete a
  # repository that still holds images, until a person deletes them (tools/ausrollen/ausserhalb-iac.md, A1 step 8).
  force_delete = local.endet
  image_scanning_configuration {
    scan_on_push = true
  }
}

# The history limit is spec.ecrHistorie; the rules live in infra/ecr-historie.tftpl.
resource "aws_ecr_lifecycle_policy" "history" {
  for_each   = aws_ecr_repository.spiegel
  repository = each.value.name
  policy     = templatefile("${path.module}/../ecr-historie.tftpl", { spec = local.spec })
}

output "registry" {
  value = local.registry
}

# The copy of make spiegel runs here, inside AWS, so the bytes never pass the operator's machine (docs/SPEC.md 4.9). The
# project holds the list it copies; its build refuses a list whose hash is not the checkout's.
locals {
  crane = one([for t in jsondecode(file("${path.module}/../../tools/toolchain/versions.json")).tools : t if t.name == "crane"]).platforms.linux_arm64
  # The private subnets egress through the NAT instance: Docker Hub counts its anonymous pulls per address, and the
  # shared addresses of CodeBuild outside a VPC run into that limit.
  spiegel_subnetze = [for s in aws_subnet.private : s.arn]
  spiegel_projekt  = "${local.name}-spiegel"
  spiegel_ecr      = "arn:aws:ecr:${local.spec.region}:${local.spec.account}:repository/${local.ecr_praefix}"
  # One ARN per repository of a line of images.txt: the installation's own artifacts under spiegel/ (nexus-workspaces,
  # nexus-v2, nexus-iac, nexus-normen, nexus-enterprise, nexus-decision-intelligence) are not the build's to write.
  spiegel_push    = [for r in sort(tolist(local.spiegel_repos)) : "${local.spiegel_ecr}${r}"]
  spiegel_eigene  = [for r in ["nexus-workspaces", "nexus-v2", "nexus-iac", "nexus-normen", "nexus-enterprise", "nexus-decision-intelligence"] : "${local.spiegel_ecr}spiegel/${r}/*"]
  spiegel_ecr_tun = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage"]
  # The rest of the role's rights, in the form of the CodeBuild guide (Using identity-based policies for AWS CodeBuild,
  # "Allow CodeBuild access to AWS services required to create a VPC network interface", read 2026-11-26). CodeBuild checks
  # the role before it creates an interface, so creating and deleting interfaces cannot be scoped to a resource or a
  # condition; only this project takes the role, and its build calls no EC2 API (docs/SPEC.md 4.9).
  # Lists over the resources' splat, so nothing here is read where the installation has no project.
  spiegel_statements = [
    { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
    { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = [for a in aws_cloudwatch_log_group.spiegel[*].arn : "${a}:*"] },
    {
      Effect   = "Allow"
      Action   = ["ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface", "ec2:DescribeDhcpOptions", "ec2:DescribeNetworkInterfaces", "ec2:DescribeSecurityGroups", "ec2:DescribeSubnets", "ec2:DescribeVpcs"]
      Resource = "*"
    },
    {
      Effect    = "Allow"
      Action    = ["ec2:CreateNetworkInterfacePermission"]
      Resource  = "arn:aws:ec2:${local.spec.region}:${local.spec.account}:network-interface/*"
      Condition = { StringEquals = { "ec2:AuthorizedService" = "codebuild.amazonaws.com" }, ArnEquals = { "ec2:Subnet" = local.spiegel_subnetze } }
    },
    merge(local.eks_regional_deny, { Action = ["*"] }),
  ]
}

resource "aws_cloudwatch_log_group" "spiegel" {
  count             = local.registry_eigen ? 1 : 0
  name              = "/aws/codebuild/${local.spiegel_projekt}"
  retention_in_days = 30 # (proposal) long enough to read a bring-up's mirror log afterwards
}

# The role's rights: the exact repositories of the list. Inline, because a managed policy holds at most 6,144 characters
# and the ARNs of a long installation path and a growing list come near that.
resource "aws_iam_role_policy" "spiegel" {
  count  = local.registry_eigen ? 1 : 0
  name   = "spiegel"
  role   = aws_iam_role.spiegel[0].name
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.spiegel_statements, [{ Effect = "Allow", Action = local.spiegel_ecr_tun, Resource = local.spiegel_push }]) })
}

# The ceiling, as for the other roles of this root: the same rights over the installation's spiegel/ without its own
# artifacts, which it denies.
resource "aws_iam_policy" "spiegel_boundary" {
  count = local.registry_eigen ? 1 : 0
  name  = "${local.name}-spiegel-boundary"
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.spiegel_statements, [
    { Effect = "Allow", Action = local.spiegel_ecr_tun, Resource = "${local.spiegel_ecr}spiegel/*" },
    { Effect = "Deny", Action = local.spiegel_ecr_tun, Resource = local.spiegel_eigene },
  ]) })
}

resource "aws_iam_role" "spiegel" {
  count = local.registry_eigen ? 1 : 0
  name  = local.spiegel_projekt
  # Only this project may take the role; its ARN is built from the name, so the role does not wait for the project.
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "codebuild.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.spec.account }
        ArnLike      = { "aws:SourceArn" = "arn:aws:codebuild:${local.spec.region}:${local.spec.account}:project/${local.spiegel_projekt}" }
      }
    }]
  })
  permissions_boundary = aws_iam_policy.spiegel_boundary[0].arn
}

resource "aws_security_group" "spiegel" {
  count       = local.registry_eigen ? 1 : 0
  name        = "${local.name}-spiegel"
  description = "Mirror copy: HTTPS out to the source registries and ECR, nothing in"
  vpc_id      = aws_vpc.cell.id
  egress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_codebuild_project" "spiegel" {
  count         = local.registry_eigen ? 1 : 0
  name          = local.spiegel_projekt
  description   = "Copies infra/spiegel/images.txt by digest into the installation's ECR (make spiegel)"
  service_role  = aws_iam_role.spiegel[0].arn
  build_timeout = 60 # minutes (proposal): the slowest bring-up's copy through the operator's machine took 52
  # One copy at a time: two runs over one list copy the same image twice.
  concurrent_build_limit = 1
  source {
    type      = "NO_SOURCE"
    buildspec = file("${path.module}/../spiegel/buildspec.yml")
  }
  artifacts {
    type = "NO_ARTIFACTS"
  }
  environment {
    type         = "ARM_CONTAINER"
    compute_type = "BUILD_GENERAL1_SMALL"
    image        = "aws/codebuild/amazonlinux-aarch64-standard:3.0"
    environment_variable {
      name  = "REGISTRY"
      value = local.registry
    }
    # Space-separated: no reference holds a space.
    environment_variable {
      name  = "LISTE"
      value = join(" ", local.spiegel)
    }
    environment_variable {
      name  = "CRANE_URL"
      value = local.crane.url
    }
    environment_variable {
      name  = "CRANE_SHA256"
      value = local.crane.sha256
    }
    environment_variable {
      name  = "PARALLEL"
      value = "4" # (proposal) workers over the list, each line taken by exactly one
    }
  }
  vpc_config {
    vpc_id             = aws_vpc.cell.id
    subnets            = aws_subnet.private[*].id
    security_group_ids = [aws_security_group.spiegel[0].id]
  }
  logs_config {
    cloudwatch_logs {
      group_name = aws_cloudwatch_log_group.spiegel[0].name
    }
  }
  depends_on = [aws_iam_role_policy.spiegel]
}

output "spiegel_projekt" {
  value = one(aws_codebuild_project.spiegel[*].name)
}
