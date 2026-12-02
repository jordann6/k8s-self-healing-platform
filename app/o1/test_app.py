import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import app


def webhook(status="firing", **over):
    body = {"version": "4", "status": status,
            "commonLabels": {"alertname": "M1WebAvailabilityLow", "namespace": "selfheal-m1"},
            "alerts": [{"labels": {"alertname": "M1WebAvailabilityLow", "severity": "page"},
                        "startsAt": "2026-12-01T10:00:00Z"}]}
    body.update(over)
    return body


class HandlerTests(unittest.TestCase):
    def test_alert_contract_requires_quarantine_kind(self):
        self.assertEqual(app.NS, "selfheal-o1")
        payload = {"kind": "quarantine", "target_uid": "uid-1"}
        self.assertEqual(json.loads(json.dumps(payload))["kind"], "quarantine")

    @mock.patch("builtins.open", mock.mock_open(read_data="token"))
    @mock.patch("urllib.request.urlopen")
    @mock.patch("ssl.create_default_context")
    def test_api_uses_merge_patch(self, _context, urlopen):
        urlopen.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'
        request_body = {"metadata": {"labels": {"x": None}}}
        result = app.api("PATCH", "/api/v1/namespaces/n/pods/p", request_body)
        request = urlopen.call_args.args[0]
        self.assertEqual(result, {"ok": True})
        self.assertEqual(request.get_method(), "PATCH")
        self.assertEqual(request.headers["Content-type"], "application/merge-patch+json")


class M1PureTests(unittest.TestCase):
    def test_readiness_fails_only_with_the_toggle_and_the_fault(self):
        self.assertEqual(app.get_status("/healthz", False, True), 503)
        self.assertEqual(app.get_status("/healthz", False, False), 200)
        self.assertEqual(app.get_status("/healthz", True, True), 200)

    def test_liveness_never_fails(self):
        self.assertEqual(app.get_status("/livez", False, True), 200)

    def test_page_summary_reads_a_v4_webhook(self):
        self.assertEqual(app.page_summary(webhook()), {
            "status": "firing", "alertnames": ["M1WebAvailabilityLow"],
            "namespace": "selfheal-m1", "startsAt": "2026-12-01T10:00:00Z"})

    def test_page_summary_rejects_other_bodies(self):
        for body in ({}, {"kind": "quarantine"}, webhook(version="3"), webhook(alerts=[]), webhook(alerts="x"), []):
            self.assertIsNone(app.page_summary(body))


class M1HandlerTests(unittest.TestCase):
    def setUp(self):
        app.STATE["ready"] = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        app.STATE["ready"] = True

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_without_the_toggle_the_fault_endpoint_does_not_exist(self):
        with mock.patch.dict(os.environ, {"M1_FAULT_TOGGLE": ""}):
            self.assertEqual(self.call("POST", "/fault", {"ready": False}), 404)
            self.assertEqual(self.call("GET", "/healthz"), 200)

    def test_toggle_makes_readiness_fail_and_liveness_hold(self):
        with mock.patch.dict(os.environ, {"M1_FAULT_TOGGLE": "1"}), mock.patch("builtins.print"):
            self.assertEqual(self.call("POST", "/fault", {"ready": False}), 200)
            self.assertEqual(self.call("GET", "/healthz"), 503)
            self.assertEqual(self.call("GET", "/livez"), 200)
            self.assertEqual(self.call("POST", "/fault", {"ready": True}), 200)
            self.assertEqual(self.call("GET", "/healthz"), 200)

    def test_toggle_rejects_a_non_boolean(self):
        with mock.patch.dict(os.environ, {"M1_FAULT_TOGGLE": "1"}):
            self.assertEqual(self.call("POST", "/fault", {"ready": "no"}), 400)

    def test_alertmanager_webhook_prints_the_marker(self):
        with mock.patch("builtins.print") as printed:
            self.assertEqual(self.call("POST", "/alertmanager", webhook()), 200)
        line = printed.call_args.args[0]
        self.assertTrue(line.startswith("M1_PAGE_DELIVERED "))
        self.assertEqual(json.loads(line.split(" ", 1)[1])["status"], "firing")

    def test_alertmanager_rejects_a_bad_body(self):
        self.assertEqual(self.call("POST", "/alertmanager", {"kind": "quarantine"}), 400)

    def test_o1_alert_contract_is_unchanged(self):
        with mock.patch("builtins.print"):
            self.assertEqual(self.call("POST", "/alerts", {"kind": "quarantine"}), 202)
        self.assertEqual(self.call("POST", "/alerts", {"kind": "other"}), 400)


if __name__ == "__main__":
    unittest.main()
