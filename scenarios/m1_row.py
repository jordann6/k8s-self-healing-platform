"""M1 dashboards in Git and a page that reaches a receiver, plus pure helpers (ADR-0028).

No port-forwards and no API server service proxy. Prometheus, Alertmanager and Grafana are all
read from inside the receiver pod with a script on stdin (ADR-0028 cloud addendum, decision a),
so the same path works on kind, EKS, AKS and GKE whatever the control plane can reach. The
Grafana credentials travel on stdin too, so they never appear in argv, the process list, or the
evidence. A failed read is reported as unknown, never as "no alert".
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import subprocess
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
FAULT_MARKER = "M1_FAULT"
DASHBOARD_UID = "m1-availability"
GRAFANA_SECRET = ("monitoring", "m1-grafana-admin")
GRAFANA_URL = "http://kps-grafana.monitoring.svc"
PROM_URL = "http://kps-prometheus.monitoring.svc:9090"
AM_URL = "http://kps-alertmanager.monitoring.svc:9093"
READS = {
    "prom_alerts": f"{PROM_URL}/api/v1/alerts",
    "am_ready": f"{AM_URL}/-/ready",
    "am_status": f"{AM_URL}/api/v2/status",
    "am_alerts": f"{AM_URL}/api/v2/alerts",
}
# A Prometheus read that failed. Distinct from None, which means the alert is absent.
UNKNOWN = "unknown"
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

# Runs inside the receiver pod from stdin. __READS__ is a JSON object of name to URL, so several
# reads cost one exec. Every read reports its own status; 0 means the request itself failed.
PROBE = """
import json, urllib.error, urllib.request
out = {}
for name, url in json.loads('__READS__').items():
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            raw = r.read()
            try:
                body = json.loads(raw or b"null")
            except ValueError:
                body = raw.decode(errors="replace")[:200]
            out[name] = {"status": r.status, "body": body}
    except urllib.error.HTTPError as e:
        out[name] = {"status": e.code, "body": None}
    except Exception as e:
        out[name] = {"status": 0, "body": None, "error": type(e).__name__}
print(json.dumps(out))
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

def log_time(line: str) -> float | None:
    """The epoch seconds of a `kubectl logs --timestamps` line (RFC 3339, nanoseconds, Z), or None."""
    stamp = line.split(" ", 1)[0]
    if not stamp.endswith("Z") or "T" not in stamp:
        return None
    whole, _, frac = stamp[:-1].partition(".")
    try:
        base = dt.datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
    except ValueError:
        return None
    return base + (float(f"0.{frac}") if frac.isdigit() else 0.0)


def page_events(log: str) -> list[dict[str, Any]]:
    """Every M1_PAGE_DELIVERED line in a receiver log, in order. Lines that do not parse are skipped.
    With `--timestamps` each event carries `at`, the receiver's own epoch time for the delivery."""
    out = []
    for line in log.splitlines():
        if MARKER in line:
            event = parse_marker(line, MARKER)
            if event:
                at = log_time(line)
                if at is not None:
                    event["at"] = at
                out.append(event)
    return out


def fault_time(log: str) -> float | None:
    """When the web pod itself recorded the readiness fault: the last `M1_FAULT {"ready": false}` line."""
    for line in reversed(log.splitlines()):
        if FAULT_MARKER in line and parse_marker(line, FAULT_MARKER).get("ready") is False:
            return log_time(line)
    return None


def page_clock(page: dict[str, Any] | None, fault_at: float | None, loop_s: float | None) -> tuple[float | None, str]:
    """Fault to delivery, from the pods' own log timestamps when both exist (ADR-0028 EKS result).
    The loop's value is stamped at the start of a pass, before the log read, so it can be earlier
    than the delivery by up to one pass; it is kept only as the fallback."""
    if page and page.get("at") is not None and fault_at is not None:
        return round(page["at"] - fault_at, 3), "pod-logs"
    return loop_s, "loop"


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


def probe_script(names: list[str]) -> str:
    return PROBE.replace("__READS__", json.dumps({n: READS[n] for n in names}))


def parse_probe(returncode: int, stdout: str) -> dict[str, Any] | None:
    """The in-pod probe's result, or None when the exec itself failed or printed nothing usable."""
    if returncode != 0:
        return None
    try:
        out = json.loads((stdout or "").strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return None
    return out if isinstance(out, dict) else None


def read_body(probe: dict[str, Any] | None, name: str) -> Any:
    """A read's body when it returned 200, else None."""
    entry = (probe or {}).get(name) or {}
    return entry.get("body") if entry.get("status") == 200 else None


def prom_state_from(probe: dict[str, Any] | None) -> str | None:
    """'firing', 'pending', None (absent), or UNKNOWN when the read failed."""
    doc = read_body(probe, "prom_alerts")
    return alert_state(doc) if isinstance(doc, dict) else UNKNOWN


def am_ready_from(probe: dict[str, Any] | None) -> bool:
    return ((probe or {}).get("am_ready") or {}).get("status") == 200


def am_routed_from(probe: dict[str, Any] | None) -> bool | None:
    """Whether Alertmanager's loaded config carries the M1 receiver, or None when the read failed,
    so a failed read never satisfies a wait for the route to be removed."""
    status = read_body(probe, "am_status")
    return route_loaded(status) if isinstance(status, dict) else None


def am_alerts_from(probe: dict[str, Any] | None) -> bool | None:
    alerts = read_body(probe, "am_alerts")
    return am_has_alert(alerts) if isinstance(alerts, list) else None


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

def in_pod(h: Any, *names: str) -> dict[str, Any] | None:
    """Run the named reads from inside the receiver pod in one exec."""
    try:
        result = h.k("-n", NS, "exec", "-i", f"deploy/{RECEIVER}", "--", "python3", "-",
                     input=probe_script(list(names)), timeout=40)
    except subprocess.TimeoutExpired:
        return None
    return parse_probe(result.returncode, result.stdout)


def am_ready(h: Any) -> bool:
    return am_ready_from(in_pod(h, "am_ready"))


def am_routed(h: Any) -> bool | None:
    return am_routed_from(in_pod(h, "am_status"))


def prom_state(h: Any) -> str | None:
    return prom_state_from(in_pod(h, "prom_alerts"))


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
    return h.k("-n", NS, "logs", "--timestamps", f"deploy/{RECEIVER}", timeout=30).stdout


def pod_log(h: Any, pod: str) -> str:
    return h.k("-n", NS, "logs", "--timestamps", pod, timeout=30).stdout


def restore_all(h: Any) -> None:
    for pod in web_pods(h):
        toggle(h, pod["status"]["podIP"], True)


# --------------------------------------------------------------------------- #
# the experiment
# --------------------------------------------------------------------------- #

def telemetry(h: Any) -> dict[str, Any]:
    probe = in_pod(h, "prom_alerts", "am_ready")
    return {"alertmanager_ready": am_ready_from(probe), "prometheus_ready": prom_state_from(probe) != UNKNOWN,
            "probe_exec_ok": probe is not None}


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
        passes: list[float] = []
        read_errors = 0
        while obs["fault_applied"] and h.now() - fault_at < wait_s:
            pass_start = h.now()
            elapsed = round(pass_start - fault_at, 3)
            if obs["unready_s"] is None and available(h) < 2:
                obs["unready_s"] = elapsed
            # One exec per pass for both in-pod reads, so page_s resolution stays near the sleep.
            names = [n for n, want in (("prom_alerts", obs["fired_s"] is None),
                                       ("am_alerts", not obs["am_received"])) if want]
            probe = in_pod(h, *names) if names else {}
            if "prom_alerts" in names:
                state = prom_state_from(probe)
                read_errors += state == UNKNOWN
                if state == "firing":
                    obs["fired_s"] = elapsed
            if "am_alerts" in names:
                received = am_alerts_from(probe)
                read_errors += received is None
                obs["am_received"] = received is True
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
            passes.append(round(h.now() - pass_start, 3))
        # ADR-0028 cloud addendum: the loop period is evidence, since it sets page_s resolution.
        obs["loop"] = {"passes": len(passes), "read_errors": read_errors,
                       "mean_s": round(sum(passes) / len(passes), 3) if passes else None,
                       "max_s": max(passes) if passes else None}
        if not dashboard_checked:
            obs["dashboard"] = grafana_probe(h)
        # Fault to delivery on the pods' own clocks, read before the restore adds a ready line.
        obs["fault_logged_at"] = fault_time(pod_log(h, obs["fault_pod"]))
        obs["page_s_loop"] = obs["page_s"]
        obs["page_s"], obs["page_clock"] = page_clock(obs["page"], obs["fault_logged_at"], obs["page_s"])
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
