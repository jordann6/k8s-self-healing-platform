# Row S4: a security group opened to the internet is closed again without a
# human. Detective, on purpose: production puts prevention first (an SCP or
# a deny policy), and the README says so. This row proves the detective layer.
#
#   AWS Config  managed rule vpc-sg-open-only-to-authorized-ports, scoped by
#               tag to the lab's own groups, evaluated on every change
#   SSM         a CUSTOM Automation document. The managed
#               AWS-DisablePublicAccessForSecurityGroup only revokes 22 and
#               3389; this one revokes 0.0.0.0/0 and ::/0 on any port, and
#               refuses any group without the lab tag.
#
# The rule evaluates on the account's own Config recorder, which the landing
# zone owns. Since 2026-11-20 every member account has a standing org recorder,
# lz-config-recorder, deployed by StackSet and recording AWS::EC2::SecurityGroup
# among other types. AWS allows one recorder per region, so the lab no longer
# creates a recorder, delivery channel, delivery role or bucket of its own; it
# adds only this rule and its remediation (ADR-0006, addendum 2026-12-02).
# scripts/eks-preflight.sh fails early unless that recorder is recording and
# covers security groups. The org SCP's Config delete deny exempts
# OrganizationAccountAccessRole, the role this provider assumes, so the rule
# is removed on destroy.

# No authorizedTcpPorts: any inbound rule from 0.0.0.0/0 or ::/0 is
# non-compliant. Scoped by tag so the rule (and with it the automatic
# remediation) can only ever see the lab's own groups.
resource "aws_config_config_rule" "sg_open" {
  name        = "${local.name}-sg-open-to-internet"
  description = "Lab security groups must not allow inbound traffic from 0.0.0.0/0 or ::/0 on any port"

  source {
    owner             = "AWS"
    source_identifier = "VPC_SG_OPEN_ONLY_TO_AUTHORIZED_PORTS"
  }

  # Tag only: Config rejects a scope that names both resource types and a tag
  # (found on the first apply). The managed rule only evaluates security
  # groups, and the landing zone recorder records them.
  scope {
    tag_key   = "selfheal.lab/managed"
    tag_value = "true"
  }
}

resource "aws_ssm_document" "revoke_public_ingress" {
  name            = "${local.name}-RevokePublicIngress"
  document_type   = "Automation"
  document_format = "YAML"
  content         = file("${path.module}/ssm/revoke-public-ingress.yaml")
}

resource "aws_iam_role" "remediation" {
  name = "${local.name}-remediation"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ssm.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "remediation" {
  name = "revoke-public-ingress-on-lab-groups"
  role = aws_iam_role.remediation.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadGroups"
        Effect   = "Allow"
        Action   = ["ec2:DescribeSecurityGroups", "ec2:DescribeSecurityGroupRules"]
        Resource = "*" # Describe* calls do not support resource-level scoping.
      },
      {
        # The document checks the tag too; IAM enforces it independently.
        Sid       = "RevokeOnLabGroupsOnly"
        Effect    = "Allow"
        Action    = ["ec2:RevokeSecurityGroupIngress"]
        Resource  = "arn:${local.partition}:ec2:${var.region}:${local.account_id}:security-group/*"
        Condition = { StringEquals = { "aws:ResourceTag/selfheal.lab/managed" = "true" } }
      },
    ]
  })
}

# automatic is the baseline/hardened switch for this row (ADR-0001 addendum):
# the runner sets it false for the baseline run and true for the hardened run,
# so Terraform ignores it after create.
resource "aws_config_remediation_configuration" "sg_open" {
  config_rule_name = aws_config_config_rule.sg_open.name
  target_type      = "SSM_DOCUMENT"
  target_id        = aws_ssm_document.revoke_public_ingress.name
  resource_type    = "AWS::EC2::SecurityGroup"

  automatic                  = true
  maximum_automatic_attempts = 3
  retry_attempt_seconds      = 60

  parameter {
    name         = "AutomationAssumeRole"
    static_value = aws_iam_role.remediation.arn
  }

  parameter {
    name           = "GroupId"
    resource_value = "RESOURCE_ID"
  }

  lifecycle {
    ignore_changes = [automatic]
  }
}
