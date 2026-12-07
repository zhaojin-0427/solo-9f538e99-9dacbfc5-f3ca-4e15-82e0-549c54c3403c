"""单站掩星复核判定。

输入一个站的上报数据（预测窗、连续录制段、对时点、有效录像区间、
消失/复现标记、未见消失确认），输出判定结果：

- ``positive`` 阳性：消失与复现都能换算成 UTC、全程有有效录像覆盖、
  且整个 [消失, 复现] 区间落在预测窗内；
- ``negative`` 阴性：确认未见消失，且有效录像 UTC 覆盖完整预测窗；
- ``pending`` 待核：证据不足，``reasons`` 逐条指出缺在哪里。

相机时刻一律只在同段相邻对时点之间线性换算（见 :mod:`app.timeutils`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .timeutils import (
    Calibration,
    SegmentClock,
    TimeParseError,
    describe_gap,
    format_utc,
    parse_camera,
    parse_utc,
)

POSITIVE = "positive"
NEGATIVE = "negative"
PENDING = "pending"

DISAPPEARANCE = "disappearance"
REAPPEARANCE = "reappearance"


@dataclass
class ConvertedMark:
    kind: str
    segment_index: int
    camera_text: str
    utc: datetime | None = None
    error: str | None = None


@dataclass
class ConvertedInterval:
    segment_index: int
    camera_start_text: str
    camera_end_text: str
    start_utc: datetime | None = None
    end_utc: datetime | None = None
    error: str | None = None


@dataclass
class SegmentResult:
    index: int
    name: str
    clock: SegmentClock | None
    calibration_count: int
    marks: list[ConvertedMark] = field(default_factory=list)
    intervals: list[ConvertedInterval] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class Judgment:
    status: str
    reasons: list[str]
    gaps: list[str]
    disappearance_utc: datetime | None = None
    reappearance_utc: datetime | None = None
    segments: list[SegmentResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "reasons": list(self.reasons),
            "gaps": list(self.gaps),
            "disappearance_utc": (
                format_utc(self.disappearance_utc) if self.disappearance_utc else None
            ),
            "reappearance_utc": (
                format_utc(self.reappearance_utc) if self.reappearance_utc else None
            ),
        }


def _parse_predicted_window(payload: dict, reasons: list[str]):
    start_text = payload.get("predicted_start_utc")
    end_text = payload.get("predicted_end_utc")
    if not start_text or not end_text:
        reasons.append("缺少预测 UTC 时窗（起止时间都必须填写）")
        return None, None
    try:
        start = parse_utc(start_text)
        end = parse_utc(end_text)
    except TimeParseError as exc:
        reasons.append(f"预测窗时间解析失败：{exc}")
        return None, None
    if end <= start:
        reasons.append("预测窗结束时间必须晚于开始时间")
        return None, None
    return start, end


def _normalize_segment_camera(dt: datetime, anchor_cam: datetime | None) -> datetime:
    """钟面时间按段首个对时点归一化，并处理跨午夜回绕。

    相机挂钟只给 ``HH:MM:SS`` 时统一补上段首个对时点的 UTC 日期；若结果
    比该段首个对时点的相机时刻还早 12 小时以上，视为录制跨过午夜，日期
    加一天。完整日期时间写法（已经是次日零点之后）不会被误调。
    """
    if anchor_cam is None:
        return dt
    if dt < anchor_cam - timedelta(hours=12):
        return dt + timedelta(days=1)
    return dt


def _build_segment(index: int, raw: dict) -> SegmentResult:
    name = str(raw.get("name") or f"段 {index + 1}")
    result = SegmentResult(index=index, name=name, clock=None, calibration_count=0)
    calibs: list[Calibration] = []
    base_date = None
    anchor_cam: datetime | None = None
    for j, c in enumerate(raw.get("calibrations", [])):
        try:
            utc_dt = parse_utc(c.get("utc", ""))
            cam_dt = parse_camera(c.get("camera", ""), base_date or utc_dt.date())
        except TimeParseError as exc:
            result.errors.append(f"对时点 {j + 1} 无效：{exc}")
            continue
        if base_date is None:
            base_date = utc_dt.date()
        if anchor_cam is None:
            anchor_cam = cam_dt
        cam_dt = _normalize_segment_camera(cam_dt, anchor_cam)
        calibs.append(Calibration(camera=cam_dt, utc=utc_dt))
    if not calibs:
        result.errors.append("该段没有可用对时点，段内所有相机时刻均无法换算")
        clock = None
    else:
        try:
            clock = SegmentClock(calibs)
        except TimeParseError as exc:
            result.errors.append(f"对时点不成立：{exc}")
            clock = None
    result.clock = clock
    result.calibration_count = len(calibs)

    for m in raw.get("marks", []):
        kind = m.get("kind")
        if kind not in (DISAPPEARANCE, REAPPEARANCE):
            result.errors.append(f"未知标记类型: {kind!r}")
            continue
        cm = ConvertedMark(
            kind=kind, segment_index=index, camera_text=str(m.get("camera_time", ""))
        )
        if clock is None:
            cm.error = "本段无有效对时点，无法换算"
        else:
            try:
                cam_dt = _normalize_segment_camera(
                    parse_camera(cm.camera_text, base_date), anchor_cam
                )
                cm.utc = clock.to_utc(cam_dt).utc
            except TimeParseError as exc:
                cm.error = str(exc)
        result.marks.append(cm)

    for iv in raw.get("valid_intervals", []):
        ci = ConvertedInterval(
            segment_index=index,
            camera_start_text=str(iv.get("camera_start", "")),
            camera_end_text=str(iv.get("camera_end", "")),
        )
        if clock is None:
            ci.error = "本段无有效对时点，无法换算"
        else:
            try:
                cam_start = _normalize_segment_camera(
                    parse_camera(ci.camera_start_text, base_date), anchor_cam
                )
                cam_end = _normalize_segment_camera(
                    parse_camera(ci.camera_end_text, base_date), anchor_cam
                )
                if cam_end <= cam_start:
                    ci.error = "有效录像区间结束时刻必须晚于开始时刻"
                else:
                    ci.start_utc = clock.to_utc(cam_start).utc
                    ci.end_utc = clock.to_utc(cam_end).utc
            except TimeParseError as exc:
                ci.error = str(exc)
        result.intervals.append(ci)
    return result


def _merge_intervals(intervals: list[tuple[datetime, datetime]]):
    """合并相交/相邻的 UTC 区间，返回排序后的不相交区间列表。"""
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def _uncovered(
    window_start: datetime,
    window_end: datetime,
    covered: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """求预测窗内未被覆盖的子区间。"""
    gaps: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for start, end in _merge_intervals(covered):
        if end <= cursor:
            continue
        if start > cursor:
            gaps.append((cursor, min(start, window_end)))
        cursor = max(cursor, end)
        if cursor >= window_end:
            break
    if cursor < window_end:
        gaps.append((cursor, window_end))
    return gaps


def judge_station(payload: dict) -> Judgment:
    """对单站数据执行完整判定。"""
    reasons: list[str] = []
    gaps: list[str] = []
    win_start, win_end = _parse_predicted_window(payload, reasons)

    raw_segments = payload.get("segments") or []
    segment_results: list[SegmentResult] = [
        _build_segment(i, raw) for i, raw in enumerate(raw_segments)
    ]
    for sr in segment_results:
        for err in sr.errors:
            reasons.append(f"段「{sr.name}」：{err}")

    valid_intervals: list[tuple[datetime, datetime]] = []
    for sr in segment_results:
        for iv in sr.intervals:
            if iv.error:
                reasons.append(
                    f"段「{sr.name}」有效录像区间 {iv.camera_start_text}~"
                    f"{iv.camera_end_text} 无法换算：{iv.error}"
                )
            else:
                valid_intervals.append((iv.start_utc, iv.end_utc))

    all_marks = [m for sr in segment_results for m in sr.marks]
    failed_marks = [m for m in all_marks if m.error]
    for m in failed_marks:
        seg_name = segment_results[m.segment_index].name
        reasons.append(
            f"段「{seg_name}」的{_mark_label(m.kind)}标记 {m.camera_text} "
            f"无法换算 UTC：{m.error}"
        )

    disappear = [m for m in all_marks if m.kind == DISAPPEARANCE and m.utc]
    reappear = [m for m in all_marks if m.kind == REAPPEARANCE and m.utc]
    no_disappearance = bool(payload.get("no_disappearance"))

    judgment = Judgment(
        status=PENDING, reasons=reasons, gaps=gaps, segments=segment_results
    )

    # ---------- 阳性路径：有消失/复现标记 ----------
    if disappear or reappear or failed_marks:
        if len(disappear) != 1:
            reasons.append(
                "需要恰好 1 个可换算的星光消失标记"
                + (f"（当前 {len(disappear)} 个）" if disappear else "（当前 0 个）")
            )
        if len(reappear) != 1:
            reasons.append(
                "需要恰好 1 个可换算的星光复现标记"
                + (f"（当前 {len(reappear)} 个）" if reappear else "（当前 0 个）")
            )
        if len(disappear) == 1 and len(reappear) == 1:
            d_utc = disappear[0].utc
            r_utc = reappear[0].utc
            judgment.disappearance_utc = d_utc
            judgment.reappearance_utc = r_utc
            if r_utc <= d_utc:
                reasons.append("复现时刻必须晚于消失时刻")
            else:
                if win_start is None:
                    reasons.append("预测窗缺失，无法核对事件是否落在窗内")
                elif not (win_start <= d_utc and r_utc <= win_end):
                    reasons.append(
                        "消失~复现区间未完整落在预测窗 "
                        f"{format_utc(win_start)} ~ {format_utc(win_end)} 内"
                    )
                event_gaps = _uncovered(d_utc, r_utc, valid_intervals)
                if event_gaps:
                    for gs, ge in event_gaps:
                        gaps.append("事件全程录像缺口：" + describe_gap(gs, ge))
                    reasons.append("消失至复现全程存在无有效录像的缺口，不能发阳性报告")
                if win_start is not None and win_start <= d_utc and r_utc <= win_end \
                        and not event_gaps:
                    judgment.status = POSITIVE
                    judgment.reasons = [
                        "消失与复现均可线性换算为 UTC，全程录像连续，且落在预测窗内"
                    ]
                    judgment.gaps = []
        return judgment

    # ---------- 阴性路径：确认未见消失 ----------
    if no_disappearance:
        if win_start is None:
            reasons.append("预测窗缺失，无法核对录像是否覆盖全窗")
            return judgment
        window_gaps = _uncovered(win_start, win_end, valid_intervals)
        if window_gaps:
            for gs, ge in window_gaps:
                gaps.append("预测窗录像缺口：" + describe_gap(gs, ge))
            reasons.append("有效录像未覆盖完整预测窗，不能发阴性报告")
            return judgment
        judgment.status = NEGATIVE
        judgment.reasons = ["确认未见消失，且有效录像 UTC 覆盖完整预测窗"]
        return judgment

    # ---------- 既无标记也未确认未见消失 ----------
    if not raw_segments:
        reasons.append("尚未填写任何连续录制段")
    reasons.append("既无消失/复现标记，也未确认未见消失，证据不足")
    return judgment


def _mark_label(kind: str) -> str:
    return "星光消失" if kind == DISAPPEARANCE else "星光复现"
