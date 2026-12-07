"""影心横向定位核算测试：纯几何求解、端点开闭/单点、冲突核、HTTP 路由与过期回查。"""

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app import db, web
from app.localize import (
    FeasibleInterval,
    Params,
    ResolvedStation,
    _runs_to_intervals,
    build_conflict,
    solve_intervals,
    utc_to_seconds,
)
from app.seed import seed

UTC = timezone.utc
BASE = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


def sec(dt_offset: float) -> float:
    return utc_to_seconds(BASE + timedelta(seconds=dt_offset))


def make_station(
    report_id: int,
    status: str,
    x: float,
    t: float,
    d: float | None = None,
    u: float | None = None,
    ws: float | None = None,
    we: float | None = None,
    order: int | None = None,
) -> ResolvedStation:
    return ResolvedStation(
        order=report_id if order is None else order,
        report_id=report_id,
        station_id=report_id,
        code=f"S{report_id}",
        name=f"站{report_id}",
        status=status,
        x_km=x,
        center_t=sec(t),
        center_utc_text="",
        disappear_t=sec(d) if d is not None else None,
        reappear_t=sec(u) if u is not None else None,
        window_start_t=sec(ws) if ws is not None else None,
        window_end_t=sec(we) if we is not None else None,
    )


class IntervalAtomTest(unittest.TestCase):
    """原子合并器必须如实产出开闭端与单点。"""

    def test_closed_run_and_singleton(self):
        intervals = _runs_to_intervals([0.0, 10.0, 20.0], [True, True, True], [True, True])
        self.assertEqual(len(intervals), 1)
        iv = intervals[0]
        self.assertEqual((iv.lo, iv.hi), (0.0, 20.0))
        self.assertFalse(iv.lo_open or iv.hi_open)
        self.assertEqual(iv.bracket_text(), "[0, 20]")

        single = _runs_to_intervals([5.0], [True], [])
        self.assertEqual(len(single), 1)
        self.assertTrue(single[0].is_point)
        self.assertEqual(single[0].bracket_text(), "{5}")

    def test_open_gap_between_failed_points(self):
        intervals = _runs_to_intervals([0.0, 10.0], [False, False], [True])
        self.assertEqual(len(intervals), 1)
        iv = intervals[0]
        self.assertTrue(iv.lo_open and iv.hi_open)
        self.assertEqual(iv.bracket_text(), "(0, 10)")

    def test_half_open_runs(self):
        # G0 可行而 P0 不可行、P1 可行 → (0,10]
        ivs = _runs_to_intervals([0.0, 10.0, 20.0], [False, True, False], [True, False])
        self.assertEqual([i.bracket_text() for i in ivs], ["(0, 10]"])
        # P1 可行后接可行 G1 到不可行 P2 → [10, 20)
        ivs = _runs_to_intervals([0.0, 10.0, 20.0], [False, True, False], [False, True])
        self.assertEqual([i.bracket_text() for i in ivs], ["[10, 20)"])

    def test_formatting(self):
        self.assertEqual(FeasibleInterval(-20.0, -20.0).bracket_text(), "{-20}")
        self.assertEqual(
            FeasibleInterval(1.2345678, 2.0, True, False).bracket_text(),
            "(1.234568, 2]",
        )


class SolverMathTest(unittest.TestCase):
    P15 = Params(120.0, 1.0, 15.0)

    def test_single_positive_demo_interval(self):
        # 真实种子 S1 报告：D=12:02:11(=131s) U=12:05:44(=344s)，
        # 填写 t=12:03:58(=238s)，x=0；τ=15 → L=92 H=121（圆顶 120）。
        s1 = make_station(1, "positive", 0.0, 238, d=131, u=344)
        out = solve_intervals(self.P15, [s1])
        self.assertTrue(out.feasible)
        self.assertEqual(len(out.intervals), 1)
        iv = out.intervals[0]
        self.assertFalse(iv.lo_open or iv.hi_open)
        self.assertAlmostEqual(iv.lo, -77.0454411370, places=6)
        self.assertAlmostEqual(iv.hi, 77.0454411370, places=6)

    def test_tighter_tolerance_splits_into_two_arms(self):
        p = Params(120.0, 1.0, 11.0)
        s1 = make_station(1, "positive", 0.0, 238, d=131, u=344)
        out = solve_intervals(p, [s1])
        self.assertEqual(
            [i.bracket_text() for i in out.intervals],
            ["[-72, -26.664583]", "[26.664583, 72]"],
        )
        for iv in out.intervals:
            self.assertFalse(iv.lo_open or iv.hi_open)

    def test_exact_timing_centerline_preserves_singleton(self):
        # τ=0，事件时长 200s 恰为 R/v 最大弦 → c 必须等于站横向坐标。
        p = Params(100.0, 1.0, 0.0)
        s = make_station(1, "positive", 30.0, 100, d=0, u=200)
        out = solve_intervals(p, [s])
        self.assertEqual(len(out.intervals), 1)
        self.assertTrue(out.intervals[0].is_point)
        self.assertEqual(out.intervals[0].bracket_text(), "{30}")

    def test_two_positives_touch_at_one_point(self):
        # A: q=80 → 半径 60，x=-10 → 候选 {-70, 50}
        # B: q=60 → 半径 80，x=-30 → 候选 {-110, 50}；交集仅 {50}。
        p = Params(100.0, 1.0, 0.0)
        a = make_station(1, "positive", -10.0, 0, d=-80, u=80)
        b = make_station(2, "positive", -30.0, 0, d=-60, u=60)
        out = solve_intervals(p, [a, b])
        self.assertEqual(len(out.intervals), 1)
        self.assertTrue(out.intervals[0].is_point)
        self.assertAlmostEqual(out.intervals[0].lo, 50.0, places=9)

    def test_negative_open_hole_clips_and_boundary_survives(self):
        s1 = make_station(1, "positive", 0.0, 238, d=131, u=344)
        # S3：窗 [-300,600]，t=120 → Q=0，排除开区间 (100-120,100+120)=(-20,220)
        s3 = make_station(3, "negative", 100.0, 120, ws=-300, we=600)
        out = solve_intervals(self.P15, [s1, s3])
        self.assertEqual(len(out.intervals), 1)
        iv = out.intervals[0]
        self.assertAlmostEqual(iv.lo, -77.0454411370, places=6)
        self.assertAlmostEqual(iv.hi, -20.0, places=9)
        # 阴性开洞边界点本身零时长遮挡，按规则保留 → 右端闭
        self.assertFalse(iv.hi_open)

    def test_negative_covering_all_yields_conflict_core(self):
        s1 = make_station(1, "positive", 0.0, 238, d=131, u=344)
        s3 = make_station(3, "negative", 0.0, 120, ws=-300, we=600)
        out = solve_intervals(self.P15, [s1, s3])
        self.assertFalse(out.feasible)
        conflict = build_conflict(self.P15, [s1, s3])
        self.assertEqual([x["report_id"] for x in conflict["prefix"]], [1, 3])
        self.assertEqual({x["report_id"] for x in conflict["core"]}, {1, 3})
        self.assertTrue(conflict["core_minimal"])
        # 移去阴性站后单阳性有解；移去阳性站后只剩阴性（无界可行）
        self.assertTrue(solve_intervals(self.P15, [s1]).feasible)
        self.assertTrue(solve_intervals(self.P15, [s3]).feasible)

    def test_negative_with_no_window_overlap_excludes_nothing(self):
        # 预测窗完全在中心经过时刻很久之前：最大弦也碰不到窗 → 阴性无约束。
        s1 = make_station(1, "positive", 0.0, 238, d=131, u=344)
        s3 = make_station(3, "negative", 500.0, 238, ws=-300, we=-200)
        out = solve_intervals(self.P15, [s1, s3])
        self.assertTrue(out.feasible)
        self.assertEqual(len(out.intervals), 1)
        self.assertFalse(out.station_results[1]["excludes"])

    def test_impossible_positive_when_tolerance_too_tight(self):
        # τ=0 且 t 不是报告中点：两个边约束无法同时满足 → 无解，冲突核即本站。
        p = Params(120.0, 1.0, 0.0)
        s1 = make_station(1, "positive", 0.0, 238, d=131, u=344)
        out = solve_intervals(p, [s1])
        self.assertFalse(out.feasible)
        conflict = build_conflict(p, [s1])
        self.assertEqual([x["report_id"] for x in conflict["core"]], [1])
        self.assertTrue(conflict["core_minimal"])


class LocalizeApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(os.path.join(self.tmp.name, "loc.db"))
        db.init_db(self.conn)
        seed(self.conn)
        self.s1 = self.conn.execute("SELECT id FROM stations WHERE code='S1'").fetchone()["id"]
        self.s3 = self.conn.execute("SELECT id FROM stations WHERE code='S3'").fetchone()["id"]
        self.r1 = db.active_report(self.conn, self.s1)["id"]
        self.r3 = db.active_report(self.conn, self.s3)["id"]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None):
        return web.dispatch(self.conn, method, path, body=body)

    def solve_body(self, *entries, radius="120", speed="1", tol="15"):
        return {
            "radius_km": radius, "speed_km_s": speed, "tolerance_s": tol,
            "stations": list(entries),
        }

    def s1_entry(self, x="0", t="2026-12-08T12:03:58Z", rid=None):
        return {"report_id": rid or self.r1, "x_km": x, "center_utc": t}

    def s3_entry(self, x="100", t="2026-12-08T12:02:00Z"):
        return {"report_id": self.r3, "x_km": x, "center_utc": t}

    def test_evaluate_solve_and_result_carries_report_numbers(self):
        status, body = self.call("POST", "/api/localization/evaluate",
                                 self.solve_body(self.s1_entry()))
        self.assertEqual(status, 200, body)
        self.assertTrue(body["feasible"])
        self.assertEqual(len(body["intervals"]), 1)
        self.assertEqual([s["report_id"] for s in body["sources"]], [self.r1])
        self.assertEqual(body["sources"][0]["code"], "S1")
        self.assertIn("disappearance_utc", body["sources"][0])
        # 每个站的核算明细都附报告号
        self.assertEqual(body["station_results"][0]["report_id"], self.r1)

    def test_evaluate_conflict_returns_cores(self):
        status, body = self.call(
            "POST", "/api/localization/evaluate",
            self.solve_body(self.s1_entry(), self.s3_entry(x="0")),
        )
        self.assertEqual(status, 200, body)
        self.assertFalse(body["feasible"])
        conflict = body["conflict"]
        self.assertEqual(conflict["core_size"], 2)
        self.assertTrue(conflict["core_minimal"])
        # 前缀顺序与勾选顺序一致
        self.assertEqual([x["report_id"] for x in conflict["prefix"]],
                         [self.r1, self.r3])

    def test_validation_errors(self):
        status, body = self.call("POST", "/api/localization/evaluate", {})
        self.assertEqual(status, 400)

        status, body = self.call(
            "POST", "/api/localization/evaluate",
            self.solve_body(self.s3_entry()),  # 只有阴性
        )
        self.assertEqual(status, 400)
        self.assertIn("阳性", body["error"])

        bad_r = self.solve_body(self.s1_entry())
        bad_r["radius_km"] = "-5"
        status, body = self.call("POST", "/api/localization/evaluate", bad_r)
        self.assertEqual(status, 400)

        bad_t = self.solve_body(self.s1_entry(t="not-a-time"))
        status, body = self.call("POST", "/api/localization/evaluate", bad_t)
        self.assertEqual(status, 400)

        status, body = self.call(
            "POST", "/api/localization/evaluate",
            self.solve_body({"report_id": 99999, "x_km": "0",
                             "center_utc": "2026-12-08T12:03:58Z"}),
        )
        self.assertEqual(status, 404)

        dup = self.solve_body(self.s1_entry(), self.s1_entry())
        status, body = self.call("POST", "/api/localization/evaluate", dup)
        self.assertEqual(status, 400)
        self.assertIn("重复", body["error"])

    def test_negative_uses_original_submission_window(self):
        # S3 原提交预测窗为 11:55~12:10；把 t 放到窗外且 Q 很大时阴性不切。
        entry = self.s3_entry(x="0", t="2026-12-08T11:00:00Z")
        status, body = self.call(
            "POST", "/api/localization/evaluate",
            self.solve_body(self.s1_entry(), entry),
        )
        self.assertEqual(status, 200, body)
        neg = body["station_results"][1]
        self.assertEqual(neg["predicted_start_utc"], "2026-12-08T11:55:00Z")
        self.assertEqual(neg["predicted_end_utc"], "2026-12-08T12:10:00Z")

    def test_run_persist_list_review_and_stale_after_supersede(self):
        body = self.solve_body(self.s1_entry())
        status, created = self.call("POST", "/api/localization/runs", body)
        self.assertEqual(status, 201, created)
        run_id = created["run_id"]
        self.assertTrue(created["result"]["feasible"])

        status, listing = self.call("GET", "/api/localization/runs")
        self.assertEqual(status, 200)
        row = next(r for r in listing["runs"] if r["id"] == run_id)
        self.assertEqual(row["source_report_ids"], [self.r1])
        self.assertFalse(row["stale"])

        status, detail = self.call("GET", f"/api/localization/runs/{run_id}")
        self.assertEqual(status, 200)
        self.assertFalse(detail["freshness"]["stale"])
        self.assertEqual(detail["freshness"]["sources"][0]["report_id"], self.r1)

        # S1 用原 payload 重新 auto 报送 → 旧报告停用、新报告生效
        from app.seed import STATIONS
        payload = next(s["payload"] for s in STATIONS if s["code"] == "S1")
        status, submitted = self.call(
            "POST", f"/api/stations/{self.s1}/submissions",
            {"mode": "auto", "data": payload},
        )
        self.assertEqual(status, 201, submitted)
        new_id = submitted["report_id"]
        self.assertEqual(db.get_report(self.conn, self.r1)["report_state"], "superseded")

        # 回查旧结果 → 过期，附当前生效报告号
        status, detail = self.call("GET", f"/api/localization/runs/{run_id}")
        self.assertEqual(status, 200)
        fresh = detail["freshness"]
        self.assertTrue(fresh["stale"])
        src = fresh["sources"][0]
        self.assertEqual(src["report_state"], "superseded")
        self.assertEqual(src["current_active_report_id"], new_id)

        status, listing = self.call("GET", "/api/localization/runs")
        self.assertTrue(next(r for r in listing["runs"] if r["id"] == run_id)["stale"])

        # 用停用报告核算 → 409
        status, err = self.call("POST", "/api/localization/evaluate", body)
        self.assertEqual(status, 409)
        self.assertIn("停用", err["error"])

        # 未知核算记录 → 404
        status, _ = self.call("GET", "/api/localization/runs/99999")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
