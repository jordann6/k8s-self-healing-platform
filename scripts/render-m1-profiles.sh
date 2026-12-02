#!/usr/bin/env bash
# Render M1 profiles and pin the paging and dashboard contract offline (ADR-0028).
# promtool runs locally if installed, else from the Prometheus image the chart pins.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
PROMETHEUS_IMAGE="${PROMETHEUS_IMAGE:-quay.io/prometheus/prometheus:v3.15.1}"

kubectl kustomize "$root/gitops/m1/baseline" >"$tmp/baseline.yaml"
kubectl kustomize "$root/gitops/m1/hardened" >"$tmp/hardened.yaml"
jq empty "$root/gitops/m1/base/m1-availability.json"
[[ -s "$root/docs/runbooks/web-availability.md" ]] || {
	echo "render-m1: docs/runbooks/web-availability.md is missing" >&2
	exit 1
}

python3 - "$tmp/baseline.yaml" "$tmp/hardened.yaml" "$tmp/rules.yaml" <<'PY'
import json
import pathlib
import sys
import yaml


def documents(path):
    return [doc for doc in yaml.safe_load_all(pathlib.Path(path).read_text()) if doc]


baseline, hardened = map(documents, sys.argv[1:3])
for docs in (baseline, hardened):
    assert not any(d["kind"] == "Secret" for d in docs), "no Secret is ever rendered from Git"
assert not any(d["kind"] == "AlertmanagerConfig" for d in baseline), "baseline must not route pages"

amc = [d for d in hardened if d["kind"] == "AlertmanagerConfig"]
assert len(amc) == 1, "hardened routes pages with exactly one AlertmanagerConfig"
amc = amc[0]
assert amc["metadata"]["labels"] == {"selfheal.lab/m1": "true"}
route = amc["spec"]["route"]
assert route["groupWait"] == "5s" and route["matchers"] == [{"name": "severity", "value": "page"}]
hook = amc["spec"]["receivers"][0]["webhookConfigs"][0]
assert hook == {"url": "http://m1-receiver.selfheal-m1:8080/alertmanager", "sendResolved": True}

rule = next(d for d in hardened if d["kind"] == "PrometheusRule")
assert rule == next(d for d in baseline if d["kind"] == "PrometheusRule"), "both profiles carry the same rule"
alert = rule["spec"]["groups"][0]["rules"][0]
assert alert["alert"] == "M1WebAvailabilityLow" and alert["for"] == "1m"
assert "kube_deployment_spec_replicas" in alert["expr"] and "kube_deployment_status_replicas_available" in alert["expr"]
assert alert["labels"] == {"severity": "page"} and alert["annotations"]["runbook_url"]
pathlib.Path(sys.argv[3]).write_text(yaml.safe_dump({"groups": rule["spec"]["groups"]}))

cm = next(d for d in hardened if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "m1-dashboard")
assert cm["metadata"]["labels"] == {"grafana_dashboard": "1"}
dash = json.loads(cm["data"]["m1-availability.json"])
assert dash["uid"] == "m1-availability" and len(dash["panels"]) >= 5
for panel in dash["panels"]:
    assert panel["targets"], f"panel {panel['title']} has no query"
    for target in panel["targets"]:
        assert target["datasource"]["uid"] == "prometheus", panel["title"]

web = next(d for d in hardened if d["kind"] == "Deployment" and d["metadata"]["name"] == "m1-web")
assert web["spec"]["replicas"] == 2
c = web["spec"]["template"]["spec"]["containers"][0]
assert {"name": "M1_FAULT_TOGGLE", "value": "1"} in c["env"]
assert c["readinessProbe"]["httpGet"]["path"] == "/healthz" and c["readinessProbe"]["periodSeconds"] == 2
assert c["readinessProbe"]["failureThreshold"] == 1 and c["livenessProbe"]["httpGet"]["path"] == "/livez"
assert c["resources"]["limits"].get("cpu") and c["resources"]["limits"].get("memory"), "panels compare to limits"
receiver = next(d for d in hardened if d["kind"] == "Deployment" and d["metadata"]["name"] == "m1-receiver")
assert not any(e["name"] == "M1_FAULT_TOGGLE" for e in receiver["spec"]["template"]["spec"]["containers"][0]["env"])
print("M1 profiles: baseline has the rule and no route; hardened routes severity=page to the receiver; "
      "dashboard has 5 panels on uid prometheus")
PY

# A real gap fires after the 1m hold, a pending gap does not, and a deliberate
# scale-down never pages (ADR-0028 decision 5).
cat >"$tmp/rules_test.yaml" <<'EOF'
rule_files: [rules.yaml]
evaluation_interval: 10s
tests:
  - interval: 10s
    input_series:
      - series: 'kube_deployment_spec_replicas{namespace="selfheal-m1",deployment="m1-web"}'
        values: '2x30'
      - series: 'kube_deployment_status_replicas_available{namespace="selfheal-m1",deployment="m1-web"}'
        values: '2x5 1x25'
    alert_rule_test:
      - {eval_time: 90s, alertname: M1WebAvailabilityLow, exp_alerts: []}
      - eval_time: 130s
        alertname: M1WebAvailabilityLow
        exp_alerts:
          - exp_labels: {severity: page, namespace: selfheal-m1, deployment: m1-web}
            exp_annotations:
              summary: m1-web has 1 replica(s) fewer available than desired
              runbook_url: docs/runbooks/web-availability.md
  - interval: 10s
    input_series:
      - series: 'kube_deployment_spec_replicas{namespace="selfheal-m1",deployment="m1-web"}'
        values: '2x5 1x25'
      - series: 'kube_deployment_status_replicas_available{namespace="selfheal-m1",deployment="m1-web"}'
        values: '2x5 1x25'
    alert_rule_test:
      - {eval_time: 240s, alertname: M1WebAvailabilityLow, exp_alerts: []}
EOF

if command -v promtool >/dev/null 2>&1; then
	(cd "$tmp" && promtool check rules rules.yaml && promtool test rules rules_test.yaml)
else
	docker run --rm --entrypoint /bin/sh -v "$tmp:/rules:ro" -w /rules "$PROMETHEUS_IMAGE" \
		-c 'promtool check rules rules.yaml && promtool test rules rules_test.yaml'
fi
