#!/usr/bin/env bash
# eks-lz-tunnel.sh: reach the private API endpoint in LZ mode (ADR-0029 D3).
#
#   1. writes .kube/eks with the server at https://127.0.0.1:$LZ_TUNNEL_PORT and
#      tls-server-name set to the real endpoint host, so the API server
#      certificate still verifies against the name it was issued for
#   2. unless --kubeconfig-only, starts a Session Manager port forward from that
#      local port, through the tunnel instance, to the endpoint on 443. It runs
#      in the foreground until Ctrl-C: keep it open in its own terminal for the
#      whole session.
#
# Needs the Session Manager plugin on this machine. The instance has no inbound
# rule; Session Manager reaches it through the LZ's SSM endpoints.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
: "${MGMT_PROFILE:?set MGMT_PROFILE}" "${LAB_PROFILE:?set LAB_PROFILE}" "${KUBECONFIG:?run through make}"
port="${LZ_TUNNEL_PORT:-8443}"

out() { AWS_PROFILE="$MGMT_PROFILE" terraform -chdir="$root/infra/aws" output -raw "$1"; }
[[ "$(out network_mode)" == "lz" ]] || { echo "eks-lz-tunnel: the stack is not in LZ mode" >&2; exit 1; }
cluster="$(out cluster_name)"
region="$(out region)"
endpoint="$(out cluster_endpoint)"
host="${endpoint#https://}"
instance="$(out tunnel_instance_id)"
export AWS_PROFILE="$LAB_PROFILE" AWS_REGION="$region"

mkdir -p "$(dirname "$KUBECONFIG")"
aws eks update-kubeconfig --name "$cluster" --region "$region" --kubeconfig "$KUBECONFIG" --alias selfheal-eks >/dev/null
arn="$(kubectl config view -o jsonpath='{.contexts[?(@.name=="selfheal-eks")].context.cluster}')"
kubectl config set-cluster "$arn" --server="https://127.0.0.1:$port" --tls-server-name="$host" >/dev/null
echo "eks-lz-tunnel: $KUBECONFIG -> https://127.0.0.1:$port (tls-server-name $host)"
[[ "${1:-}" == "--kubeconfig-only" ]] && exit 0

command -v session-manager-plugin >/dev/null || {
	echo "eks-lz-tunnel: install the Session Manager plugin first" >&2
	exit 1
}
echo "eks-lz-tunnel: forwarding 127.0.0.1:$port to $host:443 through $instance (Ctrl-C ends it)"
# Session Manager ends a session after 20 idle minutes (the account's
# idleSessionTimeout), which drops the port mid-run. Reconnect until Ctrl-C.
trap 'exit 0' INT TERM
while true; do
	aws ssm start-session --target "$instance" \
		--document-name AWS-StartPortForwardingSessionToRemoteHost \
		--parameters "{\"host\":[\"$host\"],\"portNumber\":[\"443\"],\"localPortNumber\":[\"$port\"]}" || true
	echo "eks-lz-tunnel: session ended, reconnecting" >&2
	sleep 2
done
