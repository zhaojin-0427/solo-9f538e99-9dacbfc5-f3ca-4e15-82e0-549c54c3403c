"""影心横向定位 · 端到端试算与回查自测（纯标准库，走同一套 web 路由）。

覆盖任务要求的交付前核对：
1. 有解算例：演示 S1 单阳性 → 完整可行区间（含端点数值）；
2. 阴性站裁切：S3 阴性约束把区间切到负边界，边界点保留（闭端）；
3. 无解算例：S3 位置使所有 c 冲突 → 输出首次无解前缀与极小冲突核；
4. 留存 + 回查：核算记录落库；S1 报告换发（旧报 superseded）后，
   回查旧结果必须标明「结果过期」并给出当前生效报告号；
5. 用已停用报告重新核算 → 409。

用法：python -I tools/localize_selftest.py
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, web
from app.seed import STATIONS, seed


def line(title: str) -> None:
    print("\n" + "=" * 72 + f"\n{title}\n" + "=" * 72)


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    conn = db.connect(os.path.join(tmp.name, "localize_selftest.db"))
    db.init_db(conn)
    seed(conn)

    def call(method, path, body=None):
        status, payload = web.dispatch(conn, method, path, body=body)
        return status, payload

    def station_by_code(code):
        row = conn.execute("SELECT * FROM stations WHERE code=?", (code,)).fetchone()
        return row

    s1 = station_by_code("S1")
    s3 = station_by_code("S3")
    r1 = db.active_report(conn, s1["id"])
    r3 = db.active_report(conn, s3["id"])
    print(f"演示站：S1 id={s1['id']} 生效报告 #{r1['id']}（positive，"
          f"消失 {r1['disappearance_utc']} / 复现 {r1['reappearance_utc']}）")
    print(f"演示站：S3 id={s3['id']} 生效报告 #{r3['id']}（negative）")
    assert r1["status"] == "positive" and r3["status"] == "negative"

    # 演示算例参数（与页面「填入算例」按钮一致）
    base_params = {"radius_km": "120", "speed_km_s": "1", "tolerance_s": "15"}
    s1_entry = {
        "report_id": r1["id"],
        "x_km": "0",
        "center_utc": "2026-12-08T12:03:58Z",
    }
    s3_clip_entry = {
        "report_id": r3["id"],
        "x_km": "100",
        "center_utc": "2026-12-08T12:02:00Z",
    }
    s3_conflict_entry = {
        "report_id": r3["id"],
        "x_km": "0",
        "center_utc": "2026-12-08T12:02:00Z",
    }

    # ------------------------------------------------------------ 场景一：有解
    line("场景一 · 有解：S1 单阳性，R=120km v=1km/s τ=15s，x=0 t=12:03:58Z")
    body = {**base_params, "stations": [s1_entry]}
    status, res = call("POST", "/api/localization/evaluate", body)
    assert status == 200, res
    assert res["feasible"] is True, res
    for iv in res["intervals"]:
        print(f"  可行区间 {iv['bracket']}  (lo={iv['lo']:.6f}, hi={iv['hi']:.6f}, "
              f"kind={iv['kind']})")
    assert len(res["intervals"]) == 1
    iv = res["intervals"][0]
    assert iv["kind"] == "interval" and not iv["lo_open"] and not iv["hi_open"]
    assert abs(iv["lo"] + 77.0454411370) < 1e-6
    assert abs(iv["hi"] - 77.0454411370) < 1e-6
    sr1 = res["station_results"][0]
    print(f"  单站半弦约束 q∈[{sr1['q_lower_s']}, {sr1['q_upper_s']}]s，"
          f"内半径 a={sr1['inner_radius_km']:.3f}km，外半径 b={sr1['outer_radius_km']}km")
    print(f"  结果附报告号：{[s['report_id'] for s in res['sources']]} "
          f"（{res['sources'][0]['code']}）")

    # --------------------------------------------- 场景一 B：容差收窄 → 双区间
    line("场景一B · 容差 τ=11s：q∈[96,117] 与圆弦相交，可行域分裂为两条闭区间")
    arms_body = {"radius_km": "120", "speed_km_s": "1", "tolerance_s": "11",
                 "stations": [s1_entry]}
    status, arms_res = call("POST", "/api/localization/evaluate", arms_body)
    assert status == 200 and arms_res["feasible"], arms_res
    print("  可行区间：", [iv["bracket"] for iv in arms_res["intervals"]])
    assert len(arms_res["intervals"]) == 2
    lo_iv, hi_iv = arms_res["intervals"]
    assert abs(lo_iv["lo"] + 72.0) < 1e-9 and abs(lo_iv["hi"] + 26.6645832519) < 1e-6
    assert abs(hi_iv["lo"] - 26.6645832519) < 1e-6 and abs(hi_iv["hi"] - 72.0) < 1e-9

    # ------------------------------------------------- 场景二：阴性裁切边界
    line("场景二 · 有解但被阴性 S3 裁切：S3 x=100，其排除开区间 ( -20, 220 )")
    body = {**base_params, "stations": [s1_entry, s3_clip_entry]}
    status, res = call("POST", "/api/localization/evaluate", body)
    assert status == 200, res
    assert res["feasible"] is True, res
    for iv in res["intervals"]:
        print(f"  可行区间 {iv['bracket']}")
    assert len(res["intervals"]) == 1
    iv = res["intervals"][0]
    assert abs(iv["lo"] + 77.0454411370) < 1e-6
    assert abs(iv["hi"] + 20.0) < 1e-6 and not iv["hi_open"]
    neg_view = res["station_results"][1]
    print(f"  S3 原预测窗 {neg_view['predicted_start_utc']} ~ "
          f"{neg_view['predicted_end_utc']}（取自阴性报告 #{r3['id']} 原提交 "
          f"#{r3['submission_id']}）")
    print(f"  S3 排除开区间 {neg_view['forbidden_open_interval']['bracket']}；"
          f"边界 c=-20 处遮挡时长为 0，按规则保留为闭端")

    # ------------------------------------------------------------ 场景三：无解
    line("场景三 · 无解：S3 x=0，排除开区间 (-120,120) 完整覆盖 S1 可行域")
    body = {**base_params, "stations": [s1_entry, s3_conflict_entry]}
    status, res = call("POST", "/api/localization/evaluate", body)
    assert status == 200, res
    assert res["feasible"] is False, res
    conflict = res["conflict"]
    print("  首次无解前缀（勾选顺序）：",
          [(x["order"] + 1, f"#{x['report_id']}", x["code"], x["status"])
           for x in conflict["prefix"]], f"→ 前 {conflict['prefix_size']} 站")
    print("  极小冲突核（移去任一站即有解）：",
          [(f"#{x['report_id']}", x["code"], x["status"], f"x={x['x_text']}")
           for x in conflict["core"]],
          "minimal =", conflict["core_minimal"])
    assert [x["report_id"] for x in conflict["prefix"]] == [r1["id"], r3["id"]]
    assert {x["report_id"] for x in conflict["core"]} == {r1["id"], r3["id"]}
    assert conflict["core_minimal"] is True

    # --------------------------------------------- 场景四：留存、换发、回查过期
    line("场景四 · 核算留存 → S1 报告换发 → 回查旧结果标明过期")
    status, created = call("POST", "/api/localization/runs",
                            {**base_params, "stations": [s1_entry]})
    assert status == 201, created
    run_id = created["run_id"]
    print(f"  核算记录 #{run_id} 已留存（来源报告 #{r1['id']}）")

    status, listing = call("GET", "/api/localization/runs")
    assert status == 200
    assert any(r["id"] == run_id and r["stale"] is False for r in listing["runs"])
    print(f"  列表 {len(listing['runs'])} 条；回查新鲜度 stale=False")

    status, detail = call("GET", f"/api/localization/runs/{run_id}")
    assert status == 200 and detail["freshness"]["stale"] is False
    print(f"  回查 #{run_id}：{detail['freshness']['checked_at']} 来源均生效")

    # S1 用原演示 payload 重新 auto 报送：旧生效报告被停用、新报告换发
    s1_payload = next(s["payload"] for s in STATIONS if s["code"] == "S1")
    status, submitted = call(
        "POST", f"/api/stations/{s1['id']}/submissions",
        {"mode": "auto", "data": s1_payload},
    )
    assert status == 201, submitted
    new_r1 = submitted["report_id"]
    print(f"  S1 换发：旧报告 #{r1['id']} → superseded；新报告 #{new_r1} 生效"
          f"（作废 {submitted['superseded_count']} 份）")
    assert db.get_report(conn, r1["id"])["report_state"] == "superseded"
    assert db.active_report(conn, s1["id"])["id"] == new_r1

    status, detail = call("GET", f"/api/localization/runs/{run_id}")
    assert status == 200
    fresh = detail["freshness"]
    print(f"  回查旧记录 #{run_id}：stale={fresh['stale']}")
    for src in fresh["sources"]:
        print(f"    来源 #{src['report_id']} {src['station_code']} "
              f"state={src['report_state']} → 当前生效 #"
              f"{src['current_active_report_id']}（{src['current_active_status']}）"
              f"｜{src['stale_reason']}")
    assert fresh["stale"] is True
    src0 = fresh["sources"][0]
    assert src0["report_id"] == r1["id"] and src0["report_state"] == "superseded"
    assert src0["current_active_report_id"] == new_r1

    status, listing = call("GET", "/api/localization/runs")
    run_row = next(r for r in listing["runs"] if r["id"] == run_id)
    assert run_row["stale"] is True
    print("  历史列表中该记录已带 stale=True 过期标记")

    # 用已停用的旧报告号重新核算 → 409
    status, err = call("POST", "/api/localization/evaluate",
                       {**base_params, "stations": [s1_entry]})
    print(f"  用停用报告 #{r1['id']} 重新核算 → HTTP {status}：{err.get('error')}")
    assert status == 409

    # 用新生效报告号核算仍正常
    s1_entry_new = {**s1_entry, "report_id": new_r1}
    status, res2 = call("POST", "/api/localization/evaluate",
                        {**base_params, "stations": [s1_entry_new]})
    assert status == 200 and res2["feasible"] is True, res2
    print(f"  改用新生效报告 #{new_r1} 核算 → 有解："
          f"{[iv['bracket'] for iv in res2['intervals']]}")

    line("全部影心定位自测通过 ✔")
    conn.close()
    tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
