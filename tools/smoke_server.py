"""纯标准库 wsgiref 冒烟服务。

本机开发环境没有网络、无法安装 Flask 时，用它复用同一套路由表跑通
HTTP 全链路；容器演示仍使用 gunicorn + Flask。

用法：python -m tools.smoke_server [port] [db_path]
"""

from __future__ import annotations

import json
import os
import sys
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, web

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "static")
STATIC_DIR = os.path.abspath(STATIC_DIR)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


def _send_json(start_response, status: int, payload: dict):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    start_response(
        f"{status} {_reason(status)}",
        [("Content-Type", "application/json; charset=utf-8"),
         ("Content-Length", str(len(data)))],
    )
    return [data]


def _reason(status: int) -> str:
    return {200: "OK", 201: "Created", 400: "Bad Request", 404: "Not Found",
            409: "Conflict", 500: "Internal Server Error"}.get(status, "OK")


def _send_static(start_response, path: str):
    rel = "index.html" if path in ("", "/") else path.lstrip("/")
    if rel.startswith("static/"):
        rel = rel[len("static/"):]
    full = os.path.normpath(os.path.join(STATIC_DIR, rel))
    if not full.startswith(STATIC_DIR + os.sep) or not os.path.isfile(full):
        return _send_json(start_response, 404, {"error": "静态资源不存在"})
    with open(full, "rb") as fh:
        data = fh.read()
    ext = os.path.splitext(full)[1]
    start_response(
        "200 OK",
        [("Content-Type", CONTENT_TYPES.get(ext, "application/octet-stream")),
         ("Content-Length", str(len(data)))],
    )
    return [data]


def make_application(conn):
    def application(environ, start_response):
        method = environ["REQUEST_METHOD"]
        path = environ["PATH_INFO"]
        if method == "GET" and (path == "/" or path.startswith("/static/")):
            return _send_static(start_response, path)

        query = {k: v[0] for k, v in parse_qs(environ.get("QUERY_STRING", "")).items()}
        body = None
        if method in ("POST", "PUT", "PATCH"):
            length = int(environ.get("CONTENT_LENGTH") or 0)
            raw = environ["wsgi.input"].read(length) if length else b""
            if raw:
                try:
                    body = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError as exc:
                    return _send_json(start_response, 400, {"error": f"JSON 解析失败: {exc}"})
        try:
            status, payload = web.dispatch(conn, method, path, query=query, body=body)
        except Exception as exc:  # pragma: no cover - 兜底
            status, payload = 500, {"error": f"服务器内部错误: {exc}"}
        return _send_json(start_response, status, payload)

    return application


def main(argv: list[str]) -> int:
    port = int(argv[1]) if len(argv) > 1 else 8000
    db_path = argv[2] if len(argv) > 2 else None
    # wsgiref 在独立线程处理请求，需要放开同线程限制；演示场景单进程写
    conn = db.connect(db_path, check_same_thread=False)
    db.init_db(conn)
    httpd = make_server("0.0.0.0", port, make_application(conn))
    print(f"smoke server on http://0.0.0.0:{port} (db={conn.execute('PRAGMA database_list').fetchone()[2]})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
