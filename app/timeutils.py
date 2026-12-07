"""UTC / 相机时钟的解析与换算。

业务规则：
- UTC 字符串只接受带 ``Z`` 或 ``+00:00`` 偏移的 ISO 8601 形式，统一解析为
  时区感知的 UTC ``datetime``；
- 相机时钟是无偏移的挂钟时间，支持两种写法：
  1. 完整日期时间 ``2026-12-08T12:03:10``；
  2. 只给钟面 ``12:03:10``（或 ``HH:MM``），日期取该录制段首个对时点
     对应 UTC 的日期；
- 相机时刻只能在**同一段、相邻两个对时点之间**线性换算，落在对时点范围
  之外一律拒绝（不做外推）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

UTC = timezone.utc


class TimeParseError(ValueError):
    """时间字符串无法按约定格式解析。"""


def parse_utc(text: str) -> datetime:
    """把 UTC ISO 8601 字符串解析为带时区的 UTC datetime。"""
    if not isinstance(text, str) or not text.strip():
        raise TimeParseError("空时间字符串")
    s = text.strip()
    normalized = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise TimeParseError(f"无法解析 UTC 时间: {text!r}") from exc
    if dt.tzinfo is None:
        raise TimeParseError(f"UTC 时间必须带 Z 或 +00:00 偏移: {text!r}")
    return dt.astimezone(UTC)


def parse_camera(text: str, base_date: date | None = None) -> datetime:
    """解析相机挂钟时间，返回**朴素** datetime（相机时钟没有时区）。

    只给钟面时（``HH:MM[:SS]``）时，日期取 ``base_date``，通常传该段
    首个对时点的 UTC 日期。
    """
    if not isinstance(text, str) or not text.strip():
        raise TimeParseError("空相机时间字符串")
    s = text.strip().replace(" ", "T")
    if "T" not in s and _is_clock(s):
        if base_date is None:
            raise TimeParseError("钟面时间缺少基准日期，无法补全日历日")
        try:
            t = datetime.strptime(s, "%H:%M:%S" if s.count(":") == 2 else "%H:%M").time()
        except ValueError as exc:
            raise TimeParseError(f"无法解析相机钟面时间: {text!r}") from exc
        return datetime.combine(base_date, t)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise TimeParseError(f"无法解析相机时间: {text!r}") from exc
    if dt.tzinfo is not None:
        raise TimeParseError(f"相机时间应为无时区挂钟时间: {text!r}")
    return dt


def _is_clock(s: str) -> bool:
    parts = s.split(":")
    return len(parts) in (2, 3) and all(p.isdigit() for p in parts)


def format_utc(dt: datetime) -> str:
    """格式化为毫秒级 ``...Z`` 字符串。"""
    if dt.tzinfo is None:
        raise ValueError("format_utc 要求带时区的 datetime")
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def format_camera(dt: datetime) -> str:
    """相机朴素 datetime 的规范字符串。"""
    if dt.tzinfo is not None:
        raise ValueError("format_camera 要求朴素 datetime")
    return dt.isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Calibration:
    """一个对时点：相机挂钟时刻 ↔ UTC 时刻。"""

    camera: datetime
    utc: datetime

    @property
    def base_date(self) -> date:
        return self.utc.date()


@dataclass(frozen=True)
class ConvertedTime:
    utc: datetime
    left: Calibration
    right: Calibration


class SegmentClock:
    """单个连续录制段的对时换算器。

    构造时完成全部校验（重复相机时刻、相机/UTC 单调性不一致等），
    之后 ``to_utc`` 只允许落在对时点覆盖区间内部做线性内插。
    """

    def __init__(self, calibrations: list[Calibration]):
        if not calibrations:
            raise TimeParseError("录制段至少需要一个对时点")
        cams = [c.camera for c in calibrations]
        if len(set(cams)) != len(cams):
            raise TimeParseError("同一段内存在重复的相机对时时刻")
        ordered = sorted(calibrations, key=lambda c: c.camera)
        utcs = [c.utc for c in ordered]
        if any(utcs[i] > utcs[i + 1] for i in range(len(utcs) - 1)):
            raise TimeParseError("对时点的相机时刻与 UTC 时刻单调性不一致")
        self._ordered = ordered
        self.coverage_start = ordered[0].camera
        self.coverage_end = ordered[-1].camera

    @property
    def calibrations(self) -> list[Calibration]:
        return list(self._ordered)

    def to_utc(self, camera_time: datetime) -> ConvertedTime:
        pts = self._ordered
        if camera_time < pts[0].camera or camera_time > pts[-1].camera:
            raise TimeParseError(
                "相机时刻落在本段对时点覆盖范围之外，规则禁止外推"
            )
        for i in range(len(pts) - 1):
            lo, hi = pts[i], pts[i + 1]
            if lo.camera <= camera_time <= hi.camera:
                if camera_time == lo.camera:
                    return ConvertedTime(lo.utc, lo, lo)
                if camera_time == hi.camera:
                    return ConvertedTime(hi.utc, hi, hi)
                ratio = (camera_time - lo.camera) / (hi.camera - lo.camera)
                utc = lo.utc + ratio * (hi.utc - lo.utc)
                return ConvertedTime(utc, lo, hi)
        # 单点对时且恰好相等
        only = pts[0]
        if camera_time == only.camera:
            return ConvertedTime(only.utc, only, only)
        raise TimeParseError("相机时刻无法在相邻对时点之间换算")


def linear_convert(calibrations: list[Calibration], camera_time: datetime) -> ConvertedTime:
    """便捷封装：用一组对时点构建换算器并换算单个时刻。"""
    return SegmentClock(calibrations).to_utc(camera_time)


def describe_gap(start: datetime, end: datetime) -> str:
    """描述一段未覆盖的 UTC 区间长度。"""
    return f"{format_utc(start)} ~ {format_utc(end)}（长 {_human(end - start)}）"


def _human(delta: timedelta) -> str:
    total = delta.total_seconds()
    if total < 1:
        return f"{total * 1000:.0f} 毫秒"
    if total < 60:
        return f"{total:.1f} 秒"
    minutes, seconds = divmod(total, 60)
    if minutes < 60:
        text = f"{int(minutes)} 分"
        if round(seconds):
            text += f" {seconds:.0f} 秒"
        return text
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours} 时 {minutes} 分"
