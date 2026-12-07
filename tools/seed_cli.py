"""命令行写入演示数据。

用法：
  python tools/seed.py            # 跳过已存在代号
  python tools/seed.py --reset    # 清空后重灌
  python tools/seed.py /path/to/demo.db
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db
from app.seed import seed


def main(argv: list[str]) -> int:
    reset = "--reset" in argv
    db_path = next((a for a in argv[1:] if not a.startswith("--")), None)
    conn = db.connect(db_path)
    result = seed(conn, reset=reset)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
