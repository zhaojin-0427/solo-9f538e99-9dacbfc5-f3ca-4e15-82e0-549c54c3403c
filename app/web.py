"""框架无关的 HTTP 路由与处理器。

处理器只依赖一个 :class:`Context`，返回 ``(状态码, payload)``。
Flask（生产/演示）和 wsgiref（本机无 Flask 时的冒烟服务）各自做薄适配，
保证业务路由在两种容器下行为一致。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

from . import db
from . import localize
from .judge import judge_station


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Context:
    conn: sqlite3.Connection
    method: str
    path: str
    query: dict = field(default_factory=dict)
    body: object = None


# ---------------------------------------------------------------- 辅助

def _require_dict(body, name="请求体") -> dict:
    if not isinstance(body, dict):
        raise HttpError(400, f"{name}必须是 JSON 对象")
    return body


def _station_or_404(conn: sqlite3.Connection, station_id: int):
    row = db.get_station(conn, station_id)
    if row is None:
        raise HttpError(404, f"站点 {station_id} 不存在")
    return row


def _station_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    active = db.active_report(conn, row["id"])
    latest = db.latest_submission(conn, row["id"])
    return {
        "id": row["id"],
        "code": row["code"],
        "name": row["name"],
        "predicted_start_utc": row["predicted_start_utc"],
        "predicted_end_utc": row["predicted_end_utc"],
        "latest_submission_id": latest["id"] if latest else None,
        "active_report": db.report_to_dict(active) if active else None,
    }


# ---------------------------------------------------------------- 处理器

def health(ctx: Context):
    return 200, {"status": "ok"}


def list_stations(ctx: Context):
    rows = db.list_stations(ctx.conn)
    return 200, {"stations": [_station_summary(ctx.conn, r) for r in rows]}


def station_detail(ctx: Context, station_id: int):
    row = _station_or_404(ctx.conn, station_id)
    latest = db.latest_submission(ctx.conn, station_id)
    return 200, {
        "station": _station_summary(ctx.conn, row),
        "latest_submission": (
            {
                "id": latest["id"],
                "created_at": latest["created_at"],
                "payload": json.loads(latest["payload_json"]),
            }
            if latest
            else None
        ),
        "reports": [db.report_to_dict(r) for r in db.list_reports(ctx.conn, station_id)],
    }


def create_station(ctx: Context):
    body = _require_dict(ctx.body)
    code = str(body.get("code", "")).strip()
    name = str(body.get("name", "")).strip()
    if not code or not name:
        raise HttpError(400, "code 与 name 均不能为空")
    try:
        station_id = db.create_station(
            ctx.conn,
            code,
            name,
            body.get("predicted_start_utc") or None,
            body.get("predicted_end_utc") or None,
        )
    except sqlite3.IntegrityError as exc:
        raise HttpError(409, f"站点代号 {code} 已存在") from exc
    return 201, {"station_id": station_id}


def submit(ctx: Context, station_id: int):
    _station_or_404(ctx.conn, station_id)
    body = _require_dict(ctx.body)
    mode = body.get("mode", "auto")
    if mode not in ("auto", "manual"):
        raise HttpError(400, "mode 只能是 auto（直接重判换发）或 manual（转人工复核）")
    payload = body.get("data")
    if not isinstance(payload, dict):
        raise HttpError(400, "缺少 data 对象（段、对时点、标记等上报内容）")
    segments = payload.get("segments")
    if not isinstance(segments, list):
        raise HttpError(400, "data.segments 必须是数组")

    # 预测窗同步到站点主档
    db.update_station_window(
        ctx.conn,
        station_id,
        payload.get("predicted_start_utc") or None,
        payload.get("predicted_end_utc") or None,
    )

    judgment = judge_station(payload).to_dict()

    try:
        submission_id = db.insert_submission(ctx.conn, station_id, payload)
        superseded = db.supersede_active_reports(
            ctx.conn,
            station_id,
            reason="更正对时点/重新上报，旧报停用",
            new_submission_id=submission_id,
        )
        report_state = "active" if mode == "auto" else "draft"
        report_id = db.insert_report(
            ctx.conn, station_id, submission_id, judgment, report_state
        )
        ctx.conn.commit()
    except Exception:
        ctx.conn.rollback()
        raise

    return 201, {
        "report_id": report_id,
        "submission_id": submission_id,
        "superseded_count": superseded,
        "report_state": report_state,
        "judgment": judgment,
        "report": db.report_to_dict(db.get_report(ctx.conn, report_id)),
    }


def seed_demo(ctx: Context):
    from .seed import seed

    body = ctx.body if isinstance(ctx.body, dict) else {}
    result = seed(ctx.conn, reset=bool(body.get("reset")))
    return 201, result


def list_reports(ctx: Context):
    station_id = ctx.query.get("station_id")
    if station_id is not None:
        try:
            station_id = int(station_id)
        except ValueError as exc:
            raise HttpError(400, "station_id 必须是整数") from exc
        _station_or_404(ctx.conn, station_id)
    rows = db.list_reports(ctx.conn, station_id)
    return 200, {"reports": [db.report_to_dict(r) for r in rows]}


def report_detail(ctx: Context, report_id: int):
    row = db.get_report(ctx.conn, report_id)
    if row is None:
        raise HttpError(404, f"报告 {report_id} 不存在")
    return 200, {"report": db.report_to_dict(row)}


def issue_draft(ctx: Context, report_id: int):
    row = db.get_report(ctx.conn, report_id)
    if row is None:
        raise HttpError(404, f"报告 {report_id} 不存在")
    if row["report_state"] != "draft":
        raise HttpError(
            409, f"报告当前状态为 {row['report_state']}，只有待人工复核的草稿可换发"
        )
    updated = db.activate_draft(ctx.conn, report_id)
    return 200, {"report": db.report_to_dict(updated)}


# ---------------------------------------------------------------- 影心横向定位

def localization_evaluate(ctx: Context):
    """试算：只核算不留存。"""
    body = _require_dict(ctx.body, "核算请求体")
    try:
        result = localize.evaluate(ctx.conn, body)
    except localize.LocalizeError as exc:
        raise HttpError(exc.status, exc.message) from exc
    return 200, result


def localization_create_run(ctx: Context):
    """核算并把请求/结果/来源报告号留存为一条回查记录。"""
    body = _require_dict(ctx.body, "核算请求体")
    try:
        result = localize.evaluate(ctx.conn, body)
        source_ids = [
            int(item["report_id"])
            for item in body.get("stations", [])
            if isinstance(item, dict) and item.get("report_id") is not None
        ]
        run_id = db.insert_localization_run(ctx.conn, body, result, source_ids)
        ctx.conn.commit()
    except localize.LocalizeError as exc:
        ctx.conn.rollback()
        raise HttpError(exc.status, exc.message) from exc
    except Exception:
        ctx.conn.rollback()
        raise
    return 201, {"run_id": run_id, "result": result}


def localization_list_runs(ctx: Context):
    runs = []
    for row in db.list_localization_runs(ctx.conn):
        data = db.localization_run_to_dict(row)
        freshness = localize.freshness(ctx.conn, data["source_report_ids"])
        data["stale"] = freshness["stale"]
        runs.append(data)
    return 200, {"runs": runs}


def localization_run_detail(ctx: Context, run_id: int):
    row = db.get_localization_run(ctx.conn, run_id)
    if row is None:
        raise HttpError(404, f"核算记录 {run_id} 不存在")
    data = db.localization_run_to_dict(row)
    freshness = localize.freshness(ctx.conn, data["source_report_ids"])
    return 200, {"run": data, "freshness": freshness}


# ---------------------------------------------------------------- 路由表

# (method, path 模板, handler, 参数名列表)
ROUTES = [
    ("GET", "/api/health", health, []),
    ("GET", "/api/stations", list_stations, []),
    ("POST", "/api/stations", create_station, []),
    ("POST", "/api/seed", seed_demo, []),
    ("GET", "/api/stations/<station_id>", station_detail, ["station_id"]),
    ("POST", "/api/stations/<station_id>/submissions", submit, ["station_id"]),
    ("GET", "/api/reports", list_reports, []),
    ("GET", "/api/reports/<report_id>", report_detail, ["report_id"]),
    ("POST", "/api/reports/<report_id>/issue", issue_draft, ["report_id"]),
    ("POST", "/api/localization/evaluate", localization_evaluate, []),
    ("POST", "/api/localization/runs", localization_create_run, []),
    ("GET", "/api/localization/runs", localization_list_runs, []),
    ("GET", "/api/localization/runs/<run_id>", localization_run_detail, ["run_id"]),
]


def _match(method: str, path: str):
    for m, template, handler, param_names in ROUTES:
        if m != method:
            continue
        t_parts = [p for p in template.strip("/").split("/") if p]
        p_parts = [p for p in path.strip("/").split("/") if p]
        if len(t_parts) != len(p_parts):
            continue
        params: dict = {}
        matched = True
        for tp, pp in zip(t_parts, p_parts):
            if tp.startswith("<") and tp.endswith(">"):
                name = tp[1:-1]
                if name in ("station_id", "report_id", "run_id"):
                    try:
                        params[name] = int(pp)
                    except ValueError:
                        matched = False
                        break
                else:
                    params[name] = pp
            elif tp != pp:
                matched = False
                break
        if matched:
            return handler, params
    return None, None


def dispatch(
    conn: sqlite3.Connection,
    method: str,
    path: str,
    query: dict | None = None,
    body: object = None,
):
    """统一入口，返回 (status, payload_dict)。"""
    handler, params = _match(method, path)
    if handler is None:
        return 404, {"error": f"无此路由: {method} {path}"}
    ctx = Context(conn=conn, method=method, path=path, query=query or {}, body=body)
    try:
        return handler(ctx, **params)
    except HttpError as exc:
        return exc.status, {"error": exc.message}
