# ADR 0029: Run the EKS lab on the AWS landing zone (LZ mode), facts before the module

Status: PROPOSED 2026-12-05. Nothing built. Jordan reviews the decisions below first.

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

## Facts still to verify against AWS docs (docs first, row by row)

- V1. ECR pull-through cache upstreams supported today, and which need a Secrets Manager
  credential (docker.io and ghcr.io do).
- V2. Whether pull-through cache fetches leave from AWS's side (so they never cross the
  prod firewall), and the VPC endpoints (`ecr.api`, `ecr.dkr`, S3 gateway) the nodes need.
- V3. Helm OCI push and pull to ECR for every chart in F3. Any chart only published to a
  classic HTTP index has to be pulled and repushed.
- V4. Karpenter, GuardDuty Runtime Monitoring agent, FIS and AMP/AMG reachability from a
  VPC with no NAT (endpoints or `.amazonaws.com` through the firewall).
- V5. Cilium ENI mode on subnets the LZ created, including the `karpenter.sh/discovery`
  tags the lab needs on subnets and security groups it doesn't own.
- V6. EKS private endpoint access through SSM port forwarding, and the session-manager
  endpoints the prod VPC already has.
- V7. Hourly cost of LZ network plus workload plus lab for one session, against today's
  lab-only cost.

## Consequences

- One more prerequisite per session (LZ network and workload up first), more spend per
  hour, and a firewall on every egress path.
- The lab proves its rows under the same egress, SCP and detection controls as a real prod
  workload, and the README can say so honestly.
- The standalone target keeps working unchanged.
