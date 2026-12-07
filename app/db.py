"""SQLite 持久层。

关键留痕规则：
- 报告只新增、不删除、不原地改写。重新提交时把该站当前生效报告标记为
  ``superseded``（记录作废原因与新提交 id），新结论另起一行；
- 段、对时点、标记随提交整体快照保存（JSON），保证旧报告能还原当时依据。
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

from .timeutils import format_utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    predicted_start_utc TEXT,
    predicted_end_utc TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id INTEGER NOT NULL REFERENCES stations(id),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id INTEGER NOT NULL REFERENCES stations(id),
    submission_id INTEGER NOT NULL REFERENCES submissions(id),
    status TEXT NOT NULL CHECK (status IN ('positive', 'negative', 'pending')),
    disappearance_utc TEXT,
    reappearance_utc TEXT,
    reasons_json TEXT NOT NULL,
    gaps_json TEXT NOT NULL,
    report_state TEXT NOT NULL
        CHECK (report_state IN ('active', 'superseded', 'draft')),
    supersede_reason TEXT,
    created_at TEXT NOT NULL,
    superseded_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_reports_station ON reports(station_id);
CREATE INDEX IF NOT EXISTS idx_submissions_station ON submissions(station_id);

CREATE TABLE IF NOT EXISTS localization_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    source_report_ids_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_localization_runs_created
    ON localization_runs(created_at);
"""


def default_db_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.environ.get(
        "OCCULT_DB_PATH", os.path.join(os.path.dirname(here), "data", "occult.db")
    )


def connect(db_path: str | None = None, *, check_same_thread: bool = True) -> sqlite3.Connection:
    path = db_path or default_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _now() -> str:
    return format_utc(datetime.now(timezone.utc))


def create_station(
    conn: sqlite3.Connection,
    code: str,
    name: str,
    predicted_start_utc: str | None = None,
    predicted_end_utc: str | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO stations(code, name, predicted_start_utc, predicted_end_utc, "
        "created_at) VALUES (?, ?, ?, ?, ?)",
        (code, name, predicted_start_utc, predicted_end_utc, _now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def update_station_window(
    conn: sqlite3.Connection,
    station_id: int,
    predicted_start_utc: str | None,
    predicted_end_utc: str | None,
) -> None:
    conn.execute(
        "UPDATE stations SET predicted_start_utc = ?, predicted_end_utc = ? WHERE id = ?",
        (predicted_start_utc, predicted_end_utc, station_id),
    )
    conn.commit()


def get_station(conn: sqlite3.Connection, station_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()


def list_stations(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM stations ORDER BY code"))


def latest_submission(conn: sqlite3.Connection, station_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM submissions WHERE station_id = ? ORDER BY id DESC LIMIT 1",
        (station_id,),
    ).fetchone()


def get_submission(conn: sqlite3.Connection, submission_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM submissions WHERE id = ?", (submission_id,)
    ).fetchone()


def insert_submission(conn: sqlite3.Connection, station_id: int, payload: dict) -> int:
    cur = conn.execute(
        "INSERT INTO submissions(station_id, payload_json, created_at) VALUES (?, ?, ?)",
        (station_id, json.dumps(payload, ensure_ascii=False, sort_keys=True), _now()),
    )
    return int(cur.lastrowid)


def supersede_active_reports(
    conn: sqlite3.Connection, station_id: int, reason: str, new_submission_id: int
) -> int:
    """作废该站所有 active/draft 报告，返回作废条数。"""
    cur = conn.execute(
        "UPDATE reports SET report_state = 'superseded', supersede_reason = ?, "
        "superseded_at = ? WHERE station_id = ? AND report_state IN ('active', 'draft')",
        (
            f"{reason}（新提交 #{new_submission_id}）",
            _now(),
            station_id,
        ),
    )
    return cur.rowcount


def insert_report(
    conn: sqlite3.Connection,
    station_id: int,
    submission_id: int,
    judgment: dict,
    state: str,
) -> int:
    cur = conn.execute(
        "INSERT INTO reports(station_id, submission_id, status, disappearance_utc, "
        "reappearance_utc, reasons_json, gaps_json, report_state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            station_id,
            submission_id,
            judgment["status"],
            judgment.get("disappearance_utc"),
            judgment.get("reappearance_utc"),
            json.dumps(judgment["reasons"], ensure_ascii=False),
            json.dumps(judgment["gaps"], ensure_ascii=False),
            state,
            _now(),
        ),
    )
    return int(cur.lastrowid)


def list_reports(conn: sqlite3.Connection, station_id: int | None = None) -> list[sqlite3.Row]:
    if station_id is None:
        rows = conn.execute(
            "SELECT r.*, s.code AS station_code, s.name AS station_name "
            "FROM reports r JOIN stations s ON s.id = r.station_id "
            "ORDER BY r.id DESC"
        )
    else:
        rows = conn.execute(
            "SELECT r.*, s.code AS station_code, s.name AS station_name "
            "FROM reports r JOIN stations s ON s.id = r.station_id "
            "WHERE r.station_id = ? ORDER BY r.id DESC",
            (station_id,),
        )
    return list(rows)


def get_report(conn: sqlite3.Connection, report_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT r.*, s.code AS station_code, s.name AS station_name "
        "FROM reports r JOIN stations s ON s.id = r.station_id WHERE r.id = ?",
        (report_id,),
    ).fetchone()


def activate_draft(conn: sqlite3.Connection, report_id: int) -> sqlite3.Row | None:
    """人工复核通过：把 draft 报告转为 active。"""
    row = get_report(conn, report_id)
    if row is None or row["report_state"] != "draft":
        return row
    conn.execute(
        "UPDATE reports SET report_state = 'active' WHERE id = ?", (report_id,)
    )
    conn.commit()
    return get_report(conn, report_id)


def active_report(conn: sqlite3.Connection, station_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT r.*, s.code AS station_code, s.name AS station_name "
        "FROM reports r JOIN stations s ON s.id = r.station_id "
        "WHERE r.station_id = ? AND r.report_state = 'active' "
        "ORDER BY r.id DESC LIMIT 1",
        (station_id,),
    ).fetchone()


def report_to_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "station_id": row["station_id"],
        "station_code": row["station_code"],
        "station_name": row["station_name"],
        "submission_id": row["submission_id"],
        "status": row["status"],
        "disappearance_utc": row["disappearance_utc"],
        "reappearance_utc": row["reappearance_utc"],
        "reasons": json.loads(row["reasons_json"]),
        "gaps": json.loads(row["gaps_json"]),
        "report_state": row["report_state"],
        "supersede_reason": row["supersede_reason"],
        "created_at": row["created_at"],
        "superseded_at": row["superseded_at"],
    }


# ---------------------------------------------------------------- 影心定位核算留痕

def insert_localization_run(
    conn: sqlite3.Connection,
    request: dict,
    result: dict,
    source_report_ids: list[int],
) -> int:
    """保存一次影心横向定位核算（请求输入 + 结果快照 + 来源报告号顺序）。"""
    cur = conn.execute(
        "INSERT INTO localization_runs(created_at, request_json, result_json, "
        "source_report_ids_json) VALUES (?, ?, ?, ?)",
        (
            _now(),
            json.dumps(request, ensure_ascii=False, sort_keys=True),
            json.dumps(result, ensure_ascii=False, sort_keys=True),
            json.dumps(source_report_ids),
        ),
    )
    return int(cur.lastrowid)


def list_localization_runs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute("SELECT * FROM localization_runs ORDER BY id DESC")
    )


def get_localization_run(
    conn: sqlite3.Connection, run_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM localization_runs WHERE id = ?", (run_id,)
    ).fetchone()


def localization_run_to_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "request": json.loads(row["request_json"]),
        "result": json.loads(row["result_json"]),
        "source_report_ids": json.loads(row["source_report_ids_json"]),
    }
