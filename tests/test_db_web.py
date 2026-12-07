"""SQLite 留痕与框架无关 HTTP 路由测试。"""

import json
import os
import tempfile
import unittest

from app import db, web
from app.judge import NEGATIVE, PENDING, POSITIVE
from app.seed import STATIONS, seed


class _DBFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.conn = db.connect(self.db_path)
        db.init_db(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, query=None):
        return web.dispatch(self.conn, method, path, query=query, body=body)


class SeedAndReportTest(_DBFixture):
    def test_seed_produces_three_verdicts(self):
        result = seed(self.conn)
        statuses = {x["code"]: x["status"] for x in result["created"]}
        self.assertEqual(statuses, {"S1": POSITIVE, "S2": PENDING, "S3": NEGATIVE})
        rows = db.list_reports(self.conn)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["report_state"] == "active" for r in rows))

    def test_seed_idempotent(self):
        seed(self.conn)
        again = seed(self.conn)
        self.assertEqual(again["created"], [])
        self.assertEqual(set(again["skipped"]), {"S1", "S2", "S3"})
        self.assertEqual(len(db.list_reports(self.conn)), 3)

    def test_seed_reset_rebuilds(self):
        seed(self.conn)
        seed(self.conn, reset=True)
        self.assertEqual(len(db.list_reports(self.conn)), 3)


class SubmissionLifecycleTest(_DBFixture):
    def _station(self):
        return db.create_station(
            self.conn, "SX", "测试站",
            "2026-12-08T11:55:00Z", "2026-12-08T12:10:00Z",
        )

    def _good_payload(self):
        return {
            "predicted_start_utc": "2026-12-08T11:55:00Z",
            "predicted_end_utc": "2026-12-08T12:10:00Z",
            "no_disappearance": False,
            "segments": [
                {
                    "name": "全程段",
                    "calibrations": [
                        {"camera": "11:55:00", "utc": "2026-12-08T11:54:00Z"},
                        {"camera": "12:10:00", "utc": "2026-12-08T12:09:00Z"},
                    ],
                    "valid_intervals": [
                        {"camera_start": "11:55:30", "camera_end": "12:09:30"}
                    ],
                    "marks": [
                        {"kind": "disappearance", "camera_time": "12:03:11"},
                        {"kind": "reappearance", "camera_time": "12:06:44"},
                    ],
                }
            ],
        }

    def test_auto_submit_positive_and_supersedes_on_resubmit(self):
        sid = self._station()
        status, body = self.call(
            "POST", f"/api/stations/{sid}/submissions",
            {"mode": "auto", "data": self._good_payload()},
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["judgment"]["status"], POSITIVE)
        first_id = body["report_id"]
        self.assertEqual(body["report_state"], "active")

        # 改对时点后重报：旧报停用、新报生效，原报仍在库里
        payload2 = self._good_payload()
        payload2["segments"][0]["calibrations"][0]["utc"] = "2026-12-08T11:53:30Z"
        status, body2 = self.call(
            "POST", f"/api/stations/{sid}/submissions",
            {"mode": "auto", "data": payload2},
        )
        self.assertEqual(status, 201)
        self.assertEqual(body2["superseded_count"], 1)
        old = db.get_report(self.conn, first_id)
        self.assertEqual(old["report_state"], "superseded")
        self.assertIn("停用", old["supersede_reason"])
        # 物理记录未删除
        all_rows = db.list_reports(self.conn, sid)
        self.assertEqual(len(all_rows), 2)
        active = db.active_report(self.conn, sid)
        self.assertEqual(active["id"], body2["report_id"])

    def test_manual_mode_creates_draft_then_issue(self):
        sid = self._station()
        status, body = self.call(
            "POST", f"/api/stations/{sid}/submissions",
            {"mode": "manual", "data": self._good_payload()},
        )
        self.assertEqual(status, 201)
        draft_id = body["report_id"]
        self.assertEqual(body["report_state"], "draft")
        # 草稿不算生效报告
        self.assertIsNone(db.active_report(self.conn, sid))
        # 重复 manual 提交，旧草稿也被作废
        status, body2 = self.call(
            "POST", f"/api/stations/{sid}/submissions",
            {"mode": "manual", "data": self._good_payload()},
        )
        self.assertEqual(db.get_report(self.conn, draft_id)["report_state"], "superseded")
        new_draft = body2["report_id"]
        status, issued = self.call("POST", f"/api/reports/{new_draft}/issue")
        self.assertEqual(status, 200)
        self.assertEqual(issued["report"]["report_state"], "active")
        # 已生效的报告不能再 issue
        status, err = self.call("POST", f"/api/reports/{new_draft}/issue")
        self.assertEqual(status, 409)

    def test_missing_frame_self_test_scenario(self):
        """自测缺帧：录像区间被挖空一段，阳性降级为待核并指出缺口。"""
        sid = self._station()
        payload = self._good_payload()
        payload["segments"][0]["valid_intervals"] = [
            {"camera_start": "11:55:30", "camera_end": "12:02:30"},
            {"camera_start": "12:04:00", "camera_end": "12:09:30"},
        ]
        status, body = self.call(
            "POST", f"/api/stations/{sid}/submissions",
            {"mode": "auto", "data": payload},
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["judgment"]["status"], PENDING)
        self.assertTrue(body["judgment"]["gaps"])

    def test_other_stations_unaffected_by_supersede(self):
        seed(self.conn)
        s1 = self.conn.execute("SELECT id FROM stations WHERE code='S1'").fetchone()["id"]
        s2 = self.conn.execute("SELECT id FROM stations WHERE code='S2'").fetchone()["id"]
        before = db.active_report(self.conn, s2)["id"]
        status, body = self.call(
            "POST", f"/api/stations/{s1}/submissions",
            {"mode": "auto", "data": json.loads(
                db.latest_submission(self.conn, s1)["payload_json"])},
        )
        self.assertEqual(status, 201)
        self.assertEqual(db.active_report(self.conn, s2)["id"], before)

    def test_payload_snapshot_preserved(self):
        sid = self._station()
        payload = self._good_payload()
        self.call("POST", f"/api/stations/{sid}/submissions",
                  {"mode": "auto", "data": payload})
        sub = db.latest_submission(self.conn, sid)
        self.assertEqual(json.loads(sub["payload_json"])["segments"], payload["segments"])


class HttpValidationTest(_DBFixture):
    def test_404_unknown_station(self):
        status, body = self.call("GET", "/api/stations/999")
        self.assertEqual(status, 404)
        self.assertIn("不存在", body["error"])

    def test_400_bad_mode(self):
        sid = db.create_station(self.conn, "SX", "测试站")
        status, body = self.call(
            "POST", f"/api/stations/{sid}/submissions",
            {"mode": "weird", "data": {"segments": []}},
        )
        self.assertEqual(status, 400)

    def test_409_duplicate_station_code(self):
        db.create_station(self.conn, "SX", "测试站")
        status, body = self.call("POST", "/api/stations", {"code": "SX", "name": "另一个"})
        self.assertEqual(status, 409)

    def test_unknown_route(self):
        status, _ = self.call("GET", "/api/nope")
        self.assertEqual(status, 404)

    def test_health_and_listing(self):
        self.assertEqual(self.call("GET", "/api/health"), (200, {"status": "ok"}))
        status, body = self.call("GET", "/api/stations")
        self.assertEqual(status, 200)
        self.assertEqual(body["stations"], [])

    def test_report_list_filter(self):
        seed(self.conn)
        s1 = self.conn.execute("SELECT id FROM stations WHERE code='S1'").fetchone()["id"]
        status, body = self.call("GET", "/api/reports", query={"station_id": str(s1)})
        self.assertEqual(status, 200)
        self.assertTrue(all(r["station_id"] == s1 for r in body["reports"]))


if __name__ == "__main__":
    unittest.main()
