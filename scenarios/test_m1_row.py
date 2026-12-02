"""Pure M1 helper and judge tests. No cluster (ADR-0028)."""
import base64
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


if __name__ == "__main__":
    unittest.main()
