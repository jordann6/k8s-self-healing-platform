# ADR 0029: Run the EKS lab on the AWS landing zone (LZ mode), facts before the module

Status: ACCEPTED 2026-12-05 by Jordan, D1-D5 as recommended. Module built 2026-12-05. Proven live 2026-12-05 and 06 (see the live session addendum), then destroyed.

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

- Closed 2026-12-05. `tls-server-name` through the SSM tunnel (V6) works, and the plan showed no duplicate private-DNS endpoint conflict (V4). See the live session addendum.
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

## Addendum 2026-12-06: the live session

The first live LZ session ran from 2026-12-05 evening to 2026-12-06 morning. The LZ network and workload (host profile, LZ ADR-0007) came up through the gated pipeline, the lab applied in LZ mode, and everything was destroyed afterwards. The decisions stand. These are the facts the session added.

### Results

| Run | Rows | Outcome |
|-----|------|---------|
| `eks-lz-run2` | 19 rows, every EKS row except R2 | Hardened healed A1, A2, A5, S1, S1b, S2, S3, S4, Q1, Q2, Q3, P1 and D1. A3, S5 and R1 missed, A4 was inconclusive, and N1 and O1 were not valid (finding 9). |
| `eks-lz-rerun3` | A3, A4, S5, R1 | S5 healed (4 nodes replaced in 140s, at most 1 disrupted). A4 baseline showed impact. A4 hardened missed on the replacement-node clause only. A3 missed again. R1 hardened errored on an exec timeout. |
| `eks-lz-r1` | R1 | PASS. Isolated in 12s, evidence in 32s, 0 errors. |
| netseg `eks-lz-1` | all netseg rows | PASS. The metadata baseline is Allowed in LZ mode, and the `lz-firewall` row shows the flow FORWARDED by pod policy with no response, which is the firewall's proof. |

Fifteen of the nineteen lab rows healed in LZ mode. N1, O1, G1, X1 and M1 have not run in LZ mode yet.

### Findings

1. **eks-auth is not under `.amazonaws.com`.** V4 assumed Pod Identity would reach eks-auth through the firewall allowlist. The service is `eks-auth.<region>.api.aws`, which the allowlist denies and the LZ has no endpoint for, so Karpenter had no credentials. The lab now owns `aws_vpc_endpoint.lz_eks_auth` in `infra/aws/lz.tf`. The endpoint belongs in the LZ workload endpoint list, which is a follow-up in aws-landing-zone.
2. **Some images are invisible to a chart render.** Three got past the inventory. The DB bootstrap Job hardcoded `public.ecr.aws/.../postgres`, Envoy Gateway builds the proxy Deployment at runtime (`ENVOY_PROXY_IMAGE`, now mirrored and pinned through an EnvoyProxy patch), and the runner's own Helm upgrades (Talon on every profile switch, Cilium for N1) skipped the post-renderer. All three are fixed. The inventory should also scan `scripts/` for in-cluster images.
3. **The LZ forensics runbook contained R2 by itself.** The R2 baseline raised GuardDuty `Backdoor:Runtime/C&CActivity.B!DNS` by design. With the lab responder off, the landing zone's standing forensics runbook (aws-incident-forensics, a Step Functions runbook in the security account fed over a cross-account EventBridge bus) moved both system nodes to the `prod-quarantine` security group and copied encrypted snapshots under the evidence key. The API server could no longer reach the kubelets, and the run died at the hardened switch. In LZ mode R2 is not a lab-only row, because the landing zone answers first, at the EC2 layer. R2 stays out of LZ runs until it is redesigned in one of two ways. The row could judge the LZ runbook as the hardened control, or the lab could get a scoped exemption from the runbook. The runbook is not turned off for the lab.
4. **Replacing quarantined nodes needs one extra call.** After `terminate-instances`, the instances sat in `shutting-down` and the Auto Scaling group still counted them Healthy, so nothing replaced them. `aws autoscaling set-instance-health --health-status Unhealthy` started the replacements within a minute. The forensic copies were checked before the terminate.
5. **The in-cluster Git server loses its data when its pod moves.** After the node replacement every Argo CD app showed Sync `Unknown` with "remote repository is empty". `make seed TARGET=eks` restored it. The Git server needs persistent storage, or a reseed step after any node replacement.
6. **The SSM session can wedge.** Once, the session stayed open but every connection failed with "Connection to destination port failed", while the tunnel host itself reached the endpoint. Killing `session-manager-plugin` and restarting the tunnel fixed it. The tunnel script needs a health check (`kubectl get --raw /readyz`) that restarts a wedged session. Two labs in one session need different `LZ_TUNNEL_PORT` values, because both default to 8443.
7. **t3.large system nodes hit the ENI pod cap.** With the EBS CSI add-on for D1, two system nodes reached 35 of 35 pods and the k6 Job could not schedule. `system_node_count` now defaults to 3 when D1 is on, and the D1 StatefulSets and backup CronJob run on Karpenter nodes. The production answer is t3.xlarge or prefix delegation, which replaces the nodes and is left for a later session.
8. **Runner-only node labels block Karpenter.** S5 never replaced a drifted node, in two runs. A `q2-target` pod pinned to `selfheal.lab/q2`, a label only the Q2 runner sets, so Karpenter's simulation found no replacement node and blocked every drift disruption. The label is now on the workload NodePool template. S5 then healed.
9. **Focused rows must run alone.** In a multi-row run, `run.py` only switches the root app path. The N1 Cilium WireGuard upgrade and the O1 and X1 node pins happen only when the row runs by itself (ADR-0018). So N1 hardened measured plaintext and O1 had no pinned node. This is the documented design, and the session plan was wrong to bundle them. N1, O1, X1, G1 and M1 each run with `ROWS=<row>`.
10. **A4 depends on spare capacity.** Porting the AKS baseline co-location to EKS gives A4 a real baseline impact (80% errors). Hardened recovered with 0 errors in 15s, but the hypothesis also requires a replacement node, and Karpenter makes none when an existing node has room. Two options are open. A4 could run only after consolidation reaches the minimum node count, or the hypothesis could require a replacement node only when capacity runs out. The threshold is unchanged until Jordan decides.
11. **A3 is slower in LZ mode.** Hardened p95 was 450 ms and 486 ms in two runs, against 300 ms, with 0 errors and replicas 3 to 8. Standalone EKS healed at 267 ms. The likely cause is new replicas starting on fresh Karpenter nodes, which pull through the ECR mirror, but that is not yet shown. It needs a measured look before the next LZ session.
12. **R1 isolation time varies on fresh nodes.** One hardened R1 isolated at 35s. Talon labelled the pod at 1.7s, and the Cilium endpoint identity changed 33s later, on a node S5 had created 5 minutes earlier. The same 35s appears in an earlier standalone run. The rerun isolated in 12s. The quarantine-standby pod already pre-warms the identity, so the cause sits inside Cilium's CRD identity allocation on a new agent. It needs a docs-first look, and the 30s threshold is unchanged.
13. **The LZ destroy skipped the network.** With `WORKLOAD_PROFILE=host` the delivery job is skipped, and the network job (`needs: workload`, no `if`) inherited the skip, so the hub network stayed up. aws-landing-zone PR #60 gives it the same `!cancelled()` guard as the workload job. The second destroy run removed it, and both state files are empty.
14. **Preflight false positive.** `eks-preflight` fails with "other EKS clusters exist" when the netseg lab shares the session. The check should be scoped to the LZ workload cluster.
15. **`make eks-up` does not run `eks-p1-images`.** P1 errored with ImagePullBackOff until the step ran by hand. It belongs in `eks-up` or in preflight.

### Cost

With the third system node the session ran at about $1.29 an hour, against the $1.21 estimate in V7. The LZ layers are about $0.91 of that, shared with netseg when both run.

### Session order changes

- After `make eks-up`, run `make eks-p1-images` until it is folded in (finding 15).
- After any node replacement, run `make seed TARGET=eks` and confirm every app is Synced (finding 5).
- Run the shared rows as one command without R2, then N1, O1, G1, X1 and M1 one at a time (findings 3 and 9).
- Before the LZ workload destroy, confirm no `guardduty-data` endpoint is left in the prod VPC (V4).
