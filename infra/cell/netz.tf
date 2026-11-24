# Network layer, test variant (spec 05 Schritt 1): private subnets, egress through one NAT instance.

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, 2)
}

resource "aws_vpc" "cell" {
  cidr_block           = local.spec.netz.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = local.name }
}

# EKS needs subnets in two AZs; the node runs in the first one only.
resource "aws_subnet" "private" {
  count             = 2
  vpc_id            = aws_vpc.cell.id
  availability_zone = local.azs[count.index]
  cidr_block        = cidrsubnet(local.spec.netz.cidr, 4, count.index)
  tags              = { Name = "${local.name}-private-${local.azs[count.index]}" }
}

resource "aws_subnet" "nat" {
  vpc_id            = aws_vpc.cell.id
  availability_zone = local.azs[0]
  cidr_block        = cidrsubnet(local.spec.netz.cidr, 8, 255)
  tags              = { Name = "${local.name}-nat" }
}

resource "aws_internet_gateway" "cell" {
  vpc_id = aws_vpc.cell.id
  tags   = { Name = local.name }
}

resource "aws_route_table" "nat" {
  vpc_id = aws_vpc.cell.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.cell.id
  }
  tags = { Name = "${local.name}-nat" }
}

resource "aws_route_table_association" "nat" {
  subnet_id      = aws_subnet.nat.id
  route_table_id = aws_route_table.nat.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.cell.id
  route {
    cidr_block           = "0.0.0.0/0"
    network_interface_id = aws_instance.nat.primary_network_interface_id
  }
  tags = { Name = "${local.name}-private" }
}

resource "aws_route_table_association" "private" {
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# Free; keeps ECR image layers (served from S3) off the NAT instance.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.cell.id
  service_name      = "com.amazonaws.${local.spec.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  tags              = { Name = "${local.name}-s3" }
}

data "aws_ami" "al2023_arm64" {
  owners = ["amazon"]
  filter {
    name   = "name"
    values = ["al2023-ami-2023.12.20261016.0-kernel-6.18-arm64"]
  }
}

resource "aws_security_group" "nat" {
  name        = "${local.name}-nat"
  description = "NAT instance: traffic from the cell only, nothing from outside"
  vpc_id      = aws_vpc.cell.id
  ingress {
    description = "cell"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [local.spec.netz.cidr]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# shortcut: one NAT instance without HA, no egress while it is down; switch to a NAT Gateway (~$37/month) when that hurts.
resource "aws_instance" "nat" {
  ami                         = data.aws_ami.al2023_arm64.id
  instance_type               = try(local.spec.natTyp, "t4g.nano")
  subnet_id                   = aws_subnet.nat.id
  associate_public_ip_address = true
  source_dest_check           = false
  user_data_replace_on_change = true
  vpc_security_group_ids      = [aws_security_group.nat.id]
  metadata_options {
    http_tokens = "required"
  }
  user_data   = <<-EOT
    #!/bin/bash
    set -euo pipefail
    # shortcut: dnf exceeds the nano's RAM; remove temporary swap when using a prebuilt NAT AMI.
    swapfile=$(mktemp /var/tmp/fabrik-nat-swap.XXXXXX)
    trap 'swapoff "$swapfile" 2>/dev/null || true; rm -f "$swapfile"' EXIT
    fallocate -l 1G "$swapfile"
    mkswap "$swapfile"
    swapon "$swapfile"
    dnf install -y iptables-services
    swapoff "$swapfile"
    rm -f "$swapfile"
    trap - EXIT
    systemctl enable --now iptables
    echo 'net.ipv4.ip_forward = 1' > /etc/sysctl.d/90-nat.conf
    sysctl --system
    iface=$(ip route show default | awk '{print $5; exit}')
    iptables -F FORWARD
    iptables -t nat -A POSTROUTING -o "$iface" -j MASQUERADE
    service iptables save
  EOT
  tags        = { Name = "${local.name}-nat" }
  volume_tags = merge(local.installation_volume_tags, { Name = "${local.name}-nat" })
  # Package installation needs the public subnet's internet route on first creation.
  depends_on = [aws_route_table_association.nat]
  lifecycle {
    # Stopped (spec 11, "Schlaf der Cell 01") the instance has no public address and AWS reads false; the start assigns a new one.
    ignore_changes = [associate_public_ip_address]
  }
}

# The run state of the NAT instance (spec 11, "Schlaf der Cell 01"): stop and start in place; destroying it leaves the instance as it is.
# shortcut: disposable Cells skip it, since the rebuild guard infra/cell_rebuild.py admits no aws_ec2_instance_state in their plan; add it there when a probe sleeps.
resource "aws_ec2_instance_state" "nat" {
  count       = local.disposable_installation ? 0 : 1
  instance_id = aws_instance.nat.id
  state       = local.schlaf ? "stopped" : "running"
}

# AWS creates the cluster security group and the NAT instance's primary ENI without our tags (Spec 03); aws_ec2_tag adds them
# per tag and leaves both objects unchanged.
# shortcut: disposable Cells skip it, since the rebuild guard infra/cell_rebuild.py admits no aws_ec2_tag in their plan; add the addresses there.
resource "aws_ec2_tag" "owner" {
  for_each = local.disposable_installation ? {} : {
    for pair in setproduct(["cluster_sg", "nat_eni"], keys(local.installation_volume_tags)) : join("/", pair) => pair
  }
  resource_id = {
    cluster_sg = aws_eks_cluster.cell.vpc_config[0].cluster_security_group_id
    nat_eni    = aws_instance.nat.primary_network_interface_id
  }[each.value[0]]
  key   = each.value[1]
  value = local.installation_volume_tags[each.value[1]]
}
