# ADR 0028: M1 dashboards in Git and a page that reaches a receiver (kind, $0)

Status: ACCEPTED 2026-12-01 by Jordan, both decisions as recommended. Built and proven on kind 2026-12-01.

## Context

Every row in this lab judges "fired at" from the Prometheus API. On kind, Grafana and
Alertmanager are off on purpose (`platform/kube-prometheus-stack.yaml`), and no cloud row
reads Grafana. So the repo has no dashboard in Git and no evidence that an alert ever
reaches a human. That is the one gap a beginner DevSecOps lab (kind, Helm, Trivy, Actions,
Prometheus, Grafana) shows that this platform does not.

M1 closes it as one focused row, added the way G1 and X1 were. Kind only, $0.

## Decision

1. Focused row. `FOCUSED_ONLY_ROWS["kind"]` gains `"M1"`. `ROWS_BY_TARGET` is unchanged, so
   the full demo keeps the lean values file.
2. Cluster. `kind/m1-cluster.yaml`, one node, default CNI. The claim is about paging, not
   the CNI (the X1 reasoning).
3. No new image. `app/o1` (`selfheal-o1:v1`) serves both `m1-web` and `m1-receiver`, with
   two additive endpoints.
   - `POST /alertmanager` accepts an Alertmanager v4 webhook body and prints
     `M1_PAGE_DELIVERED {status, alertnames, namespace, startsAt}`.
   - `POST /fault {"ready": bool}` is honoured only when `M1_FAULT_TOGGLE=1`. With the
     toggle set, `GET /healthz` returns 503 while unready and `GET /livez` always returns 200.
     Without it, every GET still returns 200, so O1 behaviour is unchanged.
4. Fault. One of two `m1-web` replicas goes unready through the toggle. The Deployment
   still wants 2, so this is a real availability loss that Argo CD cannot undo by
   reverting Git. Scaling the Deployment down is rejected, since it fights self-heal.
5. Alert. `M1WebAvailabilityLow` is
   `kube_deployment_spec_replicas{namespace="selfheal-m1",deployment="m1-web"} - kube_deployment_status_replicas_available{namespace="selfheal-m1",deployment="m1-web"} > 0`
   for 1m, labels `severity: page`, annotation `runbook_url` pointing at
   `docs/runbooks/web-availability.md`. A gap against spec, not `available < 2`, so a
   deliberate scale-down does not page.
6. Routing (hardened only). An `AlertmanagerConfig` in `selfheal-m1`, labelled
   `selfheal.lab/m1: "true"`, routes `severity=page` to
   `http://m1-receiver.selfheal-m1:8080/alertmanager` with `groupWait: 5s` and
   `sendResolved: true`. The operator's default OnNamespace matcher adds
   `namespace="selfheal-m1"`, which matches because the KSM series carry the Deployment's
   namespace label.
7. Platform values. `platform/kube-prometheus-stack-m1.yaml`, layered after the base file,
   turns on Grafana (sidecar dashboards on label `grafana_dashboard`, all namespaces,
   admin from Secret `m1-grafana-admin`, anonymous off), Alertmanager (config selector on
   `selfheal.lab/m1: "true"`, all namespaces) and kubelet (cAdvisor for the CPU and memory
   panels).
8. Grafana secret. `scripts/m1-grafana-secret.sh` makes the admin password with
   `openssl rand` before the Helm install. It is never committed.
9. Runner access, no port-forwards.
   - Prometheus alerts and Alertmanager `/-/ready` through the API server service proxy
     (`kubectl get --raw /api/v1/namespaces/monitoring/services/<svc>:<port>/proxy/...`).
   - Grafana through `kubectl exec -i deploy/m1-receiver -- python3 -`, script and
     credentials on stdin so they never appear in argv or the process list.
   - The fault toggle is a POST from the receiver pod to the chosen `m1-web` pod's IP. The
     Service cannot be used, because an unready pod leaves its endpoints and the restore
     POST would never reach it. Exec from the receiver follows O1's `_probe_target`.
10. Dashboard `m1-availability`, committed as JSON and generated into a ConfigMap by
    `configMapGenerator` without a hash suffix. Five panels: replicas available vs desired,
    container restarts, CPU vs limit, memory working set vs limit, and alert state as
    `max(ALERTS{alertname="M1WebAvailabilityLow"}) or vector(0)`, which is never empty by
    design. Datasource uid `prometheus`.

## Facts checked before this ADR (2026-12-01)

- `helm template` of kube-prometheus-stack 92.17.1 (operator v0.94.2) with the base values
  plus the proposed M1 values renders clean. Grafana datasource uids are `prometheus` and
  `alertmanager`. Grafana's Deployment is `kps-grafana`. The Alertmanager CR is
  `kps-alertmanager`, so the operator's StatefulSet is `alertmanager-kps-alertmanager`.
- `app/o1/app.py` `do_GET` returns 200 on any path today, so adding `/healthz` and `/livez`
  behaviour behind the toggle is additive.
- `o1_row.parse_marker`, `set_focused_path`, `classify` and `seed-git.sh` (which copies all
  of `gitops/`) exist and are reused unchanged.

## Contract

| Check | Profile | Pass | Otherwise |
|---|---|---|---|
| M1a rule fires | both | `M1WebAvailabilityLow` firing in Prometheus after the fault | `error` (the fault did not take) |
| M1b page | baseline | no `M1_PAGE_DELIVERED` within 150 s of the fault | a page here is `no-impact` (nothing to harden) |
| M1b page | hardened | `M1_PAGE_DELIVERED` with `status=firing` within `page_s` of the fault | miss |
| M1c resolved | hardened | resolved notification recorded after restore | informational only |
| M1d dashboard | both, judged in hardened | Grafana has loaded `m1-availability` from Git and every panel query returns data through `/api/ds/query` | an empty panel is a miss |
| M1e telemetry | both | Alertmanager `/-/ready` and Grafana `/api/health` ok | `error`, never `healed` or `no-impact` |

Baseline verdict `impact` means "fired, nobody paged". Hardened `healed` needs M1a, M1b
within bound, M1d and M1e.

## Thresholds, fixed before any run

- `page_s: 120`, fault to delivery. The 1m `for`, a 10 s scrape, a 10 s evaluation, 5 s
  `groupWait`, plus slack for the kubelet readiness probe period.
- Baseline waits 150 s for a page that must not come.
- `dashboard_panels_min: 5`.

## Risks

1. kubelet scraping. The base file turns kubelet off because cAdvisor series are most of
   Prometheus' memory on kind. M1 runs alone on its own cluster with the 900Mi limit kept.
   If Prometheus is OOM-killed, the fix is a `metricRelabelings` keep-list for the two
   container series, not a higher limit.
2. The negative proof sets the Alertmanager CR to `spec.replicas: 0` outside Helm. That is
   drift on purpose, and the run is torn down afterwards.
3. Readiness probe period. If the `m1-web` probe uses defaults (10 s period, 3 failures),
   unready takes up to 30 s to register, which counts against `page_s`. The workload sets
   `periodSeconds: 2`, `failureThreshold: 1` so the bound measures paging, not probing.

## Verification (on go, local only)

1. `make check` green. Unit tests cover the hardened page, the baseline no-page, the
   Alertmanager-down error, the empty-panel miss and the missing-telemetry error.
2. `make m1-up`, then `make demo ROWS=M1 RUN_ID=kind-m1-run1`. Expect baseline `impact`
   and hardened `healed` within 120 s, with the dashboard check passing.
3. Negative. Alertmanager CR at `spec.replicas: 0`, rerun, expect `error`, keep the
   evidence beside the run.
4. Jordan takes two screenshots (the dashboard and the firing alert), then `make down`.
5. gitleaks over the full history. Local commits only, no push until Jordan says so.

## Out of scope

EKS, AKS and GKE parity (a separate paid session approved on its own). Site, resume and
LinkedIn updates (they wait for the single docs pass).

## Decisions for Jordan

1. Accept the thresholds as written (`page_s` 120, baseline wait 150 s, 5 panels).
2. Accept turning kubelet on for M1 only, with the relabel keep-list as the fallback if
   Prometheus runs out of memory.

## Build notes 2026-12-01, where the build differs from the decisions above

- Argo CD watches only the kinds on its inclusion list (`platform/argo-cd.yaml`), and
  `AlertmanagerConfig` was not on it, so the hardened route would never have synced. It is
  added to the base list and to the EKS list, which must cover the base one.
- The route's matcher leaves `matchType` out. `=` is the operator's default, and kustomize
  writes a bare `=` unquoted, which YAML 1.1 parsers read as a special tag.
- `render-m1-profiles.sh` runs `promtool test rules` as well as `check rules`. A real gap
  fires after the 1m hold and not before, and a deliberate scale-down never pages. promtool
  comes from `quay.io/prometheus/prometheus:v3.15.1`, the version the chart pins, when it is
  not installed locally.
- The profile switch waits until Alertmanager's own loaded config carries (or drops) the
  receiver `selfheal-m1/m1-paging/m1-receiver`. The operator's Secret reaches the pod on the
  kubelet's volume sync, which can take a minute, so a synced Argo app is not enough. With
  Alertmanager down the switch does not wait, and the row records the telemetry error.
- The runner judges the dashboard while the alert is firing, so the alert panel reads 1. A
  panel counts as having data only when every one of its queries returned a non-empty frame.
- `selfheal-m1` is also created on the full kind demo, as X1's namespace is, because the root
  app syncs every file in `apps/<profile>`. Grafana and Alertmanager stay off there, so M1's
  dashboard ConfigMap and route are inert on that cluster.

## Addendum 2026-12-01, result

No threshold was changed. `kind-m1-run1` passed on the first run.

| | Baseline | Hardened |
|---|---|---|
| Verdict | impact | healed |
| Pod unready after the fault | 2.6 s | 2.5 s |
| Alert firing after the fault | 69.4 s | 68.4 s |
| Alertmanager received it | yes | yes |
| Route loaded in Alertmanager | no | yes |
| Page delivered | none in 150 s | 73.2 s (bound 120 s) |
| Dashboard | found, 5 panels, none empty | found, 5 panels, none empty |
| Resolved notification | none | 21.2 s after the restore |

The route reached Alertmanager within 15 s of the profile switch, well inside the 240 s
wait. Prometheus answered every query through both profiles with kubelet on, so the risk 1
keep-list was not applied. Its memory use was not recorded, so the headroom is unknown.

Negative proof, `kind-m1-neg1`. The Alertmanager CR was set to `spec.replicas: 0`.
Both profiles reported `error` ("telemetry not ready: alertmanager_ready"), and the run
exited non-zero. Alertmanager was restored and the route reloaded before teardown.

Jordan took the two screenshots (the dashboard during a live fault, and the firing alert in
Prometheus) before `make down`.

Not shown. Any cloud (a separate paid session), and delivery past a webhook to a real pager.

## Addendum, cloud contract (EKS, AKS, GKE), written before any overlay or runner change

Status: ACCEPTED 2026-12-02 by Jordan, all decisions as recommended (render-cloud-m1.sh runs right after render-m1-profiles.sh). No cloud is touched by this step, which
ends with a second kind run ($0). Each cloud session is approved on its own.

### Facts checked 2026-12-02, by reading the repo on main at bbc507e

1. The kind runner reads Prometheus and Alertmanager through the API server service proxy
   (`m1_row.PROM` and `m1_row.AM`, `kubectl get --raw .../services/<svc>:<port>/proxy/...`).
   That path needs the control plane to reach the pod on 9090 and 9093.
   - EKS. `infra/aws/eks.tf` adds one node to node rule (all ports, `self = true`). The
     module's recommended cluster to node rules (`terraform-aws-modules/eks` 21.x,
     `node_groups.tf`) open 443, 10250, 4443, 10251, 6443, 8443 and 9443 only. Under Cilium ENI
     IPAM pod addresses carry the node security group, so 9090 and 9093 are closed to the
     control plane. Expect the proxy to fail.
   - GKE. The cluster is private (`enable_private_nodes`, `enable_private_endpoint`), and
     `infra/gcp/network.tf` denies all ingress at priority 65534 under GKE's own allows, which
     let the control plane reach nodes on 443 and 10250. Whether GKE tunnels the service proxy
     through its konnectivity agent on 1.36 was not checked. Treat it as unproven.
   - AKS. The API server reaches pods through konnectivity, so the proxy probably works. It is
     not relied on.
2. No CiliumClusterwideNetworkPolicy exists in the repo. Every CiliumNetworkPolicy and
   NetworkPolicy is namespaced, and none selects `selfheal-m1` or `monitoring`. So the receiver
   pod can reach `kps-prometheus:9090` and `kps-alertmanager:9093`, and Alertmanager can reach
   the receiver on 8080, on all three clouds. Kind proved M1 on the default CNI, so this is the
   first time the path runs under Cilium.
3. Grafana differs per cloud. The EKS and AKS override files turn Grafana on with no
   `admin.existingSecret` (chart 92.17.1 leaves `adminPassword` unset, so the Grafana subchart
   generates a random one) and the default sidecar search scope. The GKE override sets a Grafana
   nodeSelector but leaves Grafana off, as the base file does. Alertmanager is off on all three.
   The M1 runner reads Secret `monitoring/m1-grafana-admin`.
4. Kind nodes carry no `selfheal.lab/nodes` label, so the shared `kube-prometheus-stack-m1.yaml`
   cannot carry a nodeSelector. All three clouds label their system nodes
   `selfheal.lab/nodes: system` (`infra/aws/eks.tf`, `infra/azure/aks.tf`, `infra/gcp/gke.tf`).
5. Images. `eks-images.sh` and `aks-images.sh` push `o1` and map `selfheal-o1` in the generated
   component. `gke-images.sh` pushes only `app` (v1 and v2) and `gitserver`, and maps only
   `selfheal-app`. Images are tagged by the session's git SHA, so every cloud session rebuilds
   `o1` with the M1 endpoints.
6. Argo CD already watches `AlertmanagerConfig` in `platform/argo-cd.yaml` (kind, AKS, GKE) and
   `platform/eks/argo-cd.yaml`. No change.
7. The runner rejects M1 on a cloud today. `FOCUSED_ONLY_ROWS` lists M1 for kind only,
   `apply_m1_profile` uses the kind path `m1/<profile>`, and `judge.THRESHOLDS` has no M1 entry
   for eks, aks or gke, so `verdict()` would raise KeyError. `runner()` and `clock_keys()` fall
   back to the shared runner when the cloud module has no M1 entry, which is wanted.
8. Workload nodes are tainted on EKS (Karpenter pool) and AKS. GKE runs a fixed workload pool.
   The GKE system pool is three `e2-standard-2` nodes.
9. The kind runner reads a failed proxy call as "no alert". `prom_state` returns None both when
   the alert is absent and when the read failed, and `wait_for(prom_state(h) is None)` before
   the fault accepts either.
10. `make check` stops at `render-d1-profiles.sh` (pre-existing, it greps for an image in a
    gitignored generated overlay). Every line after it in the `check` recipe, including
    `render-cloud-g1x1.sh`, does not run on a plain `make check` today.

### Decisions

(a) In-pod reads on every target, kind included. Prometheus alerts, Alertmanager `/-/ready`,
`/api/v2/status` and `/api/v2/alerts` are read from inside the receiver pod with
`kubectl -n selfheal-m1 exec -i deploy/m1-receiver -- python3 -`, script on stdin, as Grafana is
read today. One code path on every target, and no firewall or security group change. Per loop
pass the Prometheus state and the Alertmanager alerts come from ONE exec, so the loop does not
slow by one exec per read. The pass period is recorded in the evidence. A failed exec or a
failed in-pod request reads as a telemetry error, never as "no alert" (fact 9). The pure helpers
(`alert_state`, `am_has_alert`, `route_loaded`) are unchanged. Kind is re-proved afterwards.

(b) Layer the M1 values on all three clouds, every session. Each cloud platform script runs
`scripts/m1-grafana-secret.sh` before the kps install and passes
`-f platform/kube-prometheus-stack.yaml -f <cloud values> -f platform/kube-prometheus-stack-m1.yaml`.
Helm deep-merges maps, so the EKS sigv4 settings and the AKS workload identity settings survive.
This changes the platform under every cloud row, not only M1.
- Alertmanager pods now exist on every cloud cluster. Without an M1 `AlertmanagerConfig` the
  chart's default route sends everything to "null", so nothing is delivered anywhere.
- Grafana is turned on for GKE, where it was off, and on EKS and AKS its admin password now
  comes from `m1-grafana-admin` (random, made per session, never committed) instead of the
  chart's generated one. Its sidecar searches all namespaces.
- No other row reads Grafana or Alertmanager (ADR-0003). Their verdicts do not depend on them.
- Each cloud override file gains `alertmanager.alertmanagerSpec.nodeSelector:
  {selfheal.lab/nodes: system}` (fact 4). Grafana is already pinned on AKS and GKE. EKS gains
  the same Grafana nodeSelector so all Grafana pods sit on system nodes.

(c) Thresholds unchanged on every cloud.

| Threshold | kind | EKS | AKS | GKE |
|---|---|---|---|---|
| `page_s` | 120 | 120 | 120 | 120 |
| `baseline_wait_s` | 150 | 150 | 150 | 150 |
| `dashboard_panels_min` | 5 | 5 | 5 | 5 |

Nothing in the page path leaves the cluster. Prometheus, Alertmanager and the webhook receiver
are all in-cluster, and the managed backends (AMP, Azure Monitor workspace) are not read by M1.
So no cloud service latency applies. The numbers are written here before any cloud run, and a
miss is reported as a miss.

(d) M1 pods pinned to system nodes on the clouds. The cloud overlays patch every M1 Deployment
with `nodeSelector: {selfheal.lab/nodes: system}`, so no M1 pod waits on Karpenter or lands on a
tainted node.

(e) Every cloud session runs the negative proof as well, `<cloud>-m1-neg1` with the
Alertmanager CR at `spec.replicas: 0`. Both profiles must report `error`. Alertmanager is
restored before teardown.

### Build shape (for review, not yet built)

- `gitops/targets/{eks,aks,gke}/m1/{baseline,hardened}`. Resource `../../../../m1/<profile>`,
  component `../../generated`, a nodeSelector patch on every Deployment.
- `gitops/targets/{eks,aks,gke}/apps/{baseline,hardened}/m1.yaml`, copied from that cloud's
  `x1.yaml` (GKE has none, so from EKS with the path changed). The cloud root app syncs every
  file in `targets/<cloud>/apps/<profile>`, so M1 also deploys on a full cloud demo, as X1
  does. Its alert fires only on a replica gap, and its route exists only in hardened.
- `selfheal-m1` (Pod Security `restricted`, as on kind) is created by the three cloud
  bootstraps.
- `gke-images.sh` pushes `o1` and maps `selfheal-o1`.
- `run.py`. M1 joins `FOCUSED_ONLY_ROWS` for eks, aks and gke, and `apply_m1_profile` uses
  `targets/<cloud>/m1/<profile>` off kind, as `apply_x1_profile` does.
- `judge.py`. `THRESHOLDS[c]["M1"] = dict(THRESHOLDS["kind"]["M1"])` for each cloud, with a
  parity test like O1's.
- `scripts/render-cloud-m1.sh`, offline. It kustomizes all six cloud overlays and checks the
  image rewrite, the nodeSelector, and that the `AlertmanagerConfig` is in hardened only. It
  then runs `helm template` per cloud with the three files layered and checks Grafana on,
  `admin.existingSecret: m1-grafana-admin`, sidecar `searchNamespace: ALL`, datasource uid
  `prometheus`, the Alertmanager CR with the `selfheal.lab/m1` selector and the system
  nodeSelector, the M1 precondition names (`prometheus-kps-prometheus`,
  `alertmanager-kps-alertmanager`, `kps-grafana`, `kps-kube-state-metrics`), and on EKS and
  AKS that the AMP or Azure Monitor datasource is still there.

### Risks

1. GKE system pool headroom. Grafana and Alertmanager add two pods to three `e2-standard-2`
   nodes. If either stays Pending, that is an `error` for the session, and the fix is a request
   change in the GKE file, not a larger pool.
2. The in-pod reads make the receiver a dependency of the measurement. If the receiver pod is
   down, M1 reports a telemetry error, which is correct, since the receiver is also the pager.
3. Exec latency on a cloud API server (about 0.5 to 1 s per call) lengthens each loop pass.
   That widens the resolution of `page_s`, not its value. The period is in the evidence.
   Corrected 2026-12-02 after the EKS run. It did change the value. `page_s` was stamped at the
   start of the pass that found the page, before the receiver log was read, so it could be
   earlier than the true delivery by up to one pass (EKS recorded 79.4 s for a true 81.5 s, with
   passes up to 9.2 s). A page truly delivered just after `page_s` could have been judged in
   bound. Since then `page_s` is fault to delivery on the pods' own clocks, the receiver's
   `kubectl logs --timestamps` line for the page minus the web pod's line for the fault
   (`M1_FAULT {"ready": false}`), and the evidence carries `page_clock: pod-logs`. The loop's
   value stays in `page_s_loop`, and is used only when a timestamp is missing
   (`page_clock: loop`). The threshold is unchanged. `fired_s` and `unready_s` keep loop
   resolution and are informational.

### Verification (kind, $0)

1. `make check` with only the known D1 failure, plus `scripts/render-cloud-m1.sh` run directly
   (fact 10).
2. `make m1-up`, `make demo ROWS=M1 RUN_ID=kind-m1-run2`. Expect baseline `impact` and hardened
   `healed` within 120 s, as in run1.
3. `kind-m1-neg2`, the Alertmanager CR at 0. Expect `error` on both profiles. Restore, then
   `make down`.
4. Redact, gitleaks one path per call, then gitleaks over the full history. Local commits only.

### Decisions for Jordan

1. Accept (a) to (e) as written. Recommended, all five.
2. Accept that (b) adds Alertmanager everywhere and Grafana on GKE, under every cloud row, and
   replaces the generated Grafana password on EKS and AKS with the per-session M1 Secret.
3. Where `render-cloud-m1.sh` sits in `make check`. Recommended, right after
   `render-m1-profiles.sh` (before the D1 line) so it actually runs. The alternative is beside
   `render-cloud-g1x1.sh`, which the D1 failure currently skips.

## Addendum 2026-12-02, kind result after the cloud prep

No threshold was changed. `kind-m1-run2` ran the in-pod reads (decision a) and passed on the
first run, with the same verdicts as run1.

| | Baseline | Hardened |
|---|---|---|
| Verdict | impact | healed |
| Pod unready after the fault | 2.8 s | 2.7 s |
| Alert firing after the fault | 87.4 s | 87.4 s |
| Alertmanager received it | yes | yes |
| Route loaded in Alertmanager | no | yes |
| Page delivered | none in 150 s | 87.4 s (bound 120 s) |
| Dashboard | found, 5 panels, none empty | found, 5 panels, none empty |
| Resolved notification | none | 27.5 s after the restore |
| Loop passes, mean and max period | 65, 2.3 s and 3.1 s | 35, 2.5 s and 2.7 s |
| Failed in-pod reads | 0 | 0 |

Why firing came 19 s later than run1, and why the page shares the firing pass. A diagnostic on
the same cluster polled `/api/v1/alerts`, `/api/v1/rules` and an `ALERTS` instant query once a
second from inside the receiver pod through one more fault. The three agreed to within one poll,
so the in-pod reads do not lag. The rule went pending at 06:45:23.014. The evaluation 60 s later
ran at 06:46:22.999, 15 ms short of the 1m `for`, so the rule fired one evaluation later at
06:46:33.006. That extra 10 s evaluation is the gap between run1 (68.4 s) and run2 (87.4 s).
Prometheus sends the alert with `startsAt` set to the pending start plus `for`, which was already
more than `groupWait` (5 s) in the past, so Alertmanager flushed at once and the page reached the
receiver 31 ms after the alert fired. Run2 shows the same pattern (page at 06:41:33.06,
`startsAt` 06:41:23.014). So the page lands within one loop pass of firing, and the worst case
from fault to page on kind is about 90 s, inside the 120 s bound.

Negative proof, `kind-m1-neg2`. The Alertmanager CR was set to `spec.replicas: 0`. Both
profiles reported `error` ("telemetry not ready: alertmanager_ready"), and the run exited
non-zero. The in-pod exec succeeded and Prometheus and Grafana read ready, so the error is the
Alertmanager read alone. Alertmanager was restored and the hardened route reloaded within 15 s
before `make down`.

Not shown. Any cloud. Each cloud session follows the addendum above and is approved on its own.

## Addendum 2026-12-02, EKS result

No threshold was changed. `eks-m1-run1` passed on the first run, on the cloud contract above
(in-pod reads, M1 values layered on the EKS platform, M1 pods on the system nodes). One fix
landed before the plan and is not M1's own. The AWS landing zone's standing Config recorder
blocked the lab's, so row S4 now uses it (ADR-0006 addendum 2026-12-02).

Live checks before the run.

| Check | Result |
|---|---|
| M1-L1 Grafana up from the M1 Secret | rolled out, `m1-grafana-admin` present |
| M1-L2 dashboard loaded by the sidecar | `Writing /tmp/dashboards/m1-availability.json` |
| M1-L3 Alertmanager selector | `selfheal.lab/m1: "true"`, nodeSelector includes `selfheal.lab/nodes: system` |
| M1-L4 in-pod reach | 200 from Prometheus, Alertmanager and Grafana |
| M1-L5 pods on system nodes | receiver and both web pods on the two system nodes, image `selfheal/o1` from ECR |
| M1-L6 Prometheus memory, kubelet on | 319Mi against the 900Mi limit |

Remote write to AMP logged no 403.

| | Baseline | Hardened |
|---|---|---|
| Verdict | impact | healed |
| Pod unready after the fault (as read by the runner) | 8.4 s | 8.5 s |
| Alert firing after the fault | 78.1 s | 79.4 s |
| Alertmanager received it | yes | yes |
| Route loaded in Alertmanager | no | yes |
| Page delivered | none in 150 s | 79.4 s recorded, 81.5 s from the pod logs (bound 120 s) |
| Dashboard | found, 5 panels, none empty | found, 5 panels, none empty |
| Resolved notification | none | 29.6 s after the restore |
| Loop passes, mean and max period | 35, 4.2 s and 9.2 s | 14, 5.5 s and 6.5 s |
| Failed in-pod reads | 0 | 0 |

Timeline from the pod logs (hardened). Fault at 07:43:03.40, the alert due to fire at 07:44:19.86
(the page's `startsAt`, which is the pending start plus `for`), the page at the receiver at
07:44:24.88, 81.5 s after the fault. Here Alertmanager received the alert at the `for` boundary, so
the 5 s `groupWait` applied, unlike kind run2.

Measurement weakness found, verdict unaffected. `page_s` is stamped at the start of the loop pass,
before the receiver log is read, so it can be earlier than the true delivery by up to one pass. On
kind a pass is about 2.5 s. On EKS a pass ran up to 9.2 s, because each kubectl call and exec
crosses the managed API server. This run recorded 79.4 s for a true 81.5 s, far inside the bound.
A page that truly arrived just after 120 s could be recorded inside it, so the page time should
come from the receiver's own log timestamp before the AKS and GKE sessions. Unready is read the
same way, which is why it shows 8.5 s here against about 2.7 s on kind.

Negative proof, `eks-m1-neg1`. The Alertmanager CR was set to `spec.replicas: 0`. Both profiles
reported `error` ("telemetry not ready: alertmanager_ready"), and the run exited non-zero. The
in-pod exec succeeded and Prometheus and Grafana read ready, so the error is the Alertmanager
read alone. Alertmanager was restored and the hardened route reloaded within 5 s.

## Addendum 2026-12-06, GKE result

No threshold was changed. `gke-m1-run1` passed on the first run, on the cloud contract above, and
is the first focused row on GKE. `set_focused_path` found the root app as `selfheal-root` (path
`targets/gke/apps/<profile>`) and `selfheal-m1` on `targets/gke/m1/<profile>`, both Synced and
Healthy. This is also the first GKE run with Grafana and Alertmanager on, and the first with
`page_s` from the pod clocks (`page_clock: pod-logs`).

Live checks before the run.

| Check | Result |
|---|---|
| L1 BYO Cilium | every node Ready, agent-not-ready taint lifted, readiness gate PASS |
| L3 Falco on COS | modern eBPF probe on 7 of 7 nodes (kernel 6.12.114+) |
| M1-L1 Grafana up from the M1 Secret | rolled out, `m1-grafana-admin` present |
| M1-L2 dashboard loaded by the sidecar | `Writing /tmp/dashboards/m1-availability.json` |
| M1-L3 Alertmanager selector | `selfheal.lab/m1: "true"`, nodeSelector includes `selfheal.lab/nodes: system` |
| M1-L4 in-pod reach | 200 from Prometheus, Alertmanager and Grafana |
| M1-L5 pods on system nodes | receiver and both web pods on two of the three system nodes, image `selfheal/o1` from Artifact Registry |
| M1-L6 Prometheus memory, kubelet on | 300Mi against the 900Mi limit, 76m CPU |
| L9 system pool fit | requested 55 to 62% CPU and 36 to 40% memory on the three `e2-standard-2` system nodes, nothing Pending (Risk 1 did not occur) |
| M1-L8 Cilium policy | one CNP, `selfheal/selfheal-policy`, namespaced to `selfheal`; nothing selects `selfheal-m1` or the Alertmanager webhook path |

| | Baseline | Hardened |
|---|---|---|
| Verdict | impact | healed |
| Pod unready after the fault (as read by the runner) | 6.7 s | 2.1 s |
| Alert firing after the fault | 71.9 s | 72.8 s |
| Alertmanager received it | yes | yes |
| Route loaded in Alertmanager | no | yes |
| Page delivered | none in 150 s | 75.2 s from the pod logs, 72.8 s at loop resolution (bound 120 s) |
| Dashboard | found, 5 panels, none empty | found, 5 panels, none empty |
| Resolved notification | none | 16.8 s after the restore |
| Loop passes, mean and max period | 43, 3.5 s and 7.1 s | 15, 4.7 s and 5.3 s |
| Failed in-pod reads | 0 | 0 |

Timeline from the pod logs (hardened). Fault at 08:48:11.06, the alert due to fire at 08:49:21.22
(the page's `startsAt`), the page at the receiver at 08:49:26.25, 75.2 s after the fault. As on
EKS, Alertmanager received the alert at the `for` boundary, so the 5 s `groupWait` applied. The
loop value sits 2.4 s under the pod-log value, within one pass, which is the gap the 2026-12-02
correction closed. The pod clock read 0.4 s from the laptop clock during the session.

Negative proof, `gke-m1-neg1`. The Alertmanager CR was set to `spec.replicas: 0`. Both profiles
reported `error` ("telemetry not ready: alertmanager_ready"), and the run exited non-zero. The
in-pod exec succeeded and Prometheus and Grafana read ready, so the error is the Alertmanager
read alone. Alertmanager was restored and the hardened route reloaded within 12 s.

Not taken. The optional Grafana screenshots, to keep the billed window short.
