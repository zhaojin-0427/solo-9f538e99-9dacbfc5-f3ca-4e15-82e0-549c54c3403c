"""影心横向定位核算（圆影匀速直行模型，纯标准库）。

几何与约束（严格按任务书的字面规则）：

- 圆影半径 ``R``（公里），影心沿直线以速度 ``v``（公里/秒）匀速运动；
- 每个入选站填写横向坐标 ``x_i``（公里，与影心轨迹横向轴同一原点、
  带符号）与影心经过本站横截面的 UTC 时刻 ``t_i``；
- 设影心轨迹的横向坐标（本次待求量）为 ``c``，则站 i 与影心在时刻 t
  的距离平方为::

      d_i(t)^2 = v^2 (t - t_i)^2 + (x_i - c)^2

  站 i 处于圆影内的时间区间为::

      O_i(c) = [t_i - q_i(c), t_i + q_i(c)],
      q_i(c) = sqrt(max(0, R^2 - (c - x_i)^2)) / v

  ``|c-x_i| <= R`` 时存在非退化弦；``q=0`` 对应圆边相切的零时长接触。

阳性站（来源必须是核算时点的生效阳性报告，报告值消失 D、复现 U）：
建模消失/复现时刻 ``t_i - q``、``t_i + q`` 各自落在报告值 ±τ 容差内::

      |t_i - q - D| <= τ,  |t_i + q - U| <= τ

等价于 ``q ∈ [L, H]``::

      L = max(0, t_i-D-τ, U-t_i-τ)
      H = min(t_i-D+τ, U-t_i+τ)

再与几何上限 ``q <= R/v`` 相交，得到该站对 ``c`` 的若干**闭**区间
（容差界与圆边均按包含处理）。

阴性站（来源为生效阴性报告，取其**原提交**预测窗 ``[W_s, W_e]``）：
只排除 ``O_j(c)`` 与预测窗存在**正时长**交叠的 ``c``。正时长条件为::

      q_j(c) > Q,  Q = max(0, W_s - t_j, t_j - W_e)

当 ``Q < R/v`` 时，被排除的是**开区间**
``(x_j - rho, x_j + rho)``，``rho = sqrt(R^2 - (vQ)^2)``；
两个边界处交叠时长为 0，按规则不排除（边界点仍可行）。

所有约束求交后，用「临界坐标扫描 + 区间格/临界点逐一直判」枚举全部
可行 ``c``：端点是否包含由该点是否满足全部约束如实决定，因此输出可
区分 ``[ ] ( )`` 开闭端，退化到单一坐标时保留为单点 ``{p}``。

无解时给出两类足以复现冲突的站组：按勾选顺序算到首次无解的前缀，以及
删除式极小冲突核（移去其中任一站即有解）。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import db
from .timeutils import TimeParseError, format_utc, parse_utc
from .judge import NEGATIVE, POSITIVE

# 数值判定容差：时间 1e-5 秒（远小于报告毫秒精度与秒级容差），
# 坐标去重 1e-7 公里（= 1 微米），避免同一数学边界的浮点抖动。
TIME_EPS_S = 1e-5
COORD_EPS_KM = 1e-7

_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class LocalizeError(ValueError):
    """核算输入/来源不满足要求；``status`` 为建议的 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- 时间/数值

def utc_to_seconds(dt: datetime) -> float:
    """带时区 datetime → 自 Unix 纪元的秒（由整数微秒构造，避免大 float 丢精度）。"""
    delta = dt.astimezone(timezone.utc) - _UTC_EPOCH
    micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    return micros / 1_000_000.0


def to_float(value, field: str, *, positive: bool = False, nonneg: bool = False) -> float:
    """把 JSON 数字或数字字符串解析为有限 float。"""
    if isinstance(value, bool):
        raise LocalizeError(f"{field} 必须是数字，不能是布尔值")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise LocalizeError(f"{field} 不能为空")
        try:
            number = float(text)
        except ValueError as exc:
            raise LocalizeError(f"{field} 必须是数字（公里/公里每秒/秒），收到 {value!r}") from exc
    else:
        raise LocalizeError(f"{field} 必须是数字")
    if not math.isfinite(number):
        raise LocalizeError(f"{field} 必须是有限数字")
    if positive and number <= 0:
        raise LocalizeError(f"{field} 必须大于 0")
    if nonneg and number < 0:
        raise LocalizeError(f"{field} 不能为负数")
    return number


def fmt_num(value: float, digits: int = 6) -> str:
    """端点数字的展示写法：固定至多 6 位小数并去掉尾随零。"""
    if value is None:
        return ""
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    if text in ("-0", ""):
        return "0"
    return text


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class Params:
    radius_km: float
    speed_km_s: float
    tolerance_s: float

    def to_dict(self) -> dict:
        return {
            "radius_km": self.radius_km,
            "speed_km_s": self.speed_km_s,
            "tolerance_s": self.tolerance_s,
        }


@dataclass
class ResolvedStation:
    """一个入选站：表单几何输入 + 核算时点生效报告及其原提交中的依据。"""

    order: int
    report_id: int
    station_id: int
    code: str
    name: str
    status: str
    x_km: float
    center_t: float          # t_i，相对 Unix 纪元秒
    center_utc_text: str
    submission_id: int | None = None
    # 阳性报告值
    disappear_t: float | None = None
    reappear_t: float | None = None
    disappear_utc: str | None = None
    reappear_utc: str | None = None
    # 阴性报告原提交预测窗
    window_start_t: float | None = None
    window_end_t: float | None = None
    predicted_start_utc: str | None = None
    predicted_end_utc: str | None = None


@dataclass
class FeasibleInterval:
    lo: float
    hi: float
    lo_open: bool = False
    hi_open: bool = False

    @property
    def is_point(self) -> bool:
        return self.lo == self.hi and not self.lo_open and not self.hi_open

    def bracket_text(self) -> str:
        if self.is_point:
            return "{" + fmt_num(self.lo) + "}"
        left = "(" if self.lo_open else "["
        right = ")" if self.hi_open else "]"
        return f"{left}{fmt_num(self.lo)}, {fmt_num(self.hi)}{right}"

    def to_dict(self) -> dict:
        return {
            "lo": self.lo,
            "hi": self.hi,
            "lo_open": self.lo_open,
            "hi_open": self.hi_open,
            "kind": "point" if self.is_point else "interval",
            "bracket": self.bracket_text(),
            "lo_text": fmt_num(self.lo),
            "hi_text": fmt_num(self.hi),
        }


@dataclass
class SolveOutcome:
    intervals: list[FeasibleInterval] = field(default_factory=list)
    station_results: list[dict] = field(default_factory=list)
    unbounded: bool = False  # 没有阳性约束时可行域为无界（仅阴性切洞）

    @property
    def feasible(self) -> bool:
        return self.unbounded or bool(self.intervals)


# ---------------------------------------------------------------- 输入解析

def parse_params(body: dict) -> Params:
    return Params(
        radius_km=to_float(body.get("radius_km"), "影半径 radius_km", positive=True),
        speed_km_s=to_float(body.get("speed_km_s"), "沿轨速度 speed_km_s", positive=True),
        tolerance_s=to_float(body.get("tolerance_s"), "时刻容差 tolerance_s", nonneg=True),
    )


def _parse_utc_field(text, label: str) -> datetime:
    if not isinstance(text, str) or not text.strip():
        raise LocalizeError(f"{label} 必须是带 Z 或 +00:00 的 UTC 时间字符串")
    try:
        return parse_utc(text)
    except TimeParseError as exc:
        raise LocalizeError(f"{label} 解析失败：{exc}") from exc


def resolve_stations(conn, entries) -> list[ResolvedStation]:
    """把请求里的报告号 + 各站几何输入解析为带报告依据的站列表。

    报告必须在核算时点为 ``active``，结论只能是 positive/negative；
    阴性站的预测窗取自其报告 ``submission_id`` 指向的**原提交**快照。
    """
    if not isinstance(entries, list) or not entries:
        raise LocalizeError("stations 必须是非空数组：至少选择 1 份生效阳性报告")

    resolved: list[ResolvedStation] = []
    seen_reports: set[int] = set()
    has_positive = False

    for order, raw in enumerate(entries):
        if not isinstance(raw, dict):
            raise LocalizeError(f"第 {order + 1} 个入选站必须是对象")
        try:
            report_id = int(raw.get("report_id"))
        except (TypeError, ValueError) as exc:
            raise LocalizeError(
                f"第 {order + 1} 个入选站缺少有效的 report_id"
            ) from exc
        if report_id <= 0:
            raise LocalizeError(f"第 {order + 1} 个入选站的 report_id 非法")
        if report_id in seen_reports:
            raise LocalizeError(f"报告 #{report_id} 被重复选择，同一报告只能入选一次")
        seen_reports.add(report_id)

        row = db.get_report(conn, report_id)
        if row is None:
            raise LocalizeError(f"来源报告 #{report_id} 不存在", status=404)
        if row["report_state"] != "active":
            raise LocalizeError(
                f"报告 #{report_id}（{row['station_code']}）当前状态为 "
                f"{row['report_state']}，已停用，不能作为本次核算来源；"
                f"请重新勾选该站当前生效报告",
                status=409,
            )
        if row["status"] not in (POSITIVE, NEGATIVE):
            raise LocalizeError(
                f"报告 #{report_id}（{row['station_code']}）结论为 "
                f"{row['status']}，只有生效的阳性/阴性报告可入选"
            )

        x_km = to_float(raw.get("x_km"), f"第 {order + 1} 站（报告 #{report_id}）横向坐标 x_km")
        center_dt = _parse_utc_field(
            raw.get("center_utc"),
            f"第 {order + 1} 站（报告 #{report_id}）影心过横截面时刻 center_utc",
        )
        st = ResolvedStation(
            order=order,
            report_id=report_id,
            station_id=row["station_id"],
            code=row["station_code"],
            name=row["station_name"],
            status=row["status"],
            x_km=x_km,
            center_t=utc_to_seconds(center_dt),
            center_utc_text=format_utc(center_dt),
            submission_id=row["submission_id"],
        )

        if row["status"] == POSITIVE:
            if not row["disappearance_utc"] or not row["reappearance_utc"]:
                raise LocalizeError(
                    f"阳性报告 #{report_id} 缺少消失/复现 UTC 时刻，无法核算"
                )
            d_dt = _parse_utc_field(row["disappearance_utc"], f"报告 #{report_id} 消失时刻")
            u_dt = _parse_utc_field(row["reappearance_utc"], f"报告 #{report_id} 复现时刻")
            st.disappear_t = utc_to_seconds(d_dt)
            st.reappear_t = utc_to_seconds(u_dt)
            st.disappear_utc = row["disappearance_utc"]
            st.reappear_utc = row["reappearance_utc"]
            has_positive = True
        else:
            submission = db.get_submission(conn, row["submission_id"])
            if submission is None:
                raise LocalizeError(
                    f"阴性报告 #{report_id} 的原提交 #{row['submission_id']} 已丢失"
                )
            try:
                payload = json.loads(submission["payload_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise LocalizeError(
                    f"阴性报告 #{report_id} 的原提交快照无法解析"
                ) from exc
            ws_text = payload.get("predicted_start_utc")
            we_text = payload.get("predicted_end_utc")
            if not ws_text or not we_text:
                raise LocalizeError(
                    f"阴性报告 #{report_id} 的原提交缺少预测窗起止时间，"
                    f"无法按规则限定排除范围"
                )
            ws_dt = _parse_utc_field(ws_text, f"阴性报告 #{report_id} 原预测窗起")
            we_dt = _parse_utc_field(we_text, f"阴性报告 #{report_id} 原预测窗止")
            if we_dt <= ws_dt:
                raise LocalizeError(f"阴性报告 #{report_id} 原预测窗结束不晚于开始")
            st.window_start_t = utc_to_seconds(ws_dt)
            st.window_end_t = utc_to_seconds(we_dt)
            st.predicted_start_utc = ws_text
            st.predicted_end_utc = we_text

        resolved.append(st)

    if not has_positive:
        raise LocalizeError("至少选择 1 份生效阳性报告（阴性报告只能作为附加约束）")
    return resolved


# ---------------------------------------------------------------- 核心求解

def _dedupe_sorted(values: list[float], eps: float = COORD_EPS_KM) -> list[float]:
    out: list[float] = []
    for value in sorted(values):
        if not out or abs(value - out[-1]) > eps:
            out.append(value)
    return out


def _positive_q_bounds(st: ResolvedStation, p: Params) -> tuple[float, float]:
    """容差对半弦长 q 给出的闭区间 [L, H]（秒）。"""
    a_side = st.center_t - st.disappear_t          # t_i - D
    b_side = st.reappear_t - st.center_t           # U - t_i
    lower = max(0.0, a_side - p.tolerance_s, b_side - p.tolerance_s)
    upper = min(a_side + p.tolerance_s, b_side + p.tolerance_s)
    return lower, upper


def _positive_satisfies(st: ResolvedStation, p: Params, c: float, t0: float) -> bool:
    dx = c - st.x_km
    if abs(dx) > p.radius_km + COORD_EPS_KM:
        return False  # 圆外，本站无遮挡
    q2 = p.radius_km * p.radius_km - dx * dx
    q = math.sqrt(q2) / p.speed_km_s if q2 > 0 else 0.0
    t = st.center_t - t0
    modeled_disappear = t - q
    modeled_reappear = t + q
    d = st.disappear_t - t0
    u = st.reappear_t - t0
    return (
        abs(modeled_disappear - d) <= p.tolerance_s + TIME_EPS_S
        and abs(modeled_reappear - u) <= p.tolerance_s + TIME_EPS_S
    )


def _negative_allows(st: ResolvedStation, p: Params, c: float, t0: float) -> bool:
    """阴性站约束：不存在（容差数值意义下的）正时长窗内遮挡即允许。"""
    dx = c - st.x_km
    q2 = p.radius_km * p.radius_km - dx * dx
    q = math.sqrt(q2) / p.speed_km_s if q2 > 0 else 0.0
    o_lo = st.center_t - t0 - q
    o_hi = st.center_t - t0 + q
    w_lo = st.window_start_t - t0
    w_hi = st.window_end_t - t0
    overlap = min(o_hi, w_hi) - max(o_lo, w_lo)
    # overlap > 0 才是“正时长遮挡”；边界相切 overlap≈0 不排除。
    return overlap <= TIME_EPS_S


def _positive_own_intervals(x: float, a: float, b: float) -> list[FeasibleInterval]:
    """单阳性站的 c 可行臂：b <= |c-x| <= a，端点全闭。"""
    if a < 0:
        return []
    if b <= COORD_EPS_KM:
        if a <= COORD_EPS_KM:
            return [FeasibleInterval(x, x)]
        return [FeasibleInterval(x - a, x + a)]
    arms = [FeasibleInterval(x - a, x - b), FeasibleInterval(x + b, x + a)]
    return arms


def _runs_to_intervals(
    points: list[float], point_ok: list[bool], gap_ok: list[bool]
) -> list[FeasibleInterval]:
    """把交错原子流 P0,G0,P1,G1,... 中连续可行的原子合并成极大区间。

    首原子是临界点 → 左端闭；首原子是开区间格 → 左端开。右端同理。
    单个可行临界点 → 单点。
    """
    atoms: list[dict] = []
    for i, c in enumerate(points):
        atoms.append({"type": "P", "lo": c, "hi": c, "ok": point_ok[i]})
        if i + 1 < len(points):
            atoms.append(
                {"type": "G", "lo": c, "hi": points[i + 1], "ok": gap_ok[i]}
            )

    intervals: list[FeasibleInterval] = []
    k = 0
    while k < len(atoms):
        if not atoms[k]["ok"]:
            k += 1
            continue
        start = k
        while k + 1 < len(atoms) and atoms[k + 1]["ok"]:
            k += 1
        end = k
        first, last = atoms[start], atoms[end]
        if first["type"] == "P":
            lo, lo_open = first["lo"], False
        else:
            lo, lo_open = first["lo"], True
        if last["type"] == "P":
            hi, hi_open = last["hi"], False
        else:
            hi, hi_open = last["hi"], True
        intervals.append(FeasibleInterval(lo, hi, lo_open, hi_open))
        k += 1
    return intervals


def solve_intervals(p: Params, stations: list[ResolvedStation]) -> SolveOutcome:
    """枚举全部满足所有站约束的影心横向坐标 c。"""
    if not stations:
        return SolveOutcome(intervals=[], station_results=[], unbounded=True)

    # 统一把时间平移到本组最早时刻附近，避免绝对纪元大 float 的相消误差。
    t0 = min(
        [st.center_t for st in stations]
        + [st.disappear_t for st in stations if st.disappear_t is not None]
        + [st.reappear_t for st in stations if st.reappear_t is not None]
        + [st.window_start_t for st in stations if st.window_start_t is not None]
        + [st.window_end_t for st in stations if st.window_end_t is not None]
    )

    critical: list[float] = []
    predicates: list = []
    station_results: list[dict] = []
    has_positive = any(st.status == POSITIVE for st in stations)

    for st in stations:
        if st.status == POSITIVE:
            q_lower, q_upper = _positive_q_bounds(st, p)
            q_max = p.radius_km / p.speed_km_s
            lower_km = p.speed_km_s * q_lower
            if lower_km > p.radius_km + COORD_EPS_KM:
                a = 0.0  # 该站单独即无解（最短要求弦长超过圆直径）
                geometry_impossible = True
            else:
                a = math.sqrt(max(0.0, p.radius_km**2 - lower_km**2))
                geometry_impossible = False
            if p.speed_km_s * q_upper >= p.radius_km:
                b = 0.0  # 容差上界超过最大半弦，q<=H 不产生内侧限制
            else:
                b = math.sqrt(
                    max(0.0, p.radius_km**2 - (p.speed_km_s * q_upper) ** 2)
                )
            own = _positive_own_intervals(st.x_km, a, b) if not geometry_impossible else []

            # 圆边、容差内/外半径全部作为临界坐标（重复值稍后去重）。
            critical.extend(
                [
                    st.x_km - p.radius_km,
                    st.x_km + p.radius_km,
                    st.x_km - a,
                    st.x_km - b,
                    st.x_km + b,
                    st.x_km + a,
                ]
            )
            predicates.append(lambda c, st=st: _positive_satisfies(st, p, c, t0))
            station_results.append(
                {
                    "order": st.order,
                    "report_id": st.report_id,
                    "station_id": st.station_id,
                    "code": st.code,
                    "name": st.name,
                    "status": POSITIVE,
                    "x_km": st.x_km,
                    "x_text": fmt_num(st.x_km),
                    "center_utc": st.center_utc_text,
                    "disappearance_utc": st.disappear_utc,
                    "reappearance_utc": st.reappear_utc,
                    "tolerance_s": p.tolerance_s,
                    "q_lower_s": q_lower,
                    "q_upper_s": q_upper,
                    "q_max_s": q_max,
                    "inner_radius_km": a,
                    "outer_radius_km": b,
                    "geometry_impossible": geometry_impossible,
                    "own_intervals": [iv.to_dict() for iv in own],
                    "individually_feasible": bool(own),
                }
            )
        else:
            q_min = max(
                0.0,
                st.window_start_t - st.center_t,
                st.center_t - st.window_end_t,
            )
            q_max = p.radius_km / p.speed_km_s
            rho = None
            if q_min < q_max - TIME_EPS_S:
                rho = math.sqrt(
                    max(0.0, p.radius_km**2 - (p.speed_km_s * q_min) ** 2)
                )
                critical.extend([st.x_km - rho, st.x_km + rho])
            # 圆边也放入临界集合，保证扫描范围覆盖该站圆域。
            critical.extend([st.x_km - p.radius_km, st.x_km + p.radius_km])
            predicates.append(lambda c, st=st: _negative_allows(st, p, c, t0))
            station_results.append(
                {
                    "order": st.order,
                    "report_id": st.report_id,
                    "station_id": st.station_id,
                    "code": st.code,
                    "name": st.name,
                    "status": NEGATIVE,
                    "x_km": st.x_km,
                    "x_text": fmt_num(st.x_km),
                    "center_utc": st.center_utc_text,
                    "predicted_start_utc": st.predicted_start_utc,
                    "predicted_end_utc": st.predicted_end_utc,
                    "q_min_s": q_min,
                    "q_max_s": q_max,
                    "rho_km": rho,
                    "forbidden_open_interval": (
                        FeasibleInterval(st.x_km - rho, st.x_km + rho, True, True).to_dict()
                        if rho is not None
                        else None
                    ),
                    "excludes": rho is not None,
                }
            )

    if not has_positive:
        # 只有阴性约束：可行域是实数轴挖去若干开区间，仍然有解（无界）。
        return SolveOutcome(intervals=[], station_results=station_results, unbounded=True)

    points = _dedupe_sorted(critical)
    point_ok = [all(pred(c) for pred in predicates) for c in points]
    gap_ok = []
    for i in range(len(points) - 1):
        midpoint = (points[i] + points[i + 1]) / 2.0
        gap_ok.append(all(pred(midpoint) for pred in predicates))

    intervals = _runs_to_intervals(points, point_ok, gap_ok)
    intervals.sort(key=lambda iv: (iv.lo, iv.hi))
    return SolveOutcome(intervals=intervals, station_results=station_results)


# ---------------------------------------------------------------- 冲突分析

def _station_brief(st: ResolvedStation) -> dict:
    return {
        "order": st.order,
        "report_id": st.report_id,
        "station_id": st.station_id,
        "code": st.code,
        "name": st.name,
        "status": st.status,
        "x_km": st.x_km,
        "x_text": fmt_num(st.x_km),
        "center_utc": st.center_utc_text,
    }


def _has_solution(p: Params, stations: list[ResolvedStation]) -> bool:
    return solve_intervals(p, stations).feasible


def build_conflict(p: Params, stations: list[ResolvedStation]) -> dict:
    """构造两组足以复现冲突的站组。

    - ``prefix``：严格按勾选顺序逐站加入，第一个使集合无解的前缀；
    - ``core``：删除式极小冲突核——从全集开始，凡移去后仍无解就删除，
      最终核内移去任一站都有解。
    """
    prefix: list[ResolvedStation] = []
    prefix_size = None
    for k in range(1, len(stations) + 1):
        subset = stations[:k]
        if any(s.status == POSITIVE for s in subset) and not _has_solution(p, subset):
            prefix = subset
            prefix_size = k
            break

    core = list(stations)
    for st in stations:  # 按勾选顺序尝试剔除
        if not any(s.report_id == st.report_id for s in core):
            continue
        trial = [s for s in core if s.report_id != st.report_id]
        if not _has_solution(p, trial):
            core = trial

    core_minimal = bool(core) and all(
        _has_solution(p, [s for s in core if s.report_id != victim.report_id])
        for victim in core
    )
    return {
        "prefix": [_station_brief(s) for s in prefix],
        "prefix_size": prefix_size,
        "prefix_note": "按勾选顺序逐站核算，算到该前缀（含最后一站）时首次无解",
        "core": [_station_brief(s) for s in core],
        "core_size": len(core),
        "core_minimal": core_minimal,
        "core_note": "缩小后的极小冲突站组：移去其中任一站即恢复有解",
    }


# ---------------------------------------------------------------- 编排/留痕

def _source_dict(st: ResolvedStation) -> dict:
    return {
        "report_id": st.report_id,
        "station_id": st.station_id,
        "submission_id": st.submission_id,
        "code": st.code,
        "name": st.name,
        "status": st.status,
        "report_state": "active",
        "x_km": st.x_km,
        "x_text": fmt_num(st.x_km),
        "center_utc": st.center_utc_text,
        "disappearance_utc": st.disappear_utc,
        "reappearance_utc": st.reappear_utc,
        "predicted_start_utc": st.predicted_start_utc,
        "predicted_end_utc": st.predicted_end_utc,
    }


def evaluate(conn, body: object) -> dict:
    """完整核算：解析参数 → 取生效报告及原提交 → 求解 → 无解则给冲突组。"""
    if not isinstance(body, dict):
        raise LocalizeError("请求体必须是 JSON 对象")
    params = parse_params(body)
    stations = resolve_stations(conn, body.get("stations"))
    outcome = solve_intervals(params, stations)

    result = {
        "feasible": outcome.feasible,
        "unbounded": outcome.unbounded,
        "params": params.to_dict(),
        "intervals": [iv.to_dict() for iv in outcome.intervals],
        "interval_count": len(outcome.intervals),
        "singleton_count": sum(1 for iv in outcome.intervals if iv.is_point),
        "sources": [_source_dict(s) for s in stations],
        "station_results": outcome.station_results,
        "conflict": None,
        "computed_at": format_utc(datetime.now(timezone.utc)),
    }
    if not outcome.feasible:
        result["conflict"] = build_conflict(params, stations)
    return result


def freshness(conn, source_report_ids: list[int]) -> dict:
    """回查旧核算结果：逐份核对来源报告当前是否仍为生效状态。"""
    sources = []
    stale = False
    for report_id in source_report_ids:
        row = db.get_report(conn, report_id)
        if row is None:
            stale = True
            sources.append(
                {
                    "report_id": report_id,
                    "exists": False,
                    "report_state": None,
                    "station_id": None,
                    "station_code": None,
                    "current_active_report_id": None,
                    "current_active_status": None,
                    "stale_reason": "来源报告已不存在",
                }
            )
            continue
        active_row = db.active_report(conn, row["station_id"])
        is_active = row["report_state"] == "active"
        if not is_active:
            stale = True
        sources.append(
            {
                "report_id": report_id,
                "exists": True,
                "report_state": row["report_state"],
                "status": row["status"],
                "station_id": row["station_id"],
                "station_code": row["station_code"],
                "station_name": row["station_name"],
                "supersede_reason": row["supersede_reason"],
                "superseded_at": row["superseded_at"],
                "current_active_report_id": active_row["id"] if active_row else None,
                "current_active_status": active_row["status"] if active_row else None,
                "stale_reason": (
                    None
                    if is_active
                    else f"来源报告已停用（{row['report_state']}）"
                ),
            }
        )
    return {
        "stale": stale,
        "checked_at": format_utc(datetime.now(timezone.utc)),
        "sources": sources,
    }
