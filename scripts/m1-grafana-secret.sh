#!/usr/bin/env bash
# Grafana admin credentials for row M1 (ADR-0028). Generated on the cluster,
# never committed, and created before the Helm install that reads them.
# Idempotent: an existing Secret is kept so a reinstall keeps the password.
set -euo pipefail

kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f - >/dev/null
if ! kubectl -n monitoring get secret m1-grafana-admin >/dev/null 2>&1; then
	kubectl -n monitoring create secret generic m1-grafana-admin \
		--from-literal=admin-user=admin \
		--from-literal=admin-password="$(openssl rand -hex 24)" >/dev/null
	echo "m1-grafana-secret: created monitoring/m1-grafana-admin"
else
	echo "m1-grafana-secret: monitoring/m1-grafana-admin already exists, kept"
fi
