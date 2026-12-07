"""Flask 适配层（容器内运行的正式入口）。

路由表、判定、持久化全部在框架无关模块里；这里只负责请求/响应转换，
并托管 ``static`` 目录下的单页界面。
"""

from __future__ import annotations

import json
import os

from flask import Flask, jsonify, request, send_from_directory

from . import db, web

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def create_app(db_path: str | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    conn = db.connect(db_path)
    db.init_db(conn)
    app.config["OCCULT_CONN"] = conn

    @app.teardown_appcontext
    def _close(_exc):
        # 连接随进程复用，关闭由进程退出处理；这里不逐请求关闭
        return None

    def _invoke(method: str, rule: str, **path_params):
        path = rule
        for key, value in path_params.items():
            path = path.replace(f"<{key}>", str(value))
        body = request.get_json(silent=True)
        status, payload = web.dispatch(
            conn, method, path, query=request.args.to_dict(), body=body
        )
        return jsonify(payload), status

    @app.get("/api/health")
    def health():
        return _invoke("GET", "/api/health")

    @app.get("/api/stations")
    def stations_list():
        return _invoke("GET", "/api/stations")

    @app.post("/api/stations")
    def stations_create():
        return _invoke("POST", "/api/stations")

    @app.post("/api/seed")
    def seed_demo():
        return _invoke("POST", "/api/seed")

    @app.get("/api/stations/<int:station_id>")
    def station_detail(station_id: int):
        return _invoke("GET", "/api/stations/<station_id>", station_id=station_id)

    @app.post("/api/stations/<int:station_id>/submissions")
    def station_submit(station_id: int):
        return _invoke(
            "POST", "/api/stations/<station_id>/submissions", station_id=station_id
        )

    @app.get("/api/reports")
    def reports_list():
        return _invoke("GET", "/api/reports")

    @app.get("/api/reports/<int:report_id>")
    def report_detail(report_id: int):
        return _invoke("GET", "/api/reports/<report_id>", report_id=report_id)

    @app.post("/api/reports/<int:report_id>/issue")
    def report_issue(report_id: int):
        return _invoke(
            "POST", "/api/reports/<report_id>/issue", report_id=report_id
        )

    @app.post("/api/localization/evaluate")
    def localization_evaluate():
        return _invoke("POST", "/api/localization/evaluate")

    @app.post("/api/localization/runs")
    def localization_runs_create():
        return _invoke("POST", "/api/localization/runs")

    @app.get("/api/localization/runs")
    def localization_runs_list():
        return _invoke("GET", "/api/localization/runs")

    @app.get("/api/localization/runs/<int:run_id>")
    def localization_run_detail(run_id: int):
        return _invoke(
            "GET", "/api/localization/runs/<run_id>", run_id=run_id
        )

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/static/<path:filename>")
    def static_files(filename: str):
        return send_from_directory(STATIC_DIR, filename)

    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    create_app().run(host="0.0.0.0", port=port)
