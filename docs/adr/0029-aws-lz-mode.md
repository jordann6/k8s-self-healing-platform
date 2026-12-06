# ADR 0029: Run the EKS lab on the AWS landing zone (LZ mode), facts before the module

Status: ACCEPTED 2026-12-05 by Jordan, D1-D5 as recommended. Module built 2026-12-05 (local, $0, nothing applied). V1-V7 checked, two items left for the shakedown.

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
| V7 | Infracost 2026-12-05, list prices, 730-hour month, before usage charges. Lab alone is $289/mo standalone (about $0.40/h) and $219/mo in LZ mode (about $0.30/h), since it drops the NAT gateway and its own endpoints and adds the tunnel host and mirror repositories. The LZ network root is $434/mo (Network Firewall $288, 8 endpoints $51, TGW attachment $37) and the workload root with `enable_eks=false` and `enable_rds=false` is $227/mo (15 endpoints $190, TGW attachment $37). | `make eks-cost`, `infracost scan` on copies of `network/` and `workload/` | An LZ-mode session is about $880/mo list, or $1.21 an hour, against $0.40 an hour standalone. That's roughly three times the cost, for the governed-network claim. Firewall and TGW data processing come on top, but image pulls go through the ECR and S3 endpoints, not the firewall. |

## Session order

1. LZ `network`, then `workload` with `enable_eks=false` and `enable_rds=false`, applied through the LZ gated pipeline.
2. `make eks-preflight EKS_NETWORK=lz`, then `make eks-plan EKS_NETWORK=lz` and the apply.
3. `make eks-lz-tunnel EKS_NETWORK=lz` in its own terminal, kept open for the session.
4. `make eks-up EKS_NETWORK=lz`. It fills the mirror (`eks-lz-mirror`) before any chart installs. Then the rows run as usual.
5. Runtime-off plan, `make eks-predestroy EKS_NETWORK=lz` (it sweeps the GuardDuty endpoint out of the LZ prod VPC), the destroy plan, then `make eks-verify-gone`.
6. LZ `workload`, then `network`, destroyed through the pipeline.

## Addendum 2026-12-05: what the build changed

Building the module turned up four facts that change D2 and the open items. The decisions themselves stand.

1. **The charts never cross the firewall.** Helm runs on the operator machine, and Argo CD only reads the in-cluster Git server. So nothing is pushed to ECR as an OCI chart. Only images need the mirror.
2. **The images come from far more registries than the chart hosts.** Rendering all 16 charts with the lab's values gives 48 references across docker.io, ghcr.io, quay.io, registry.k8s.io, reg.kyverno.io, public.ecr.aws and ecr-public.aws.com, plus k6, RabbitMQ and PostgreSQL from Git and the runner. Pull-through cache would have needed Docker Hub and GHCR credentials, and its first pull is the part the docs disagree on (V2). So `make eks-lz-mirror` copies each reference into an IMMUTABLE ECR repository with `crane copy` from the operator machine, anonymously. It copies whole indexes, so digest pins still resolve, and it checks each pinned digest after the copy. There are no pull-through cache rules and no Secrets Manager secrets. Every source resolved anonymously on 2026-12-05.
3. **One Helm post-renderer instead of 16 sets of values.** `platform/eks-lz/helm-mirror` is a Helm 4 `postrenderer/v1` plugin. It rewrites every registry host that starts a token, which covers operator flags such as `--prometheus-config-reloader=`, and it fully qualifies bare Docker Hub names. It leaves hosts inside URLs and CRD schema keys alone, and it is idempotent. It has 7 unit tests in `make test`. Images in Git get the same treatment through the generated kustomize component, and the runner reads `generated/K6_IMAGE`.
4. **Falco needs nothing from ghcr.io.** falcoctl would download the container plugin and rules at pod start. The `falcosecurity/falco:0.45.2` image already ships `libcontainer.so` and `falco_rules.yaml`, so `platform/eks-lz/falco.yaml` turns the downloads off.

Smaller changes. The switch is `EKS_NETWORK=lz` (Terraform `network_mode`), not a new `TARGET`, because the rows, evidence and runner are all keyed on `TARGET=eks`. RDS goes in the LZ data subnets, while nodes and Lambdas go in the node subnets. Karpenter selects the node subnets by ID (output `node_subnet_ids`), so the lab writes no tags on LZ resources. The LZ declarative policy allows only Amazon AL2023 and EKS AL2023 x86_64 AMIs and requires IMDSv2 and encrypted EBS, and the tunnel host and Karpenter nodes meet all of that. `make eks-lz-images` regenerates `infra/aws/lz/mirror-images.txt`, and preflight fails if it is stale.

## Open items

- `tls-server-name` through the SSM tunnel (V6) and the duplicate private-DNS endpoint conflict (V4) are confirmed at the first plan and shakedown, before any rows run.
- G1 is no longer excluded. Envoy Gateway's images are mirrored like everything else.
- With `enable_eks=false` and `enable_rds=false`, Infracost finds nothing hourly in the LZ `workload` root beyond its endpoints, TGW attachment and KMS key. The LZ `delivery` root isn't needed and stays down. The first real plan of `workload` should confirm both.

## Consequences

- One more prerequisite per session (LZ network and workload up first), more spend per
  hour, and a firewall on every egress path.
- The lab proves its rows under the same egress, SCP and detection controls as a real prod
  workload, and the README can say so honestly.
- The standalone target keeps working unchanged.

## Addendum 2026-12-05: the other two labs

- **eks-network-segmentation** has an LZ mode too (its ADR-0007), with the same tunnel, mirror and post-renderer. Its ADR-0002 keeps firewalls out of the policy matrix, so in LZ mode the internet row targets `checkip.amazonaws.com` (allowlisted, no VPC endpoint), and a separate `lz-firewall` row outside the matrix records example.com denied by the firewall. The firewall is credited only when Hubble shows the flow FORWARDED.
- **eks-attack-range** stays standalone (its ADR-0006). The LZ prod VPC has no public subnets, and the LZ WAF edge would block the attack payloads before the cluster controls the lab exists to test.
- When labs are proven in the same session, they share the LZ layers' cost (about $0.91 an hour).
