# Runbook: M1WebAvailabilityLow

Alert: `M1WebAvailabilityLow`, severity `page` (row M1, ADR-0028).

## What it means

`m1-web` in `selfheal-m1` has had fewer available replicas than its spec asks for, for at
least one minute. A deliberate scale-down does not fire it, because the alert compares
available replicas to the Deployment's own desired count. Something is keeping a pod
from becoming or staying ready.

## First five minutes

1. Open the `M1 availability` dashboard in Grafana. The replicas panel shows how many are
   missing and since when. The restarts, CPU and memory panels show whether the cause is a
   crash loop or a pod at its limit.
2. Find the pod that is not ready.

   ```
   kubectl -n selfheal-m1 get pods -l app=m1-web -o wide
   kubectl -n selfheal-m1 describe pod <pod>
   ```

3. Read its events and the last log lines.

   ```
   kubectl -n selfheal-m1 logs <pod> --tail=50
   ```

## Common causes

| Signal | Likely cause | Action |
|---|---|---|
| Readiness probe failing, no restarts | the app reports itself unready (in the lab, the M1 fault toggle) | restore readiness, or delete the pod so the ReplicaSet replaces it |
| Restarts climbing | the liveness probe or the process is failing | read the previous container log with `--previous` |
| Memory at the limit | OOM kills | see `oomkilled.md` |
| Pod `Pending` | no capacity, or an image that cannot be pulled | `describe` the pod and read the scheduler events |

## Do not

- Scale the Deployment down to silence the page. Argo CD reverts it, and the replicas
  that were missing are still missing.
- Edit the Deployment by hand. Change it in Git and let Argo CD sync it.

## Resolved

Alertmanager sends a resolved notification once available replicas match desired again.
