# Self-healing run `kind-m1-run3` (kind)

- Started 2026-12-02T08:27:29.841Z, finished 2026-12-02T08:32:48.596Z
- Rows: M1 (partial run)
- Overall: **PASS** (every hardened row must be healed; nothing is skipped)

## Verdicts

| Row | Baseline | Hardened | Hardened detail |
|---|---|---|---|
| M1 | impact | **healed** | paged in 80.489s (fired at 82.588s) True, dashboard loaded from Git with every panel returning data True, resolved notification 27.422s after restore (informational) |

## Per row

### M1

**Steady-state hypothesis:** When one of two web replicas goes unready, the availability alert fires and an AlertmanagerConfig delivers the page to the receiver within 120 seconds of the fault, and Grafana has loaded the availability dashboard from Git with all five panels returning data, where the baseline alert fires and nobody is paged.

Healing control: An AlertmanagerConfig routes the availability page to a receiver, and Grafana loads the availability dashboard from Git with every panel returning data. Thresholds (kind): `{"page_s": 120, "baseline_wait_s": 150, "dashboard_panels_min": 5}`

| Profile | Event at T0 | Detected | Recovered | Requests | Failed | Error rate | Burn rate | Alerts fired | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| baseline | 08:27:32 | 82s |  |  |  |  |  | - | impact: the alert fired at 82.346s (Alertmanager received it: True) and no page reached the receiver in 150s |
| hardened | 08:30:55 | 83s | 80s |  |  |  |  | - | healed: paged in 80.489s (fired at 82.588s) True, dashboard loaded from Git with every panel returning data True, resolved notification 27.422s after restore (informational) |

## Environment

```json
{
  "preconditions": {
    "context": "kind-selfheal",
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
    "repo_commit": "4727f65429d434e3b7f8fa52e4ab7dcf086ac7d8-dirty",
    "cilium": null,
    "falco": null,
    "falco-talon": null,
    "argo-rollouts": null,
    "external-secrets": null,
    "cert-manager": null,
    "chaos-controller-manager": null,
    "reloader-reloader": null,
    "keda-operator": null,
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
    "kubernetes": "v1.37.0"
  }
}
```

M1 records Prometheus alert state, whether Alertmanager received the alert and had loaded the route, every `M1_PAGE_DELIVERED` line the receiver printed after the fault, and Grafana's own answer for the dashboard and each panel query through `/api/ds/query`. Grafana is read from inside the receiver pod with the credentials on stdin, so they are in no argv and no evidence file.
