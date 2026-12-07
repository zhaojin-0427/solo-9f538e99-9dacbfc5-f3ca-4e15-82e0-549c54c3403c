# 单次掩星 · 多站复核台（Flask + SQLite 演示）

一次掩星事件、多个观测站的复核与汇总页面。各站录入预测 UTC 时窗、按连续
录制段填写对时点、有效录像区间与星光消失/复现标记，也可声明未见消失；
系统按统一规则自动判定阳性 / 阴性 / 待核，全部报告（含作废原报）留存在
SQLite。

## 业务规则

1. **相机时刻只在同段相邻对时点之间线性换算**。每个连续录制段独立维护一组
   对时点（相机挂钟 ↔ UTC），换算严格内插，落在对时点覆盖范围之外一律拒绝，
   不做外推；不允许跨段借用对时。
2. **阳性报告**：消失、复现标记都能换算为 UTC，消失→复现全程有有效录像
   覆盖，且整个 `[消失, 复现]` 区间落在预测窗内。报告写明两个 UTC 时刻。
3. **阴性报告**：明确确认未见星光消失，且有效录像换算后的 UTC 区间完整
   覆盖预测窗。
4. **待核**：证据不足时不给结论，逐条列出原因，并对录像缺口给出具体 UTC
   区间与时长（缺帧、对时覆盖不到、越窗、缺标记、缺预测窗等）。
5. **更正对时点**：重新提交即停用该站当前报告（标记 `superseded`，记录
   作废原因与新提交号），新结论另起一行，原报物理保留、可追溯。
   - `mode=auto`：直接重判换发为生效报告；
   - `mode=manual`：新报先存 `draft`，人工复核通过后调用换发接口生效。
6. **站间隔离**：作废只影响本站，其他站照常报送、查询。
7. 相机挂钟支持 `HH:MM:SS` 钟面写法（日期取本段首个对时点的 UTC 日期，
   自动处理跨午夜回绕）与完整无时区日期时间；UTC 必须带 `Z` 或 `+00:00`。

## 目录

```
app/
  timeutils.py      UTC/相机时钟解析、SegmentClock 线性内插（禁外推）
  judge.py          单站判定：阳性/阴性/待核、缺口计算、跨午夜归一化
  db.py             SQLite 表结构与留痕（报告只新增/作废，不删除不改写）
  web.py            框架无关路由与处理器（Flask 与冒烟服务共用）
  flask_app.py      Flask 薄适配层 + 静态页托管（容器正式入口）
  seed.py           演示三站：阳性 S1、待核 S2（缺帧+越对时范围）、阴性 S3
  static/index.html 单页界面（原生 JS，无外部依赖，离线可用）
tools/
  smoke_server.py   纯标准库 wsgiref 服务，无 Flask 环境复用同一套路由
  seed_cli.py       命令行灌演示数据
  selftest.py       端到端自测：缺帧降级、改时停用换发、站间隔离
tests/              45 个 unittest 用例（仅标准库）
run_tests.py        隔离模式测试入口
Dockerfile / docker-compose.yml / requirements.txt
```

## Docker Compose 启动（演示）

```bash
docker compose up --build
# 打开 http://localhost:8000
```

容器启动时自动建表并灌入演示三站（已存在则跳过），数据存于命名卷
`occult-data` 内的 `/data/occult.db`。想重灌干净数据：

```bash
docker compose down -v && docker compose up --build
```

## 无 Docker / 无网络环境下的本机运行

业务与持久层只用 Python 标准库。本机未安装 Flask 时可用 wsgiref 冒烟服务
跑通同一套 HTTP 路由与同一前端页面：

```bash
python -I tools/smoke_server.py 8000 /tmp/occult.db
python -I tools/seed_cli.py /tmp/occult.db        # 另开终端灌演示数据
# 打开 http://localhost:8000
```

装了 Flask 的环境也可直接：`pip install -r requirements.txt`
后 `python -m app.flask_app`。

## 测试与自测

```bash
python -I run_tests.py        # 45 个单元/路由/HTTP 冒烟用例
python -I tools/selftest.py   # 端到端：缺帧、改时、manual 复核、站间隔离
```

## HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET  | `/api/health` | 健康检查 |
| GET/POST | `/api/stations` | 站点列表（含生效报告摘要）/ 新建站点 |
| GET  | `/api/stations/<id>` | 站点详情、最近一次上报快照、全部报告留痕 |
| POST | `/api/stations/<id>/submissions` | 上报并判定，body：`{"mode":"auto|manual","data":{...}}` |
| GET  | `/api/reports?station_id=` | 全量/单站报告（含作废、草稿） |
| GET  | `/api/reports/<id>` | 单份报告 |
| POST | `/api/reports/<id>/issue` | 人工复核通过，草稿换发生效 |
| POST | `/api/seed` | 灌演示三站 |

## 已实现

- 同段相邻对时点线性换算、禁外推、对时点单调性/重复校验，跨午夜钟面归一化；
- 阳性（全程录像+窗内，双 UTC 时刻）、阴性（未见消失+全窗覆盖）、待核
  （带原因与精确缺口区间）三类判定；
- 多录制段各自独立对时、UTC 区间合并求缺口；
- SQLite 原报留存：重新上报只作废旧报并新增，提交 payload 整体快照；
- auto 直接换发 / manual 草稿人工复核两条更正路径；
- 站间隔离、全量报告查询、作废原因留痕；
- 单页前端（站点看板、分段录入、报告留痕、草稿换发按钮）；
- Docker Compose（gunicorn + Flask）与无 Flask 标准库冒烟双入口。

## 已验证

- `python -I run_tests.py`：**45/45 通过**（时间换算、判定矩阵、SQLite
  留痕、路由校验、wsgiref 真实 socket HTTP 冒烟）；
- `python -I tools/selftest.py`：缺帧使阳性降级待核并报出 49 秒缺口；
  改对时点后旧报 `superseded`、auto 新报直接生效、manual 草稿复核后
  换发；邻站报告不受影响；历史报告全部可查；
- 冒烟服务实跑：seed 三站结论为 positive / pending / negative，首页与
  API 经 HTTP 调用全部正常。

## 待补 / 已知限制

- 交付环境无 Docker 守护进程且无网络，`docker compose up --build` 未在
  本机实际构建；Dockerfile/compose 已按常规 gunicorn 用法编写，需在有
  Docker 的环境做一次构建确认。
- 无认证鉴权与多用户写冲突控制，定位为单事件演示；多汇总员并发写同一站
  时仅靠每次重新判定保证最终一致，未加行锁/乐观锁。
- 时间输入为文本框，未做前端日期控件与输入提示增强；错误信息以后端
  返回为准。
- 预测窗按单次掩星固定，未建模多事件/多目标星。
