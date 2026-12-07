"""演示数据：一次掩星事件的三个观测站。

- S1 北岭：对时完整、事件全程录像且落在预测窗内 → 阳性；
- S2 东河：录像中断缺帧，事件标记又落在对时点覆盖外 → 待核；
- S3 高岭：确认未见消失、有效录像覆盖全窗 → 阴性。
"""

from __future__ import annotations

import sqlite3

from . import db
from .judge import judge_station

WINDOW_START = "2026-12-08T11:55:00Z"
WINDOW_END = "2026-12-08T12:10:00Z"

STATIONS = [
    {
        "code": "S1",
        "name": "北岭站",
        "payload": {
            "predicted_start_utc": WINDOW_START,
            "predicted_end_utc": WINDOW_END,
            "no_disappearance": False,
            "segments": [
                {
                    "name": "主机全程段",
                    "calibrations": [
                        {"camera": "11:55:00", "utc": "2026-12-08T11:54:00Z"},
                        {"camera": "12:00:00", "utc": "2026-12-08T11:59:00Z"},
                        {"camera": "12:05:00", "utc": "2026-12-08T12:04:00Z"},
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
        },
    },
    {
        "code": "S2",
        "name": "东河站",
        "payload": {
            "predicted_start_utc": WINDOW_START,
            "predicted_end_utc": WINDOW_END,
            "no_disappearance": False,
            "segments": [
                {
                    "name": "前段（缺帧前）",
                    "calibrations": [
                        {"camera": "11:55:00", "utc": "2026-12-08T11:55:10Z"},
                        {"camera": "12:00:00", "utc": "2026-12-08T12:00:10Z"},
                    ],
                    "valid_intervals": [
                        {"camera_start": "11:55:30", "camera_end": "11:59:50"}
                    ],
                    "marks": [
                        # 落在对时点覆盖之外 → 禁止外推，无法换算
                        {"kind": "disappearance", "camera_time": "12:03:00"}
                    ],
                },
                {
                    "name": "后段（恢复录制）",
                    "calibrations": [
                        {"camera": "12:06:00", "utc": "2026-12-08T12:06:20Z"},
                        {"camera": "12:10:00", "utc": "2026-12-08T12:10:20Z"},
                    ],
                    "valid_intervals": [
                        {"camera_start": "12:06:10", "camera_end": "12:09:50"}
                    ],
                    "marks": [
                        {"kind": "reappearance", "camera_time": "12:07:44"}
                    ],
                },
            ],
        },
    },
    {
        "code": "S3",
        "name": "高岭站",
        "payload": {
            "predicted_start_utc": WINDOW_START,
            "predicted_end_utc": WINDOW_END,
            "no_disappearance": True,
            "segments": [
                {
                    "name": "值守全程段",
                    "calibrations": [
                        {"camera": "11:54:00", "utc": "2026-12-08T11:54:30Z"},
                        {"camera": "12:11:00", "utc": "2026-12-08T12:11:30Z"},
                    ],
                    # 相机比 UTC 慢 30 秒：11:54:30 相机 = 11:55:00 UTC，
                    # 12:10:30 相机 = 12:11:00 UTC，完整包住预测窗
                    "valid_intervals": [
                        {"camera_start": "11:54:30", "camera_end": "12:10:30"}
                    ],
                    "marks": [],
                }
            ],
        },
    },
]


def seed(conn: sqlite3.Connection, *, reset: bool = False) -> dict:
    """写入演示三站并各发一份 auto 报告。已存在的代号默认跳过。"""
    db.init_db(conn)
    if reset:
        conn.executescript(
            "DELETE FROM reports; DELETE FROM submissions; DELETE FROM stations;"
        )
        conn.commit()
    created, skipped = [], []
    for spec in STATIONS:
        existing = conn.execute(
            "SELECT id FROM stations WHERE code = ?", (spec["code"],)
        ).fetchone()
        if existing:
            skipped.append(spec["code"])
            continue
        station_id = db.create_station(
            conn,
            spec["code"],
            spec["name"],
            spec["payload"]["predicted_start_utc"],
            spec["payload"]["predicted_end_utc"],
        )
        judgment = judge_station(spec["payload"]).to_dict()
        submission_id = db.insert_submission(conn, station_id, spec["payload"])
        db.insert_report(conn, station_id, submission_id, judgment, "active")
        conn.commit()
        created.append({"code": spec["code"], "status": judgment["status"]})
    return {"created": created, "skipped": skipped}
