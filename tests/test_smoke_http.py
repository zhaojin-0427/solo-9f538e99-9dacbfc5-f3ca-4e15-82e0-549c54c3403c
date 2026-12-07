"""HTTP 全链路冒烟：用 wsgiref 起内存服务，走真实 socket 调用同一套路由。

本机没有 Flask 也能验证静态页与 API 的完整 HTTP 行为；容器内 Flask 适配
复用同一张路由表（app/web.py 的 ROUTES）。
"""

import json
import os
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from wsgiref.simple_server import make_server

from app import db
from tools.smoke_server import make_application


class SmokeServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "smoke.db")
        cls.conn = db.connect(cls.db_path, check_same_thread=False)
        db.init_db(cls.conn)
        cls.httpd = make_server("127.0.0.1", 0, make_application(cls.conn))
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.conn.close()
        cls.tmp.cleanup()

    def _req(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=json.dumps(body) if body is not None else None,
                     headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), raw

    def test_index_page_served(self):
        status, headers, raw = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn("掩星".encode(), raw)

    def test_full_flow_over_http(self):
        status, _, raw = self._req("POST", "/api/seed", {})
        self.assertEqual(status, 201)
        data = json.loads(raw)
        self.assertEqual(len(data["created"]), 3)

        status, _, raw = self._req("GET", "/api/stations")
        stations = json.loads(raw)["stations"]
        s1 = next(s for s in stations if s["code"] == "S1")
        self.assertEqual(s1["active_report"]["status"], "positive")

        status, _, raw = self._req("GET", f"/api/stations/{s1['id']}")
        self.assertEqual(status, 200)
        detail = json.loads(raw)
        self.assertTrue(detail["reports"][0]["reasons"])

        status, _, raw = self._req("GET", "/api/reports")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(raw)["reports"]), 3)

    def test_bad_json_returns_400(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/api/stations", body="{not-json",
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 400)
        resp.read()
        conn.close()

    def test_static_js_asset_404(self):
        status, _, _ = self._req("GET", "/static/nope.js")
        self.assertEqual(status, 404)

    def test_localization_flow_over_http(self):
        self._req("POST", "/api/seed", {})
        status, _, raw = self._req("GET", "/api/reports")
        reports = json.loads(raw)["reports"]
        r1 = next(r for r in reports if r["station_code"] == "S1"
                   and r["report_state"] == "active" and r["status"] == "positive")
        r3 = next(r for r in reports if r["station_code"] == "S3"
                   and r["report_state"] == "active" and r["status"] == "negative")
        body = {
            "radius_km": "120", "speed_km_s": "1", "tolerance_s": "15",
            "stations": [
                {"report_id": r1["id"], "x_km": "0",
                 "center_utc": "2026-12-08T12:03:58Z"},
                {"report_id": r3["id"], "x_km": "0",
                 "center_utc": "2026-12-08T12:02:00Z"},
            ],
        }
        status, _, raw = self._req("POST", "/api/localization/evaluate", body)
        self.assertEqual(status, 200, raw)
        result = json.loads(raw)
        self.assertFalse(result["feasible"])
        self.assertEqual({c["report_id"] for c in result["conflict"]["core"]},
                         {r1["id"], r3["id"]})

        body["stations"].pop()  # 只留 S1 → 有解
        status, _, raw = self._req("POST", "/api/localization/runs", body)
        self.assertEqual(status, 201, raw)
        run_id = json.loads(raw)["run_id"]

        status, _, raw = self._req("GET", f"/api/localization/runs/{run_id}")
        self.assertEqual(status, 200)
        detail = json.loads(raw)
        self.assertFalse(detail["freshness"]["stale"])
        self.assertEqual(detail["run"]["source_report_ids"], [r1["id"]])

        status, _, raw = self._req("GET", "/api/localization/runs")
        self.assertEqual(status, 200)
        self.assertTrue(any(r["id"] == run_id for r in json.loads(raw)["runs"]))


if __name__ == "__main__":
    unittest.main()
