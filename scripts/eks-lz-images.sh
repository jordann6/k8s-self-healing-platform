#!/usr/bin/env bash
# eks-lz-images.sh: the third-party image inventory for LZ mode (ADR-0029).
# Renders every chart eks-platform.sh installs, with the same values (plus the
# platform/eks-lz overrides), and writes each upstream reference to
# infra/aws/lz/mirror-images.txt, which Terraform turns into ECR mirror
# repositories and eks-lz-mirror.sh copies. No credentials; needs the network
# to fetch the pinned charts. `CHECK=1` fails if the committed list is stale.
#
# Keep the chart list in step with scripts/eks-platform.sh. The count check at
# the end fails when a chart is added there and not here.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
: "${CILIUM_VERSION:?run through make}" "${KARPENTER_VERSION:?}" "${METRICS_SERVER_VERSION:?}" "${VPA_VERSION:?}"
: "${KYVERNO_VERSION:?}" "${KEDA_VERSION:?}" "${KPS_VERSION:?}" "${CERT_MANAGER_VERSION:?}" "${ESO_VERSION:?}"
: "${ROLLOUTS_VERSION:?}" "${RELOADER_VERSION:?}" "${ENVOY_GATEWAY_VERSION:?}" "${ARGOCD_VERSION:?}"
: "${CHAOS_MESH_VERSION:?}" "${TALON_VERSION:?}" "${FALCO_VERSION:?}"
: "${K6_IMAGE:?}" "${RABBITMQ_IMAGE:?}" "${POSTGRES_VERSION:?}" "${ENVOY_PROXY_IMAGE:?}"

out="infra/aws/lz/mirror-images.txt"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

values() {
	printf -- '-f %s' "platform/$1.yaml"
	[[ -f "platform/eks/$1.yaml" ]] && printf -- ' -f %s' "platform/eks/$1.yaml"
	[[ -f "platform/eks-lz/$1.yaml" ]] && printf -- ' -f %s' "platform/eks-lz/$1.yaml"
	return 0
}
n=0
render() { # release chart version [helm args...]
	local rel="$1" chart="$2" ver="$3"
	shift 3
	n=$((n + 1))
	helm template "$rel" "$chart" --version "$ver" --kube-version 1.36 "$@" >"$work/$rel.yaml"
}

make --no-print-directory repos >/dev/null
# shellcheck disable=SC2046
{
	render cilium cilium/cilium "$CILIUM_VERSION" -f cilium/values.yaml -f cilium/values-eks.yaml
	render karpenter oci://public.ecr.aws/karpenter/karpenter "$KARPENTER_VERSION" -f platform/eks/karpenter.yaml --set settings.clusterName=x
	render metrics-server metrics-server/metrics-server "$METRICS_SERVER_VERSION" $(values metrics-server)
	render vpa autoscalers/vertical-pod-autoscaler "$VPA_VERSION" $(values vpa)
	render kyverno kyverno/kyverno "$KYVERNO_VERSION" -f platform/kyverno-cloud.yaml
	render keda kedacore/keda "$KEDA_VERSION" $(values keda)
	render kps prometheus-community/kube-prometheus-stack "$KPS_VERSION" -f platform/kube-prometheus-stack.yaml \
		-f platform/eks/kube-prometheus-stack.yaml -f platform/kube-prometheus-stack-m1.yaml
	render cert-manager jetstack/cert-manager "$CERT_MANAGER_VERSION" $(values cert-manager)
	render external-secrets external-secrets/external-secrets "$ESO_VERSION" $(values external-secrets)
	render argo-rollouts argo/argo-rollouts "$ROLLOUTS_VERSION" $(values argo-rollouts)
	render reloader stakater/reloader "$RELOADER_VERSION" $(values reloader)
	render eg oci://docker.io/envoyproxy/gateway-helm "$ENVOY_GATEWAY_VERSION" -f platform/envoy-gateway.yaml
	render argocd argo/argo-cd "$ARGOCD_VERSION" $(values argo-cd)
	render chaos-mesh chaos-mesh/chaos-mesh "$CHAOS_MESH_VERSION" $(values chaos-mesh)
	render falco-talon falcosecurity/falco-talon "$TALON_VERSION" $(values falco-talon)
	render falco falcosecurity/falco "$FALCO_VERSION" $(values falco)
}
want="$(grep -cE '^(install [a-z]|helm upgrade --install)' scripts/eks-platform.sh)"
[[ "$n" == "$want" ]] || {
	echo "eks-lz-images: rendered $n charts, eks-platform.sh installs $want; update the list" >&2
	exit 1
}

# Every reference: image: lines, plus registry-prefixed tokens anywhere (operator
# flags such as --prometheus-config-reloader=quay.io/...). Then the in-cluster
# images that come from Git and the runner, not from a chart.
{
	cat "$work"/*.yaml | python3 -c '
import re, sys
text = sys.stdin.read()
hosts = r"(?:docker\.io|quay\.io|ghcr\.io|registry\.k8s\.io|reg\.kyverno\.io|public\.ecr\.aws|ecr-public\.aws\.com)"
refs = set(re.findall(r"(?<![\w./-])" + hosts + r"/[\w./-]+(?::[\w.-]+)?(?:@sha256:[0-9a-f]{64})?", text))
refs |= {m for m in re.findall(r"^[ \t]*-?[ \t]*image:[ \t]*[\"\x27]?([A-Za-z0-9][\w./:@-]*)", text, re.M)}
for r in sorted(refs):
    print(r)
'
	echo "$K6_IMAGE"
	echo "$RABBITMQ_IMAGE"
	echo "postgres:$POSTGRES_VERSION"
	# G1's proxy, deployed by the Envoy Gateway controller, never in a chart render.
	echo "$ENVOY_PROXY_IMAGE"
} | python3 -c '
import sys
import importlib.util
spec = importlib.util.spec_from_file_location("rw", "platform/eks-lz/helm-mirror/rewrite.py")
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)
refs = set()
for line in sys.stdin:
    r = line.strip()
    if not r or "{" in r:
        continue  # templated leftovers are not pullable references
    r = rw.normalize(r)
    # No tag and no digest means :latest, which is what the node would pull.
    if "@" not in r and ":" not in r.rsplit("/", 1)[1]:
        r += ":latest"
    refs.add(r)
for r in sorted(refs):
    print(r)
' >"$work/list"

{
	echo "# Written by make eks-lz-images. Do not edit by hand."
	cat "$work/list"
} >"$work/new"
if [[ "${CHECK:-0}" == "1" ]]; then
	diff -u "$out" "$work/new" || {
		echo "eks-lz-images: $out is stale; run make eks-lz-images" >&2
		exit 1
	}
	echo "eks-lz-images: $out is current ($(wc -l <"$work/list" | tr -d ' ') images)"
else
	cp "$work/new" "$out"
	echo "eks-lz-images: wrote $out ($(wc -l <"$work/list" | tr -d ' ') images)"
fi
