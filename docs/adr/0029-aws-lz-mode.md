# ADR 0029: Run the EKS lab on the AWS landing zone (LZ mode), facts before the module

Status: ACCEPTED 2026-12-05 by Jordan, D1-D5 as recommended. Nothing built yet. V1-V7 checked against AWS docs 2026-12-05, two items left for the shakedown.

## Context

The EKS lab already deploys into the landing zone's `prod` member account, and its
GuardDuty detector is a member of the LZ delegated admin in `security` (ADR-0005). That is
where the wiring stops. The lab still builds its own VPC with a NAT gateway, keeps local
state, exposes a public control plane endpoint limited by CIDR, and pulls every chart and
image straight from the internet. So the claim "the lab lands on a governed landing zone"
is only half true today.

Phase 6 of the labs strengthening plan (confirmed 2026-11-06) closes that. This ADR covers
AWS only. The netseg and attack-range EKS labs follow the same decisions once this one is
proven. Azure (AKS on `azure-landing-zone/workload/`) and GCP get their own ADRs.

The standalone path stays. The repo is public and a reader without the LZ must still be
able to run it, so LZ mode is a second target, not a replacement.

## Facts from the two repos (read 2026-12-05)

| # | Fact | Source |
|---|------|--------|
| F1 | The prod VPC has no NAT or IGW. Its only way out is the TGW, then Network Firewall, then the hub NAT. | aws-landing-zone README, `workload/vpc.tf` |
| F2 | The firewall is a domain ALLOWLIST, default `.amazonaws.com` and `.amazoncognito.com` only. Everything else is denied. | `network/firewall.tf`, `network/variables.tf` |
| F3 | The lab pulls charts from about a dozen non-AWS hosts (argoproj, prometheus-community, kyverno, falcosecurity, jetstack, external-secrets, kedacore, chaos-mesh, stakater, kubernetes-sigs) and images from docker.io and ghcr.io, plus public.ecr.aws. | grep of `platform/`, `cluster/`, `infra/aws/` |
| F4 | The LZ workload root exports `prod_vpc_id`, `node_subnet_ids`, `app_subnet_ids`, `data_subnet_ids`, `prod_cidr`, `s3_prefix_list_id`, `quarantine_security_group_id`, `ebs_kms_key_arn`, `ecr_repository_url`. | `aws-landing-zone/workload/outputs.tf` |
| F5 | The LZ's own EKS cluster is private only (`endpoint_public_access = false`). The lab's is public with a CIDR list. | `workload/eks.tf`, `infra/aws/eks.tf` |
| F6 | The LZ's EKS uses a managed node group. The lab uses Karpenter, Cilium in place of the VPC CNI, FIS node kill and GuardDuty Runtime Monitoring. | both `eks.tf` |
| F7 | The lab uses local state on purpose (deploy, demo, destroy in one sitting). The LZ has a dedicated hardened S3 state backend (LZ ADR-0003). | `infra/aws/versions.tf` |
| F8 | The LZ network and workload layers are hourly and come up only through the reviewer-gated pipeline (LZ ADR-0004). | aws-landing-zone README |

## Decisions (recommendation first)

### D1. What the lab reuses from the LZ

1. **Recommended: network and governance only.** The lab keeps its own cluster, but puts it
   in the LZ prod VPC subnets (read from LZ outputs) and drops its VPC, NAT and endpoints
   module. Egress goes through the TGW and the firewall like every other prod workload.
2. Run on the LZ's EKS cluster. Rejected. Karpenter, Cilium chaining off the VPC CNI and FIS
   node kill would all have to be added to a shared reference cluster (F6), which couples
   the lab to the LZ cluster's lifecycle.
3. Leave it as it is (governance only, its own VPC). Rejected. It doesn't deliver the "lands
   on the LZ" claim, and a NAT in prod contradicts F1.

### D2. How the cluster gets charts and images through the allowlist (F2, F3)

1. **Recommended: ECR as the only registry.** ECR pull-through cache rules for docker.io,
   ghcr.io, quay.io, registry.k8s.io and public.ecr.aws. Charts are pushed to ECR as OCI
   artifacts from the operator machine by a `make lz-mirror` step. The firewall allowlist
   doesn't change. This is the production answer and a strong "what broke" story.
2. Widen the allowlist to about 15 chart and registry hosts. Rejected. It weakens the LZ's
   main egress claim for the sake of a lab.
3. Allow them only for the session, then revert. Rejected. That's drift the LZ's own drift
   check would flag.

### D3. Control plane access (F5)

1. **Recommended: a private endpoint, reached through SSM port forwarding** from a small
   instance in the prod app subnet, which matches the LZ posture.
2. Keep the public endpoint with a CIDR list. It's simpler, but it is the one control that
   would differ from the LZ cluster.

### D4. State

Local state, kept the way it is (F7). The session is still deploy, demo, destroy in one
sitting. The LZ backend gets mentioned in the README as the longer-lived option. This is
open if Jordan would rather show the backend.

### D5. Who applies

The LZ network and workload roots come up through the LZ gated pipeline first (F8). The
lab then applies from the operator machine as today. Wiring the lab into the guardrails
paved road is a follow-up, not part of this ADR.

## Verified against AWS docs (2026-12-05)

| # | Finding | Source | Effect on the build |
|---|---------|--------|---------------------|
| V1 | Pull-through cache supports ECR Public, registry.k8s.io and Quay with no credentials. Docker Hub, GHCR, GitLab, ACR and Chainguard need a Secrets Manager secret named `ecr-pullthroughcache/...` in the same account and Region. Docker Hub official images need the `library/` path. | ECR user guide, pull-through-cache, pull-through-cache-creating-rule, pull-through-cache-working-pulling | Rules for `ecr-public`, `kubernetes` and `quay` only. The lab's one docker.io dependency is the Envoy Gateway chart and images (G1), and its one ghcr.io image (Sloth) runs on the operator machine, so no upstream credentials are needed if G1 stays out of LZ mode (see open items). |
| V2 | The docs disagree on the first pull. The cache page says ECR fetches unauthenticated upstreams from AWS IPs, but the VPC endpoint page says the VPC needs an internet route for the first pull. Later pulls need only `ecr.api`, `ecr.dkr` and the S3 gateway endpoint, which the LZ prod VPC already has. | pull-through-cache, vpc-endpoints | Don't rely on either reading. `make lz-mirror` pre-warms every image through the cache URIs from the operator machine before the cluster installs, so the cluster only ever pulls images already in the cache. |
| V3 | The docs only cover images in pull-through cache, so charts going through the cache is unconfirmed. Pushing a chart to ECR as OCI is documented (Helm 3.9 or later, repository pre-created with the chart's name, `helm push ... oci://<registry>/`). | pull-through-cache, push-oci-artifact | `make lz-mirror` pulls each pinned chart and repushes it to ECR. Chart values point image registries at the cache prefixes. |
| V4 | A no-internet cluster needs endpoints for ec2, ecr.api, ecr.dkr, s3, sts, eks, eks-auth (Pod Identity), logs and elasticloadbalancing. Karpenter adds ssm and sqs, and its isolated mode loses the IAM and Price List APIs. GuardDuty's agent connects over a link-local address for new enablements (agent 1.17.3 or later, not every Region), otherwise over a `guardduty-data` endpoint tagged `GuardDutyManaged=true`, which turning off automated configuration does not delete. | EKS private-clusters, Karpenter getting started (private clusters), GuardDuty runtime-monitoring-agent-connectivity and agent-resource-clean-up | The prod VPC is not isolated. The firewall allows `.amazonaws.com` (F2), so eks-auth, sqs, aps-workspaces, IAM and pricing go through the TGW and firewall without new endpoints, and Karpenter stays out of `isolatedVPC` mode. The lab's own ssm, ssmmessages, ec2messages and S3 endpoints are dropped, because the LZ already has them and a second private-DNS endpoint for the same service in one VPC would conflict (confirm at plan). The existing `eks-predestroy.sh` sweep of the GuardDuty endpoint must run before the LZ workload destroy. |
| V5 | Cilium ENI mode picks pod subnets by `subnet-ids` or by `subnet-tags` (every tag must match), otherwise the node's own subnet. Only the operator calls the EC2 API. | Cilium docs, ENI IPAM | The LZ node subnets are /21 in each of two AZs and tagged `Tier=node`. Karpenter `subnetSelectorTerms` and Cilium `subnetTags` select on that tag, so the lab never tags LZ-owned subnets (the LZ drift check would flag tags written from outside its root). The quarantine group's egress points at the LZ `prod-vpc-endpoints` group, looked up by name. |
| V6 | For a private-only endpoint, EKS lists a connected network, a bastion or CloudShell's VPC environment. Session Manager port forwarding to a remote host is documented separately (`AWS-StartPortForwardingSessionToRemoteHost`, SSM Agent 3.1.1374.0 or later, plugin on the operator machine). The docs I could read don't cover TLS behaviour through the tunnel. | EKS cluster-endpoint, Systems Manager session-manager-working-with-sessions-start | One small SSM-managed instance in a prod node subnet forwards local 443 to the cluster endpoint. The control plane security group allows 443 from that instance only. The kubeconfig uses `tls-server-name` set to the real endpoint host. That last part is unproven and is the first shakedown check. |
| V7 | The LZ README puts network, workload and delivery at about $1.16 an hour, with the workload's EKS and RDS turned on. LZ mode runs the workload root with `enable_eks=false` and `enable_rds=false` and doesn't need delivery, and the lab drops its NAT gateway. | aws-landing-zone README | Infracost both roots before the first session and record the real hourly figure here. No number is claimed until then. |

## Session order

1. LZ `network`, then `workload` with `enable_eks=false` and `enable_rds=false`, applied through the LZ gated pipeline.
2. `make lz-mirror` (ECR repos, cache rules, chart repush, image pre-warm).
3. Lab apply with `TARGET=eks-lz`, reading LZ outputs. Then the rows run as usual.
4. `eks-predestroy.sh` (GuardDuty endpoint, Cilium ENIs, Karpenter nodes), then lab destroy.
5. LZ `workload`, then `network`, destroyed through the pipeline. Then `eks-verify-gone.sh` against the prod VPC.

## Open items

- G1 (Envoy Gateway) pulls its chart and images from docker.io, which needs a Docker Hub token in Secrets Manager. It stays out of LZ mode in v1 unless Jordan wants to add the token.
- `tls-server-name` through the SSM tunnel (V6) and the duplicate private-DNS endpoint conflict (V4) are confirmed at the first plan and shakedown, before any rows run.

## Consequences

- One more prerequisite per session (LZ network and workload up first), more spend per
  hour, and a firewall on every egress path.
- The lab proves its rows under the same egress, SCP and detection controls as a real prod
  workload, and the README can say so honestly.
- The standalone target keeps working unchanged.
