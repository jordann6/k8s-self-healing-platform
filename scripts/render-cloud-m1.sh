#!/usr/bin/env bash
# Render row M1 for EKS, AKS and GKE offline and pin the cloud contract (ADR-0028 cloud addendum).
# Needs no cloud account. A placeholder generated component stands in when `make <cloud>-images` has
# not written one. Two halves:
#   1. the six cloud overlays and their Argo CD applications (kustomize);
#   2. kube-prometheus-stack per cloud with the base, cloud and M1 values layered (helm template),
#      placeholders left as literal strings.
#
#   scripts/render-cloud-m1.sh            all three clouds
#   scripts/render-cloud-m1.sh gke        one cloud
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
clouds=("$@")
[[ $# -eq 0 ]] && clouds=(eks aks gke)
kps_version="${KPS_VERSION:-$(awk '$1 == "KPS_VERSION" {print $3}' "$root/Makefile")}"
[[ -n "$kps_version" ]] || { echo "render-cloud-m1: no KPS_VERSION" >&2; exit 1; }
out="$(mktemp -d)"
placeholder=""
cleanup() {
	for g in $placeholder; do rm -rf "$g"; done
	rm -rf "$out"
}
trap cleanup EXIT

for cloud in "${clouds[@]}"; do
	gen="$root/gitops/targets/$cloud/generated"
	if [[ ! -f "$gen/kustomization.yaml" ]]; then
		placeholder="$placeholder $gen"
		mkdir -p "$gen"
		cat >"$gen/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1alpha1
kind: Component
images:
  - {name: selfheal-app, newName: registry.invalid/selfheal/app, newTag: placeholder}
  - {name: selfheal-o1, newName: registry.invalid/selfheal/o1, newTag: placeholder}
YAML
	fi
	for p in baseline hardened; do
		kubectl kustomize "$root/gitops/targets/$cloud/m1/$p" >"$out/$cloud-m1-$p.yaml"
	done
	helm template kps prometheus-community/kube-prometheus-stack --version "$kps_version" -n monitoring \
		-f "$root/platform/kube-prometheus-stack.yaml" -f "$root/platform/$cloud/kube-prometheus-stack.yaml" \
		-f "$root/platform/kube-prometheus-stack-m1.yaml" >"$out/$cloud-kps.yaml"
	python3 - "$cloud" "$out" "$gen/kustomization.yaml" "$root" <<'PY'
import pathlib
import sys
import yaml

cloud, out, gen, root = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4])
SYSTEM = {"selfheal.lab/nodes": "system"}
bad, notes = [], []


def load(name):
    return [d for d in yaml.safe_load_all((out / name).read_text()) if d]


def of(items, kind, name=None):
    return [d for d in items if d.get("kind") == kind and (name is None or d["metadata"]["name"] == name)]


# 1. Overlays and applications.
# Parsed, not grepped: the placeholder is flow style, so a text match would never see it.
names_o1 = any(i.get("name") == "selfheal-o1" for i in (yaml.safe_load(gen.read_text()) or {}).get("images") or [])
if not names_o1:
    notes.append("the generated component predates M1 (no selfheal-o1), image rewrite not asserted; "
                 f"make {cloud}-images writes it")
for profile in ("baseline", "hardened"):
    docs = load(f"{cloud}-m1-{profile}.yaml")
    deployments = of(docs, "Deployment")
    if sorted(d["metadata"]["name"] for d in deployments) != ["m1-receiver", "m1-web"]:
        bad.append(f"{profile} renders Deployments {[d['metadata']['name'] for d in deployments]}")
    for dep in deployments:
        spec = dep["spec"]["template"]["spec"]
        if spec.get("nodeSelector") != SYSTEM:
            bad.append(f"{profile} {dep['metadata']['name']} is not pinned to the system nodes")
        image = spec["containers"][0]["image"]
        if names_o1 and image.startswith("selfheal-o1:"):
            bad.append(f"{profile} {dep['metadata']['name']} image still {image}")
    if any(d["metadata"].get("namespace") not in (None, "selfheal-m1") for d in docs):
        bad.append(f"{profile} renders an object outside selfheal-m1")
    dash = of(docs, "ConfigMap", "m1-dashboard")
    if not dash or dash[0]["metadata"].get("labels", {}).get("grafana_dashboard") != "1":
        bad.append(f"{profile} lacks the labelled m1-dashboard ConfigMap")
    if not of(docs, "PrometheusRule"):
        bad.append(f"{profile} lacks the M1 PrometheusRule")
    routes = of(docs, "AlertmanagerConfig")
    if profile == "hardened" and (len(routes) != 1 or routes[0]["metadata"].get("labels", {}).get("selfheal.lab/m1") != "true"):
        bad.append("hardened lacks the labelled AlertmanagerConfig")
    if profile == "baseline" and routes:
        bad.append("baseline carries an AlertmanagerConfig")
    app = yaml.safe_load((root / "gitops" / "targets" / cloud / "apps" / profile / "m1.yaml").read_text())
    src, dst = app["spec"]["source"], app["spec"]["destination"]
    if (app["metadata"]["name"] != "selfheal-m1" or src["path"] != f"targets/{cloud}/m1/{profile}"
            or src["repoURL"] != "git://gitserver.gitops.svc.cluster.local/lab.git" or dst["namespace"] != "selfheal-m1"):
        bad.append(f"{profile} application selfheal-m1 does not point at targets/{cloud}/m1/{profile}")

# 2. kube-prometheus-stack with the M1 values layered last.
kps = load(f"{cloud}-kps.yaml")
for kind, name in (("Deployment", "kps-grafana"), ("Deployment", "kps-kube-state-metrics"),
                   ("Prometheus", "kps-prometheus"), ("Alertmanager", "kps-alertmanager")):
    # The operator names the StatefulSets prometheus-<CR> and alertmanager-<CR>, the names
    # FOCUSED_M1_PRECONDITIONS waits for.
    if not of(kps, kind, name):
        bad.append(f"kps renders no {kind} {name}")
# The chart adds kubernetes.io/os to its own nodeSelectors, so the system label must be included, not equal.
grafana = (of(kps, "Deployment", "kps-grafana") or [{}])[0]
gspec = ((grafana.get("spec") or {}).get("template") or {}).get("spec") or {}
containers = {c["name"]: c for c in gspec.get("containers") or []}
env = {e["name"]: e for c in containers.values() for e in c.get("env") or []}
secret_ref = ((env.get("GF_SECURITY_ADMIN_PASSWORD") or {}).get("valueFrom") or {}).get("secretKeyRef") or {}
if secret_ref.get("name") != "m1-grafana-admin":
    bad.append(f"Grafana admin password comes from {secret_ref.get('name')}, not m1-grafana-admin")
dash_env = {e["name"]: e.get("value") for e in (containers.get("grafana-sc-dashboard") or {}).get("env") or []}
if dash_env.get("NAMESPACE") != "ALL" or dash_env.get("LABEL") != "grafana_dashboard":
    bad.append(f"Grafana dashboard sidecar searches {dash_env.get('NAMESPACE')} for {dash_env.get('LABEL')}")
if not SYSTEM.items() <= (gspec.get("nodeSelector") or {}).items():
    bad.append("Grafana is not pinned to the system nodes")
datasources = "".join(str(d.get("data")) for d in of(kps, "ConfigMap") if "datasource" in d["metadata"]["name"])
if "uid: prometheus\\n" not in datasources and "uid: prometheus\n" not in datasources:
    bad.append("no Grafana datasource with uid prometheus")
am = (of(kps, "Alertmanager", "kps-alertmanager") or [{"spec": {}}])[0]["spec"]
if (am.get("alertmanagerConfigSelector") or {}).get("matchLabels") != {"selfheal.lab/m1": "true"}:
    bad.append(f"Alertmanager config selector is {am.get('alertmanagerConfigSelector')}")
if am.get("alertmanagerConfigNamespaceSelector") != {}:
    bad.append("Alertmanager does not read AlertmanagerConfigs from every namespace")
if not SYSTEM.items() <= (am.get("nodeSelector") or {}).items():
    bad.append(f"Alertmanager nodeSelector is {am.get('nodeSelector')}, not the system nodes")
prom = (of(kps, "Prometheus", "kps-prometheus") or [{"spec": {}}])[0]["spec"]
remote = prom.get("remoteWrite") or []
# The cloud settings must survive the M1 layer (Helm deep-merges maps).
if cloud == "eks":
    if "Amazon Managed Prometheus" not in datasources:
        bad.append("the AMP datasource is gone")
    if not remote or "sigv4" not in remote[0]:
        bad.append("remote write to AMP lost its sigv4 settings")
elif cloud == "aks":
    if "grafana-azureprometheus-datasource" not in datasources:
        bad.append("the Azure Monitor datasource is gone")
    if not remote or "workloadIdentity" not in (remote[0].get("azureAd") or {}):
        bad.append("remote write to the Azure Monitor workspace lost workload identity")
    if (gspec.get("serviceAccountName") or "") != "kps-grafana":
        bad.append("Grafana lost its workload identity service account")
elif remote:
    bad.append("GKE Prometheus remote-writes, but nothing should leave the cluster (ADR-0027)")

for note in notes:
    print(f"render-cloud-m1: {cloud} note: {note}")
if bad:
    sys.exit(f"render-cloud-m1 {cloud}: " + "; ".join(bad))
print(f"render-cloud-m1: {cloud} ok")
PY
done
