"""M1 dashboards in Git and a page that reaches a receiver, plus pure helpers (ADR-0028).

No port-forwards. Prometheus and Alertmanager are read through the API server's service
proxy. Grafana is read from inside the receiver pod, with the script and the admin
credentials on stdin so they never appear in argv, the process list, or the evidence.
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

from o1_row import parse_marker

ACTIONS = {
    "M1": "An AlertmanagerConfig routes the availability page to a receiver, and Grafana loads the "
          "availability dashboard from Git with every panel returning data",
}

NS = "selfheal-m1"
WEB = "m1-web"
RECEIVER = "m1-receiver"
ALERT = "M1WebAvailabilityLow"
MARKER = "M1_PAGE_DELIVERED"
DASHBOARD_UID = "m1-availability"
GRAFANA_SECRET = ("monitoring", "m1-grafana-admin")
GRAFANA_URL = "http://kps-grafana.monitoring.svc"
PROM = "/api/v1/namespaces/monitoring/services/kps-prometheus:9090/proxy"
AM = "/api/v1/namespaces/monitoring/services/kps-alertmanager:9093/proxy"
# The operator names a namespaced receiver <namespace>/<AlertmanagerConfig>/<receiver>.
ROUTED_RECEIVER = f"{NS}/m1-paging/{RECEIVER}"
# Windows, fixed with the thresholds in ADR-0028. The hardened wait runs past page_s so a
# late page is measured and judged a miss, never cut off and reported as missing.
BASELINE_WAIT_S = 150
HARDENED_WAIT_S = 180
RESOLVED_WAIT_S = 90

TOGGLE = """
import json, sys, urllib.request
body = json.dumps({"ready": sys.argv[2] == "true"}).encode()
req = urllib.request.Request(f"http://{sys.argv[1]}:8080/fault", data=body, method="POST",
                             headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=5) as r:
    print(r.status)
"""

# Runs inside the receiver pod from stdin. __AUTH__ is replaced in memory only.
GRAFANA = """
import json, urllib.error, urllib.request
BASE, AUTH, UID = "__BASE__", "__AUTH__", "__UID__"
def call(path, body=None):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST",
                                 headers={"Authorization": "Basic " + AUTH, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except Exception as e:
        return 0, {"error": type(e).__name__}
out = {}
out["health_status"], out["health"] = call("/api/health")
out["dashboard_status"], dash = call(f"/api/dashboards/uid/{UID}")
out["dashboard"] = dash.get("dashboard") or {}
out["provisioned"] = (dash.get("meta") or {}).get("provisioned")
out["queries"] = []
for panel in out["dashboard"].get("panels", []):
    for target in panel.get("targets", []):
        q = {"refId": target["refId"], "datasource": target.get("datasource") or panel.get("datasource"),
             "expr": target.get("expr"), "instant": True, "range": False}
        code, res = call("/api/ds/query", {"from": "now-5m", "to": "now", "queries": [q]})
        out["queries"].append({"panel": panel.get("title"), "refId": target["refId"], "status": code,
                               "result": (res.get("results") or {}).get(target["refId"]) or {}})
print(json.dumps(out))
"""


# --------------------------------------------------------------------------- #
# pure helpers
# --------------------------------------------------------------------------- #

def page_events(log: str) -> list[dict[str, Any]]:
    """Every M1_PAGE_DELIVERED line in a receiver log, in order. Lines that do not parse are skipped."""
    out = []
    for line in log.splitlines():
        if MARKER in line:
            event = parse_marker(line, MARKER)
            if event:
                out.append(event)
    return out


def first_page(events: list[dict[str, Any]], status: str) -> dict[str, Any] | None:
    for event in events:
        if event.get("status") == status and ALERT in (event.get("alertnames") or []):
            return event
    return None


def alert_state(alerts_doc: dict[str, Any]) -> str | None:
    """'firing', 'pending', or None for M1's alert in a Prometheus /api/v1/alerts body."""
    states = {a.get("state") for a in (alerts_doc.get("data") or {}).get("alerts") or []
              if (a.get("labels") or {}).get("alertname") == ALERT
              and (a.get("labels") or {}).get("namespace") == NS}
    return "firing" if "firing" in states else ("pending" if "pending" in states else None)


def am_has_alert(am_alerts: list[dict[str, Any]]) -> bool:
    return any((a.get("labels") or {}).get("alertname") == ALERT for a in am_alerts or [])


def route_loaded(am_status: dict[str, Any]) -> bool:
    return ROUTED_RECEIVER in ((am_status.get("config") or {}).get("original") or "")


def frame_has_data(result: dict[str, Any]) -> bool:
    """True when a /api/ds/query result has at least one frame with at least one value."""
    if result.get("error"):
        return False
    for frame in result.get("frames") or []:
        values = (frame.get("data") or {}).get("values") or []
        if any(isinstance(column, list) and column for column in values):
            return True
    return False


def dashboard_summary(raw: dict[str, Any]) -> dict[str, Any]:
    """Reduce the in-pod Grafana probe to what the judge reads. A panel counts as having data only
    when every one of its queries returned a non-empty frame."""
    dashboard = raw.get("dashboard") or {}
    panels: dict[str, bool] = {p.get("title"): True for p in dashboard.get("panels") or []}
    for query in raw.get("queries") or []:
        ok = query.get("status") == 200 and frame_has_data(query.get("result") or {})
        panels[query.get("panel")] = panels.get(query.get("panel"), True) and ok
    queried = {q.get("panel") for q in raw.get("queries") or []}
    return {
        "grafana_ready": raw.get("health_status") == 200 and (raw.get("health") or {}).get("database") == "ok",
        "found": raw.get("dashboard_status") == 200 and dashboard.get("uid") == DASHBOARD_UID,
        "provisioned": raw.get("provisioned"),
        "panels": len(panels),
        "empty_panels": sorted(t for t, ok in panels.items() if not ok or t not in queried),
    }


def grafana_script(user: str, password: str) -> str:
    auth = base64.b64encode(f"{user}:{password}".encode()).decode()
    return GRAFANA.replace("__BASE__", GRAFANA_URL).replace("__UID__", DASHBOARD_UID).replace("__AUTH__", auth)


# --------------------------------------------------------------------------- #
# cluster access
# --------------------------------------------------------------------------- #

def raw_json(h: Any, path: str) -> dict[str, Any] | list[Any] | None:
    result = h.k("get", "--raw", path, timeout=20)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def am_ready(h: Any) -> bool:
    return h.k("get", "--raw", f"{AM}/-/ready", timeout=15).returncode == 0


def am_routed(h: Any) -> bool:
    status = raw_json(h, f"{AM}/api/v2/status")
    return isinstance(status, dict) and route_loaded(status)


def prom_state(h: Any) -> str | None:
    doc = raw_json(h, f"{PROM}/api/v1/alerts")
    return alert_state(doc) if isinstance(doc, dict) else None


def grafana_probe(h: Any) -> dict[str, Any]:
    secret = h.kj("-n", GRAFANA_SECRET[0], "get", "secret", GRAFANA_SECRET[1]).get("data") or {}
    if not secret.get("admin-password"):
        return {"grafana_ready": False, "found": False, "panels": 0, "empty_panels": [],
                "error": "Grafana admin Secret is missing"}
    user = base64.b64decode(secret.get("admin-user", "")).decode() or "admin"
    password = base64.b64decode(secret["admin-password"]).decode()
    result = h.k("-n", NS, "exec", "-i", f"deploy/{RECEIVER}", "--", "python3", "-",
                 input=grafana_script(user, password), timeout=90)
    try:
        return dashboard_summary(json.loads(result.stdout.strip().splitlines()[-1]))
    except (json.JSONDecodeError, IndexError):
        # Never echo stdin or stderr here: the script carried the credentials.
        return {"grafana_ready": False, "found": False, "panels": 0, "empty_panels": [],
                "error": f"Grafana probe exited {result.returncode}"}


def web_pods(h: Any) -> list[dict[str, Any]]:
    items = h.kj("-n", NS, "get", "pods", "-l", f"app={WEB}").get("items", [])
    return [p for p in items if not p["metadata"].get("deletionTimestamp") and (p.get("status") or {}).get("podIP")]


def is_ready(pod: dict[str, Any]) -> bool:
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (pod.get("status") or {}).get("conditions") or [])


def available(h: Any) -> int:
    return int((h.kj("-n", NS, "get", "deploy", WEB).get("status") or {}).get("availableReplicas") or 0)


def toggle(h: Any, ip: str, ready: bool) -> bool:
    result = h.k("-n", NS, "exec", f"deploy/{RECEIVER}", "--", "python3", "-c", TOGGLE, ip,
                 "true" if ready else "false", timeout=20)
    return result.returncode == 0 and result.stdout.strip().endswith("200")


def receiver_log(h: Any) -> str:
    return h.k("-n", NS, "logs", f"deploy/{RECEIVER}", timeout=30).stdout


def restore_all(h: Any) -> None:
    for pod in web_pods(h):
        toggle(h, pod["status"]["podIP"], True)


# --------------------------------------------------------------------------- #
# the experiment
# --------------------------------------------------------------------------- #

def telemetry(h: Any) -> dict[str, Any]:
    return {"alertmanager_ready": am_ready(h),
            "prometheus_ready": isinstance(raw_json(h, f"{PROM}/api/v1/alerts"), dict)}


def run(h: Any, _lab: Any, profile: str, directory: Path) -> dict[str, Any]:
    t0 = h.now()
    obs: dict[str, Any] = {"t0": t0, "profile": profile, "telemetry": telemetry(h)}
    obs["route_loaded"] = am_routed(h) if obs["telemetry"]["alertmanager_ready"] else None
    restore_all(h)
    h.wait_for(lambda: available(h) == 2 and len([p for p in web_pods(h) if is_ready(p)]) == 2, 120, step=2,
               what="M1 both web replicas ready")
    h.wait_for(lambda: prom_state(h) is None, 180, step=3, what="M1 alert clear before the fault")
    obs["dashboard_before_fault"] = grafana_probe(h)
    obs["telemetry"]["grafana_ready"] = obs["dashboard_before_fault"]["grafana_ready"]
    if not (obs["telemetry"]["alertmanager_ready"] and obs["telemetry"]["grafana_ready"]
            and obs["telemetry"]["prometheus_ready"]):
        # ADR-0028 M1e: a page cannot be judged without the pipeline that carries it.
        (directory / f"m1-{profile}.json").write_text(json.dumps(obs, indent=2))
        return obs

    events_before = len(page_events(receiver_log(h)))
    pod = next(p for p in web_pods(h) if is_ready(p))
    ip = pod["status"]["podIP"]
    obs["fault_pod"] = pod["metadata"]["name"]
    wait_s = HARDENED_WAIT_S if profile == "hardened" else BASELINE_WAIT_S
    try:
        fault_at = h.now()
        obs["fault_applied"] = toggle(h, ip, False)
        obs.update({"unready_s": None, "fired_s": None, "page_s": None, "am_received": False, "page": None})
        dashboard_checked = False
        while obs["fault_applied"] and h.now() - fault_at < wait_s:
            elapsed = round(h.now() - fault_at, 3)
            if obs["unready_s"] is None and available(h) < 2:
                obs["unready_s"] = elapsed
            if obs["fired_s"] is None and prom_state(h) == "firing":
                obs["fired_s"] = elapsed
            if not obs["am_received"]:
                am_alerts = raw_json(h, f"{AM}/api/v2/alerts")
                obs["am_received"] = isinstance(am_alerts, list) and am_has_alert(am_alerts)
            if obs["fired_s"] is not None and not dashboard_checked:
                # The dashboard is judged while the fault is live, so the alert panel reads 1.
                obs["dashboard"] = grafana_probe(h)
                dashboard_checked = True
            page = first_page(page_events(receiver_log(h))[events_before:], "firing")
            if page and obs["page_s"] is None:
                obs["page_s"], obs["page"] = elapsed, page
                if profile == "hardened":
                    break
            time.sleep(2)
        if not dashboard_checked:
            obs["dashboard"] = grafana_probe(h)
    finally:
        restored_at = h.now()
        obs["restored"] = toggle(h, ip, True)
    try:
        h.wait_for(lambda: available(h) == 2, 120, step=2, what="M1 availability restored")
        obs["recovered_s"] = round(h.now() - restored_at, 3)
    except TimeoutError:
        obs["recovered_s"] = None
    if profile == "hardened" and obs.get("page_s") is not None:
        # M1c, informational: the resolved notification after the restore.
        deadline = h.now() + RESOLVED_WAIT_S
        obs["resolved_s"] = None
        while h.now() < deadline:
            if first_page(page_events(receiver_log(h))[events_before:], "resolved"):
                obs["resolved_s"] = round(h.now() - restored_at, 3)
                break
            time.sleep(3)
    obs["window_s"] = wait_s
    (directory / f"m1-{profile}.json").write_text(json.dumps(obs, indent=2))
    obs["window"] = ("fault to page (or to the end of the no-page window), the dashboard while the alert "
                     "fires, the restore, and the resolved notification")
    return obs
