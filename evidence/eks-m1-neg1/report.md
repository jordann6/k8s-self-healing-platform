# Self-healing run `eks-m1-neg1` (eks)

- Started 2026-12-02T07:47:57.246Z, finished 2026-12-02T07:50:09.717Z
- Rows: M1 (partial run)
- Overall: **FAIL** (every hardened row must be healed; nothing is skipped)

## Verdicts

| Row | Baseline | Hardened | Hardened detail |
|---|---|---|---|
| M1 | error | **error** | M1 telemetry not ready: alertmanager_ready |

## Per row

### M1

**Steady-state hypothesis:** When one of two web replicas goes unready, the availability alert fires and an AlertmanagerConfig delivers the page to the receiver within 120 seconds of the fault, and Grafana has loaded the availability dashboard from Git with all five panels returning data, where the baseline alert fires and nobody is paged.

Healing control: An AlertmanagerConfig routes the availability page to a receiver, and Grafana loads the availability dashboard from Git with every panel returning data. Thresholds (eks): `{"page_s": 120, "baseline_wait_s": 150, "dashboard_panels_min": 5}`

| Profile | Event at T0 | Detected | Recovered | Requests | Failed | Error rate | Burn rate | Alerts fired | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| baseline | 07:49:01 |  |  |  |  |  |  | - | error: M1 telemetry not ready: alertmanager_ready |
| hardened | 07:49:52 |  |  |  |  |  |  | - | error: M1 telemetry not ready: alertmanager_ready |

## Environment

```json
{
  "preconditions": {
    "context": "selfheal-eks",
    "api_ready": true,
    "argocd/argocd-application-controller": true,
    "gitops/gitserver": true,
    "monitoring/kps-kube-state-metrics": true,
    "monitoring/prometheus-kps-prometheus": true,
    "monitoring/alertmanager-kps-alertmanager": true,
    "monitoring/kps-grafana": true,
    "m1_synced": true
  },
  "versions": {
    "repo_commit": "db262530e51413ff318ff49afba145c78bd6e8cd-dirty",
    "cilium": "quay.io/cilium/cilium:v1.20.4@sha256:20fe92e4c86641233a450098c158d2d29085f3419931ab6bf681d2485dedf16e",
    "falco": "docker.io/falcosecurity/falco:0.45.2",
    "falco-talon": "docker.io/falcosecurity/falco-talon:0.3.0",
    "argo-rollouts": "quay.io/argoproj/argo-rollouts:v1.10.1",
    "external-secrets": "ghcr.io/external-secrets/external-secrets:v2.14.0",
    "cert-manager": "quay.io/jetstack/cert-manager-controller:v1.21.3",
    "chaos-controller-manager": "ghcr.io/chaos-mesh/chaos-mesh:v2.8.7",
    "reloader-reloader": "ghcr.io/stakater/reloader:v1.4.23",
    "keda-operator": "ghcr.io/kedacore/keda:2.21.0",
    "rabbitmq": "rabbitmq:3.13.7-management",
    "qworker": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/qworker:db26253",
    "q2-signal": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/q2:db26253",
    "q2-target": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/q2:db26253",
    "vpa-vertical-pod-autoscaler-recommender": "registry.k8s.io/autoscaling/vpa-recommender:1.8.1",
    "q3-target": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/q3:db26253",
    "n1-server": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/n1:db26253",
    "n1-client": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/n1:db26253",
    "n1-denied": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/n1:db26253",
    "o1-controller": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/o1:db26253",
    "o1-alert-receiver": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/o1:db26253",
    "karpenter": "public.ecr.aws/karpenter/controller:1.15.1@sha256:8314ff9c6bca66372031e80532c18025bbe6d34eae2443849d9ff02796fb09c8",
    "kubernetes": "v1.36.5-eks-91f89a9",
    "web_image": "<lab-account>.dkr.ecr.us-east-1.amazonaws.com/selfheal/app:db26253-v1",
    "workload_ami": [
      "ami-06a06cf9029fd12aa"
    ]
  }
}
```

M1 records Prometheus alert state, whether Alertmanager received the alert and had loaded the route, every `M1_PAGE_DELIVERED` line the receiver printed after the fault, and Grafana's own answer for the dashboard and each panel query through `/api/ds/query`. Grafana is read from inside the receiver pod with the credentials on stdin, so they are in no argv and no evidence file.
