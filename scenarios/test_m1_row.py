"""Pure M1 helper and judge tests. No cluster (ADR-0028)."""
import base64
import http.server
import subprocess
import sys
import threading
import unittest

import judge
import m1_row

T = judge.THRESHOLDS["kind"]["M1"]


def dashboard(**over):
    return {"grafana_ready": True, "found": True, "provisioned": False, "panels": 5, "empty_panels": [], **over}


def telemetry(**over):
    return {"prometheus_ready": True, "alertmanager_ready": True, "grafana_ready": True, **over}


def hardened(**over):
    return {"profile": "hardened", "telemetry": telemetry(), "fault_applied": True, "fired_s": 66.0,
            "page_s": 74.0, "am_received": True, "resolved_s": 20.0,
            "page": {"status": "firing", "alertnames": ["M1WebAvailabilityLow"], "namespace": "selfheal-m1"},
            "dashboard": dashboard(), **over}


def baseline(**over):
    return {"profile": "baseline", "telemetry": telemetry(), "fault_applied": True, "fired_s": 66.0,
            "page_s": None, "am_received": True, "page": None, "dashboard": dashboard(), **over}


def verdicts(base, hard):
    b = judge.verdict("M1", "baseline", base, None)
    return b, judge.verdict("M1", "hardened", hard, b["status"])


class Judge(unittest.TestCase):
    def test_hardened_page_in_bound_with_a_full_dashboard_is_healed(self):
        b, h = verdicts(baseline(), hardened())
        self.assertEqual((b["status"], h["status"]), ("impact", "healed"))

    def test_baseline_that_fired_and_paged_nobody_is_impact(self):
        self.assertEqual(judge.verdict("M1", "baseline", baseline(), None)["status"], "impact")

    def test_baseline_that_paged_anyway_is_no_impact(self):
        b = judge.verdict("M1", "baseline", baseline(page_s=70.0), None)
        self.assertEqual(b["status"], "no-impact")

    def test_alertmanager_down_is_an_error_in_either_profile(self):
        down = {"telemetry": telemetry(alertmanager_ready=False)}
        self.assertEqual(judge.verdict("M1", "baseline", {**baseline(), **down}, None)["status"], "error")
        h = judge.verdict("M1", "hardened", {**hardened(), **down}, "impact")
        self.assertEqual(h["status"], "error")
        self.assertIn("alertmanager_ready", h["reason"])

    def test_grafana_down_is_an_error_not_a_miss(self):
        h = judge.verdict("M1", "hardened", hardened(telemetry=telemetry(grafana_ready=False)), "impact")
        self.assertEqual(h["status"], "error")

    def test_an_empty_panel_is_a_miss(self):
        _, h = verdicts(baseline(), hardened(dashboard=dashboard(empty_panels=["CPU vs limit"])))
        self.assertEqual(h["status"], "miss")
        self.assertIn("CPU vs limit", h["reason"])

    def test_a_dashboard_grafana_never_loaded_is_a_miss(self):
        _, h = verdicts(baseline(), hardened(dashboard=dashboard(found=False, panels=0)))
        self.assertEqual(h["status"], "miss")

    def test_too_few_panels_is_a_miss(self):
        _, h = verdicts(baseline(), hardened(dashboard=dashboard(panels=4)))
        self.assertEqual(h["status"], "miss")

    def test_a_late_page_is_a_miss(self):
        _, h = verdicts(baseline(), hardened(page_s=T["page_s"] + 1))
        self.assertEqual(h["status"], "miss")

    def test_no_page_in_hardened_is_a_miss(self):
        _, h = verdicts(baseline(), hardened(page_s=None, page=None))
        self.assertEqual(h["status"], "miss")

    def test_missing_telemetry_is_an_error_never_healed(self):
        for key in ("fault_applied", "fired_s", "page_s", "dashboard", "telemetry"):
            obs = hardened()
            del obs[key]
            self.assertEqual(judge.verdict("M1", "hardened", obs, "impact")["status"], "error", key)
        h = judge.verdict("M1", "hardened", hardened(dashboard={}), "impact")
        self.assertEqual(h["status"], "error")

    def test_a_rule_that_never_fired_is_an_error_not_no_impact(self):
        b = judge.verdict("M1", "baseline", baseline(fired_s=None), None)
        self.assertEqual(b["status"], "error")
        self.assertIn("never fired", b["reason"])

    def test_a_fault_that_was_never_applied_is_an_error(self):
        self.assertEqual(judge.verdict("M1", "baseline", baseline(fault_applied=False), None)["status"], "error")

    def test_resolved_notification_is_informational(self):
        _, h = verdicts(baseline(), hardened(resolved_s=None))
        self.assertEqual(h["status"], "healed")

    def test_a_page_for_another_namespace_does_not_count(self):
        _, h = verdicts(baseline(), hardened(page={"status": "firing", "namespace": "other"}))
        self.assertEqual(h["status"], "miss")


class Helpers(unittest.TestCase):
    def test_page_events_parse_markers_and_skip_garbage(self):
        log = "\n".join([
            'M1_PAGE_DELIVERED {"status": "firing", "alertnames": ["M1WebAvailabilityLow"]}',
            "M1_PAGE_DELIVERED not json",
            "O1_ALERT_DELIVERED {}",
            'M1_PAGE_DELIVERED {"status": "resolved", "alertnames": ["M1WebAvailabilityLow"]}',
        ])
        events = m1_row.page_events(log)
        self.assertEqual([e["status"] for e in events], ["firing", "resolved"])
        self.assertEqual(m1_row.first_page(events, "resolved")["status"], "resolved")
        self.assertIsNone(m1_row.first_page([{"status": "firing", "alertnames": ["Other"]}], "firing"))

    def test_alert_state_reads_only_m1_in_its_namespace(self):
        def doc(*alerts):
            return {"data": {"alerts": list(alerts)}}
        mine = {"labels": {"alertname": "M1WebAvailabilityLow", "namespace": "selfheal-m1"}}
        self.assertEqual(m1_row.alert_state(doc({**mine, "state": "pending"})), "pending")
        self.assertEqual(m1_row.alert_state(doc({**mine, "state": "pending"}, {**mine, "state": "firing"})), "firing")
        other = {"labels": {"alertname": "M1WebAvailabilityLow", "namespace": "x"}, "state": "firing"}
        self.assertIsNone(m1_row.alert_state(doc(other)))
        self.assertIsNone(m1_row.alert_state({}))

    def test_route_loaded_looks_for_the_operator_receiver_name(self):
        self.assertTrue(m1_row.route_loaded({"config": {"original": "receiver: selfheal-m1/m1-paging/m1-receiver"}}))
        self.assertFalse(m1_row.route_loaded({"config": {"original": "receiver: \"null\""}}))
        self.assertFalse(m1_row.route_loaded({}))

    def test_frame_has_data_needs_a_value(self):
        self.assertTrue(m1_row.frame_has_data({"frames": [{"data": {"values": [[1], [0]]}}]}))
        self.assertFalse(m1_row.frame_has_data({"frames": [{"data": {"values": [[], []]}}]}))
        self.assertFalse(m1_row.frame_has_data({"frames": []}))
        self.assertFalse(m1_row.frame_has_data({"error": "bad", "frames": [{"data": {"values": [[1]]}}]}))

    def test_dashboard_summary_flags_a_panel_with_any_empty_query(self):
        good = {"frames": [{"data": {"values": [[1], [2]]}}]}
        raw = {"health_status": 200, "health": {"database": "ok"}, "dashboard_status": 200,
               "dashboard": {"uid": "m1-availability", "panels": [{"title": "a"}, {"title": "b"}, {"title": "c"}]},
               "queries": [{"panel": "a", "status": 200, "result": good},
                           {"panel": "b", "status": 200, "result": good},
                           {"panel": "b", "status": 200, "result": {"frames": []}}]}
        out = m1_row.dashboard_summary(raw)
        self.assertTrue(out["grafana_ready"] and out["found"])
        self.assertEqual(out["panels"], 3)
        # b had one empty query, c was never queried.
        self.assertEqual(out["empty_panels"], ["b", "c"])

    def test_dashboard_summary_without_the_dashboard(self):
        out = m1_row.dashboard_summary({"health_status": 200, "health": {"database": "ok"}, "dashboard_status": 404})
        self.assertFalse(out["found"])

    def test_grafana_script_carries_only_the_encoded_credential(self):
        script = m1_row.grafana_script("admin", "s3cret-pw")
        self.assertNotIn("s3cret-pw", script)
        self.assertIn(base64.b64encode(b"admin:s3cret-pw").decode(), script)
        compile(script, "<grafana>", "exec")

    def test_windows_match_the_adr_thresholds(self):
        self.assertEqual(m1_row.BASELINE_WAIT_S, T["baseline_wait_s"])
        self.assertGreater(m1_row.HARDENED_WAIT_S, T["page_s"])
        self.assertEqual(T, {"page_s": 120, "baseline_wait_s": 150, "dashboard_panels_min": 5})

    def test_cloud_thresholds_equal_kind(self):
        # ADR-0028 cloud addendum, decision c: nothing in the page path leaves the cluster.
        for cloud in ("eks", "aks", "gke"):
            self.assertEqual(judge.THRESHOLDS[cloud]["M1"], T, cloud)
            self.assertIsNot(judge.THRESHOLDS[cloud]["M1"], T, cloud)

    def test_cloud_m1_judges_without_a_key_error(self):
        for cloud in ("eks", "aks", "gke"):
            b = judge.verdict("M1", "baseline", baseline(), None, target=cloud)
            h = judge.verdict("M1", "hardened", hardened(), b["status"], target=cloud)
            self.assertEqual((b["status"], h["status"]), ("impact", "healed"), cloud)


class FakeH:
    """Stands in for run.py's helper module: k() returns what the test sets, or raises."""
    def __init__(self, returncode=0, stdout="", raises=None):
        self.returncode, self.stdout, self.raises, self.calls = returncode, stdout, raises, []

    def k(self, *args, timeout=120, check=False, input=None):
        self.calls.append((args, input))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(args, self.returncode, self.stdout, "")


FIRING = {"data": {"alerts": [{"state": "firing", "labels": {"alertname": "M1WebAvailabilityLow",
                                                              "namespace": "selfheal-m1"}}]}}


class InPodReads(unittest.TestCase):
    """ADR-0028 cloud addendum, decision a: a failed read is unknown, never "no alert"."""

    def test_a_failed_exec_is_unknown_not_absent(self):
        probe = m1_row.parse_probe(1, "")
        self.assertIsNone(probe)
        self.assertEqual(m1_row.prom_state_from(probe), m1_row.UNKNOWN)
        self.assertFalse(m1_row.am_ready_from(probe))
        self.assertIsNone(m1_row.am_routed_from(probe))
        self.assertIsNone(m1_row.am_alerts_from(probe))

    def test_unparseable_output_is_a_failed_exec(self):
        self.assertIsNone(m1_row.parse_probe(0, "error: container not found"))
        self.assertIsNone(m1_row.parse_probe(0, ""))
        self.assertIsNone(m1_row.parse_probe(0, "[1, 2]"))

    def test_a_failed_request_inside_the_pod_is_unknown(self):
        probe = {"prom_alerts": {"status": 0, "body": None, "error": "URLError"},
                 "am_status": {"status": 503, "body": None}, "am_alerts": {"status": 0, "body": None}}
        self.assertEqual(m1_row.prom_state_from(probe), m1_row.UNKNOWN)
        self.assertIsNone(m1_row.am_routed_from(probe))
        self.assertIsNone(m1_row.am_alerts_from(probe))

    def test_a_read_that_was_not_asked_for_is_unknown(self):
        self.assertEqual(m1_row.prom_state_from({"am_alerts": {"status": 200, "body": []}}), m1_row.UNKNOWN)

    def test_a_good_read_separates_absent_from_firing(self):
        self.assertIsNone(m1_row.prom_state_from({"prom_alerts": {"status": 200, "body": {"data": {"alerts": []}}}}))
        self.assertEqual(m1_row.prom_state_from({"prom_alerts": {"status": 200, "body": FIRING}}), "firing")
        alerts = [{"labels": {"alertname": "M1WebAvailabilityLow"}}]
        self.assertTrue(m1_row.am_alerts_from({"am_alerts": {"status": 200, "body": alerts}}))
        self.assertFalse(m1_row.am_alerts_from({"am_alerts": {"status": 200, "body": []}}))
        self.assertTrue(m1_row.am_ready_from({"am_ready": {"status": 200, "body": "OK"}}))

    def test_a_failed_status_read_never_satisfies_the_route_removed_wait(self):
        # apply_m1_profile waits for am_routed(...) == want; baseline wants False.
        self.assertIsNot(m1_row.am_routed_from(None), False)
        status = {"config": {"original": 'receiver: "null"'}}
        self.assertIs(m1_row.am_routed_from({"am_status": {"status": 200, "body": status}}), False)

    def test_in_pod_execs_once_into_the_receiver_with_the_script_on_stdin(self):
        h = FakeH(stdout='noise\n{"prom_alerts": {"status": 200, "body": {"data": {"alerts": []}}}}\n')
        probe = m1_row.in_pod(h, "prom_alerts", "am_alerts")
        self.assertEqual(len(h.calls), 1)
        args, stdin = h.calls[0]
        self.assertEqual(args[:5], ("-n", "selfheal-m1", "exec", "-i", "deploy/m1-receiver"))
        self.assertNotIn("--raw", args)
        self.assertIn("kps-prometheus.monitoring.svc:9090/api/v1/alerts", stdin)
        self.assertIn("kps-alertmanager.monitoring.svc:9093/api/v2/alerts", stdin)
        self.assertNotIn("/api/v2/status", stdin)
        self.assertIsNone(m1_row.prom_state_from(probe))

    def test_an_exec_timeout_is_unknown_not_a_crash(self):
        h = FakeH(raises=subprocess.TimeoutExpired("kubectl", 40))
        self.assertIsNone(m1_row.in_pod(h, "prom_alerts"))
        self.assertEqual(m1_row.prom_state(h), m1_row.UNKNOWN)

    def test_telemetry_with_a_failed_exec_is_not_ready(self):
        tel = m1_row.telemetry(FakeH(returncode=1))
        self.assertEqual(tel, {"alertmanager_ready": False, "prometheus_ready": False, "probe_exec_ok": False})

    def test_the_probe_script_runs_against_real_http(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                code, body = {"/ok": (200, b'{"a": 1}'), "/text": (200, b"OK")}.get(self.path, (503, b""))
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        saved = dict(m1_row.READS)
        try:
            m1_row.READS.update({"prom_alerts": f"{base}/ok", "am_ready": f"{base}/text",
                                 "am_status": f"{base}/down", "am_alerts": "http://127.0.0.1:1/closed"})
            run = subprocess.run([sys.executable, "-I", "-"], input=m1_row.probe_script(list(m1_row.READS)),
                                 capture_output=True, text=True, timeout=30)
        finally:
            m1_row.READS.clear()
            m1_row.READS.update(saved)
            server.shutdown()
        out = m1_row.parse_probe(run.returncode, run.stdout)
        self.assertEqual(out["prom_alerts"], {"status": 200, "body": {"a": 1}})
        self.assertEqual(out["am_ready"], {"status": 200, "body": "OK"})
        self.assertEqual(out["am_status"]["status"], 503)
        self.assertEqual(out["am_alerts"]["status"], 0)


class PageClock(unittest.TestCase):
    """ADR-0028 EKS result: the page time comes from the pods' own log timestamps, not the loop."""
    RECEIVER = ("2026-12-02T07:44:24.879350447Z M1_PAGE_DELIVERED {\"alertnames\": [\"M1WebAvailabilityLow\"], "
                "\"namespace\": \"selfheal-m1\", \"status\": \"firing\"}\n"
                "2026-12-02T07:44:54.877691825Z M1_PAGE_DELIVERED {\"alertnames\": [\"M1WebAvailabilityLow\"], "
                "\"namespace\": \"selfheal-m1\", \"status\": \"resolved\"}\n")
    WEB = ('2026-12-02T07:42:50.813519142Z M1_FAULT {"ready": true}\n'
           '2026-12-02T07:43:03.398980290Z M1_FAULT {"ready": false}\n'
           '2026-12-02T07:44:30.272941208Z M1_FAULT {"ready": true}\n')

    def test_log_time_reads_kubectl_timestamps(self):
        self.assertAlmostEqual(m1_row.log_time("2026-12-02T07:43:03.398980290Z x"), 1796197383.398980, places=5)
        self.assertAlmostEqual(m1_row.log_time("2026-12-02T07:43:03Z x"), 1796197383.0, places=5)
        self.assertIsNone(m1_row.log_time('M1_PAGE_DELIVERED {"status": "firing"}'))
        self.assertIsNone(m1_row.log_time("not-a-timeZ x"))

    def test_page_events_carry_the_receiver_time(self):
        events = m1_row.page_events(self.RECEIVER)
        self.assertEqual([e["status"] for e in events], ["firing", "resolved"])
        self.assertAlmostEqual(events[0]["at"], 1796197464.879350, places=5)

    def test_fault_time_is_the_last_unready_line(self):
        self.assertAlmostEqual(m1_row.fault_time(self.WEB), 1796197383.398980, places=5)
        self.assertIsNone(m1_row.fault_time('2026-12-02T07:42:50Z M1_FAULT {"ready": true}\n'))

    def test_the_eks_run_reads_81_5s_not_the_loops_79_4s(self):
        page = m1_row.first_page(m1_row.page_events(self.RECEIVER), "firing")
        value, clock = m1_row.page_clock(page, m1_row.fault_time(self.WEB), 79.423)
        self.assertEqual(clock, "pod-logs")
        self.assertAlmostEqual(value, 81.48, places=2)

    def test_a_late_page_the_loop_would_pass_is_a_miss(self):
        # Delivered 121s after the fault; a 9s pass started at 115s would have recorded 115.
        page = {"status": "firing", "alertnames": ["M1WebAvailabilityLow"], "namespace": "selfheal-m1",
                "at": 1000.0 + 121}
        value, clock = m1_row.page_clock(page, 1000.0, 115.0)
        self.assertEqual((value, clock), (121.0, "pod-logs"))
        _, h = verdicts(baseline(), hardened(page_s=value, page=page))
        self.assertEqual(h["status"], "miss")

    def test_without_timestamps_the_loop_value_is_kept_and_labelled(self):
        self.assertEqual(m1_row.page_clock({"status": "firing"}, 1000.0, 74.0), (74.0, "loop"))
        self.assertEqual(m1_row.page_clock({"status": "firing", "at": 1074.0}, None, 74.0), (74.0, "loop"))
        self.assertEqual(m1_row.page_clock(None, 1000.0, None), (None, "loop"))

    def test_logs_are_read_with_timestamps(self):
        h = FakeH(stdout="")
        m1_row.receiver_log(h)
        m1_row.pod_log(h, "m1-web-abc")
        self.assertTrue(all("--timestamps" in args for args, _ in h.calls))


if __name__ == "__main__":
    unittest.main()
