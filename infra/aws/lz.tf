# LZ mode (ADR-0029): the lab lands in the AWS landing zone's prod VPC instead of
# building its own. Everything here has count 0 in standalone mode.
#
#   network   the LZ prod VPC, its node subnets (/21 per AZ) and data subnets,
#             found by the tags aws-landing-zone/workload/vpc.tf writes. No NAT,
#             no IGW: egress is the TGW, Network Firewall's domain allowlist
#             (.amazonaws.com only) and the hub NAT. The lab never tags or
#             changes an LZ-owned resource, so the LZ drift check stays clean.
#   endpoints the LZ already has ssm, ssmmessages, ec2messages, ecr, sts, eks,
#             logs and the S3 gateway. Everything else the lab calls (eks-auth,
#             sqs, aps-workspaces, IAM, pricing) is under .amazonaws.com, so it
#             leaves through the firewall. Karpenter stays out of isolatedVPC.
#   images    the firewall blocks quay.io, ghcr.io, docker.io, registry.k8s.io
#             and the rest, so every third-party image is copied into the
#             mirror repositories below from the operator machine (make
#             eks-lz-mirror) and a Helm post-renderer points the charts at them.
#   access    a private-only API endpoint, reached through an SSM port forward
#             on the tunnel instance below.

locals {
  lz = var.network_mode == "lz"

  vpc_id             = local.lz ? data.aws_vpc.lz[0].id : module.vpc[0].vpc_id
  vpc_cidr           = local.lz ? data.aws_vpc.lz[0].cidr_block : var.vpc_cidr
  private_subnet_ids = local.lz ? sort(data.aws_subnets.lz_node[0].ids) : module.vpc[0].private_subnets
  db_subnet_ids      = local.lz ? sort(data.aws_subnets.lz_data[0].ids) : module.vpc[0].private_subnets
  endpoints_sg_id    = local.lz ? data.aws_security_group.lz_endpoints[0].id : aws_security_group.endpoints[0].id

  # One line per upstream image reference, written by `make eks-lz-images`.
  # The repository is the reference without its tag or digest, under mirror/.
  mirror_refs  = local.lz ? compact([for l in split("\n", file("${path.module}/lz/mirror-images.txt")) : trimspace(l) if !startswith(trimspace(l), "#")]) : []
  mirror_repos = toset([for r in local.mirror_refs : "${local.name}/mirror/${replace(replace(r, "/@sha256:.*$/", ""), "/:[^/:]+$/", "")}"])
}

# --- the landing zone's network, read only ---------------------------------------

data "aws_vpc" "lz" {
  count = local.lz ? 1 : 0

  tags = { Name = var.lz_vpc_name }
}

data "aws_subnets" "lz_node" {
  count = local.lz ? 1 : 0

  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.lz[0].id]
  }

  tags = { Tier = "node" }
}

data "aws_subnets" "lz_data" {
  count = local.lz ? 1 : 0

  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.lz[0].id]
  }

  tags = { Tier = "data" }
}

data "aws_security_group" "lz_endpoints" {
  count = local.lz ? 1 : 0

  vpc_id = data.aws_vpc.lz[0].id
  name   = "prod-vpc-endpoints"
}

# --- image mirror ----------------------------------------------------------------
# Same settings as the lab's own repositories. Tags are immutable; the mirror
# script skips a reference that is already there.

resource "aws_ecr_repository" "mirror" {
  for_each = local.mirror_repos

  name                 = each.value
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.data.arn
  }
}

# --- SSM tunnel to the private API endpoint ------------------------------------------
# No inbound rule at all: Session Manager reaches the agent through the LZ's
# ssm/ssmmessages/ec2messages endpoints, and the port forward leaves the
# instance on 443 toward the cluster endpoint ENIs. AL2023 x86_64, IMDSv2 and
# encrypted EBS, which the LZ's declarative policy and SCPs require.

data "aws_ssm_parameter" "al2023" {
  count = local.lz ? 1 : 0

  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_security_group" "tunnel" {
  count = local.lz ? 1 : 0

  name        = "${local.name}-tunnel"
  description = "SSM tunnel host: no ingress, HTTPS to the cluster endpoint and the VPC endpoints"
  vpc_id      = local.vpc_id

  egress {
    description = "HTTPS inside the prod VPC (cluster endpoint ENIs, SSM endpoints)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [local.vpc_cidr]
  }

  tags = { Name = "${local.name}-tunnel" }
}

data "aws_iam_policy_document" "tunnel_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "tunnel" {
  count = local.lz ? 1 : 0

  name               = "${local.name}-tunnel"
  assume_role_policy = data.aws_iam_policy_document.tunnel_assume.json
}

resource "aws_iam_role_policy_attachment" "tunnel_ssm" {
  count = local.lz ? 1 : 0

  role       = aws_iam_role.tunnel[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "tunnel" {
  count = local.lz ? 1 : 0

  name = "${local.name}-tunnel"
  role = aws_iam_role.tunnel[0].name
}

resource "aws_instance" "tunnel" {
  count = local.lz ? 1 : 0

  ami                         = nonsensitive(data.aws_ssm_parameter.al2023[0].value)
  instance_type               = var.tunnel_instance_type
  subnet_id                   = local.private_subnet_ids[0]
  vpc_security_group_ids      = [aws_security_group.tunnel[0].id]
  iam_instance_profile        = aws_iam_instance_profile.tunnel[0].name
  associate_public_ip_address = false
  monitoring                  = true
  ebs_optimized               = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    encrypted   = true
    volume_type = "gp3"
  }

  tags = { Name = "${local.name}-tunnel" }

  lifecycle {
    ignore_changes = [ami]
  }
}

# --- EKS Pod Identity -------------------------------------------------------------
# The pod identity agent fetches credentials from EKS Auth at
# eks-auth.<region>.api.aws. The LZ prod VPC has no endpoint for it, and the
# firewall allowlist only passes .amazonaws.com, so every Pod Identity
# association (Karpenter, External Secrets, Prometheus, Grafana) fails without
# this one. Found on the first live LZ session; the LZ endpoint list should
# carry it eventually, and then this goes away.
resource "aws_vpc_endpoint" "lz_eks_auth" {
  count = local.lz ? 1 : 0

  vpc_id              = local.vpc_id
  service_name        = "com.amazonaws.${var.region}.eks-auth"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = local.private_subnet_ids
  security_group_ids  = [local.endpoints_sg_id]
  private_dns_enabled = true

  tags = merge(local.tags, { Name = "${local.name}-eks-auth" })
}
