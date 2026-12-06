# Self-healing run `gke-m1-run1` (gke)

- Started 2026-12-06T08:43:46.169Z, finished 2026-12-06T08:49:46.911Z
- Rows: M1 (partial run)
- Overall: **PASS** (every hardened row must be healed; nothing is skipped)

## Verdicts

| Row | Baseline | Hardened | Hardened detail |
|---|---|---|---|
| M1 | impact | **healed** | paged in 75.191s on the pod clocks (alert first seen firing at 72.767s) True, dashboard loaded from Git with every panel returning data True, resolved notification 16.757s after restore (informational) |

## Per row

### M1

**Steady-state hypothesis:** When one of two web replicas goes unready, the availability alert fires and an AlertmanagerConfig delivers the page to the receiver within 120 seconds of the fault, and Grafana has loaded the availability dashboard from Git with all five panels returning data, where the baseline alert fires and nobody is paged.

Healing control: An AlertmanagerConfig routes the availability page to a receiver, and Grafana loads the availability dashboard from Git with every panel returning data. Thresholds (gke): `{"page_s": 120, "baseline_wait_s": 150, "dashboard_panels_min": 5}`

| Profile | Event at T0 | Detected | Recovered | Requests | Failed | Error rate | Burn rate | Alerts fired | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| baseline | 08:44:06 | 72s |  |  |  |  |  | - | impact: the alert was first seen firing at 71.916s (Alertmanager received it: True) and no page reached the receiver in 150s |
| hardened | 08:47:53 | 73s | 75s |  |  |  |  | - | healed: paged in 75.191s on the pod clocks (alert first seen firing at 72.767s) True, dashboard loaded from Git with every panel returning data True, resolved notification 16.757s after restore (informational) |

## Environment

```json
{
  "preconditions": {
    "context": "selfheal-gke",
    "api_ready": true,
    "metrics_api": true,
    "argocd/argocd-application-controller": true,
    "gitops/gitserver": true,
    "monitoring/kps-kube-state-metrics": true,
    "monitoring/prometheus-kps-prometheus": true,
    "monitoring/alertmanager-kps-alertmanager": true,
    "monitoring/kps-grafana": true,
    "m1_synced": true
  },
  "versions": {
    "repo_commit": "9e397c489b9e67e5bf1a4fd645d875e1529b8aed",
    "cilium": "quay.io/cilium/cilium:v1.20.4@sha256:20fe92e4c86641233a450098c158d2d29085f3419931ab6bf681d2485dedf16e",
    "falco": "docker.io/falcosecurity/falco:0.45.2",
    "falco-talon": "docker.io/falcosecurity/falco-talon:0.3.0",
    "argo-rollouts": "quay.io/argoproj/argo-rollouts:v1.10.1",
    "external-secrets": "ghcr.io/external-secrets/external-secrets:v2.14.0",
    "cert-manager": "quay.io/jetstack/cert-manager-controller:v1.21.3",
    "chaos-controller-manager": "ghcr.io/chaos-mesh/chaos-mesh:v2.8.7",
    "reloader-reloader": "ghcr.io/stakater/reloader:v1.4.23",
    "keda-operator": "ghcr.io/kedacore/keda:2.21.0",
    "rabbitmq": null,
    "qworker": null,
    "q2-signal": null,
    "q2-target": null,
    "vpa-vertical-pod-autoscaler-recommender": null,
    "q3-target": null,
    "n1-server": null,
    "n1-client": null,
    "n1-denied": null,
    "o1-controller": null,
    "o1-alert-receiver": null,
    "kubernetes": "v1.36.6-gke.1146000",
    "web_image": "us-central1-docker.pkg.dev/<gcp-project>/selfheal/app:9e397c4-v1",
    "node_os_images": [
      "Container-Optimized OS from Google"
    ],
    "node_kernels": [
      "6.12.114+"
    ]
  }
}
```

M1 records Prometheus alert state, whether Alertmanager received the alert and had loaded the route, every `M1_PAGE_DELIVERED` line the receiver printed after the fault, and Grafana's own answer for the dashboard and each panel query through `/api/ds/query`. Grafana is read from inside the receiver pod with the credentials on stdin, so they are in no argv and no evidence file.
