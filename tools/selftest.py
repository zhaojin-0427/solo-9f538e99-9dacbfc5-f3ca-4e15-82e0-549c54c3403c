"""交付前端到端自测（无需 Flask，纯标准库）。

场景一「缺帧」：完整数据先得阳性；挖掉包含消失点的录像段后重报，
结论降级为待核，并明确指出缺口位置。
场景二「改时」：更正对时点后旧报停用（superseded，物理保留），
auto 模式直接重判换发；manual 模式先生成草稿，人工复核后换发。
同时验证其他站的报告不受影响。

用法：python -I tools/selftest.py
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, web


def good_payload():
    return {
        "predicted_start_utc": "2026-12-08T11:55:00Z",
        "predicted_end_utc": "2026-12-08T12:10:00Z",
        "no_disappearance": False,
        "segments": [
            {
                "name": "主机全程段",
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


def line(title):
    print("\n" + "=" * 64 + f"\n{title}\n" + "=" * 64)


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    conn = db.connect(os.path.join(tmp.name, "selftest.db"))
    db.init_db(conn)

    def call(method, path, body=None):
        status, payload = web.dispatch(conn, method, path, body=body)
        ok = status in (200, 201)
        print(f"  {method} {path} -> {status} {'OK' if ok else payload.get('error')}")
        assert ok, payload
        return payload

    line("场景一 · 缺帧：阳性 → 待核，指出缺口")
    sid = call("POST", "/api/stations",
               {"code": "SX", "name": "自测站",
                "predicted_start_utc": "2026-12-08T11:55:00Z",
                "predicted_end_utc": "2026-12-08T12:10:00Z"})["station_id"]
    first = call("POST", f"/api/stations/{sid}/submissions",
                 {"mode": "auto", "data": good_payload()})
    j1 = first["judgment"]
    print(f"  首次结论: {j1['status']}，消失 {j1['disappearance_utc']}，"
          f"复现 {j1['reappearance_utc']}")
    assert j1["status"] == "positive"

    gapped = good_payload()
    # 挖掉 12:02:30~12:04:00（相机时）一段，消失点 12:03:11 落在其中
    gapped["segments"][0]["valid_intervals"] = [
        {"camera_start": "11:55:30", "camera_end": "12:02:30"},
        {"camera_start": "12:04:00", "camera_end": "12:09:30"},
    ]
    second = call("POST", f"/api/stations/{sid}/submissions",
                  {"mode": "auto", "data": gapped})
    j2 = second["judgment"]
    print(f"  缺帧结论: {j2['status']}")
    for r in j2["reasons"]:
        print(f"    原因: {r}")
    for g in j2["gaps"]:
        print(f"    缺口: {g}")
    assert j2["status"] == "pending" and j2["gaps"]
    old = db.get_report(conn, first["report_id"])
    assert old["report_state"] == "superseded"
    print(f"  旧报 #{old['id']} 已停用但仍在库中（{old['report_state']}）")

    line("场景二 · 改时：更正对时点，auto 直接重判换发")
    fixed = good_payload()
    # 对时偏差由 -60s 改为 -90s，换算结果整体平移
    fixed["segments"][0]["calibrations"][0]["utc"] = "2026-12-08T11:53:30Z"
    fixed["segments"][0]["calibrations"][1]["utc"] = "2026-12-08T12:08:30Z"
    third = call("POST", f"/api/stations/{sid}/submissions",
                 {"mode": "auto", "data": fixed})
    j3 = third["judgment"]
    print(f"  改时结论: {j3['status']}，消失 {j3['disappearance_utc']}，"
          f"复现 {j3['reappearance_utc']}")
    assert j3["status"] == "positive"
    assert j3["disappearance_utc"] == "2026-12-08T12:01:41.000Z"
    assert db.active_report(conn, sid)["id"] == third["report_id"]
    print(f"  新报 #{third['report_id']} 生效，历史报告共 "
          f"{len(db.list_reports(conn, sid))} 份（全部保留）")

    line("场景二（续）· manual：先存草稿，人工复核后换发")
    draft = call("POST", f"/api/stations/{sid}/submissions",
                 {"mode": "manual", "data": fixed})
    assert draft["report_state"] == "draft"
    # 更正后旧报一律停用；manual 模式下复核换发前该站没有生效报告
    assert db.active_report(conn, sid) is None
    print(f"  草稿 #{draft['report_id']} 已存，旧报已停用，等待人工复核")
    issued = call("POST", f"/api/reports/{draft['report_id']}/issue")
    assert issued["report"]["report_state"] == "active"
    print(f"  人工复核通过，草稿 #{draft['report_id']} 换发生效")

    line("隔离性 · 其他站照常报送与查询")
    other = call("POST", "/api/stations", {"code": "SY", "name": "邻站"})
    call("POST", f"/api/stations/{other['station_id']}/submissions",
         {"mode": "auto", "data": good_payload()})
    sx_active = db.active_report(conn, sid)["id"]
    sy_active = db.active_report(conn, other["station_id"])["id"]
    reports = call("GET", "/api/reports")["reports"]
    print(f"  SX 当前生效 #{sx_active}，SY 当前生效 #{sy_active}，"
          f"全量报告 {len(reports)} 份（含作废与草稿）")
    assert sx_active != sy_active
    detail = call("GET", f"/api/stations/{sid}")
    assert len(detail["reports"]) == 4  # 首次阳性、缺帧待核、改时阳性、manual草稿

    line("全部自测通过 ✔")
    conn.close()
    tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
