"""判定逻辑测试：阳性、阴性、待核（缺帧、缺对时、越窗等）。"""

import unittest

from app.judge import NEGATIVE, PENDING, POSITIVE, judge_station
from app.timeutils import parse_utc

WIN_S = "2026-12-08T11:55:00Z"
WIN_E = "2026-12-08T12:10:00Z"


def calib(cam, utc):
    return {"camera": cam, "utc": utc}


def base_segment(**over):
    seg = {
        "name": "全程段",
        "calibrations": [
            calib("11:55:00", "2026-12-08T11:54:00Z"),
            calib("12:10:00", "2026-12-08T12:09:00Z"),
        ],
        "valid_intervals": [
            {"camera_start": "11:55:30", "camera_end": "12:09:30"}
        ],
        "marks": [
            {"kind": "disappearance", "camera_time": "12:03:11"},
            {"kind": "reappearance", "camera_time": "12:06:44"},
        ],
    }
    seg.update(over)
    return seg


def payload(segments, *, no_disappearance=False, win_s=WIN_S, win_e=WIN_E):
    return {
        "predicted_start_utc": win_s,
        "predicted_end_utc": win_e,
        "no_disappearance": no_disappearance,
        "segments": segments,
    }


class PositiveTest(unittest.TestCase):
    def test_full_cover_inside_window_positive(self):
        j = judge_station(payload([base_segment()]))
        self.assertEqual(j.status, POSITIVE)
        self.assertEqual(j.disappearance_utc, parse_utc("2026-12-08T12:02:11Z"))
        self.assertEqual(j.reappearance_utc, parse_utc("2026-12-08T12:05:44Z"))
        self.assertEqual(j.gaps, [])

    def test_two_segments_each_with_own_calibration_positive(self):
        # 消失、复现分处两段，各自在本段对时点内换算，录像区间拼接后无缝
        seg1 = base_segment(
            name="前段",
            calibrations=[
                calib("11:55:00", "2026-12-08T11:54:00Z"),
                calib("12:05:00", "2026-12-08T12:04:00Z"),
            ],
            valid_intervals=[{"camera_start": "11:55:30", "camera_end": "12:05:00"}],
            marks=[{"kind": "disappearance", "camera_time": "12:03:11"}],
        )
        seg2 = base_segment(
            name="后段",
            calibrations=[
                calib("12:05:00", "2026-12-08T12:04:00Z"),
                calib("12:10:00", "2026-12-08T12:09:00Z"),
            ],
            valid_intervals=[{"camera_start": "12:05:00", "camera_end": "12:09:30"}],
            marks=[{"kind": "reappearance", "camera_time": "12:06:44"}],
        )
        j = judge_station(payload([seg1, seg2]))
        self.assertEqual(j.status, POSITIVE)
        self.assertEqual(j.disappearance_utc, parse_utc("2026-12-08T12:02:11Z"))
        self.assertEqual(j.reappearance_utc, parse_utc("2026-12-08T12:05:44Z"))

    def test_event_outside_window_pending(self):
        seg = base_segment(
            marks=[
                {"kind": "disappearance", "camera_time": "11:55:10"},
                {"kind": "reappearance", "camera_time": "11:56:00"},
            ]
        )
        # 预测窗收紧到 12:00 之后，事件落在窗外
        j = judge_station(
            payload([seg], win_s="2026-12-08T12:00:00Z", win_e="2026-12-08T12:10:00Z")
        )
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("预测窗" in r for r in j.reasons))

    def test_missing_frame_gap_pending(self):
        # 有效录像被挖掉包含消失点的一段 -> 缺帧
        seg = base_segment(
            valid_intervals=[
                {"camera_start": "11:55:30", "camera_end": "12:02:30"},
                {"camera_start": "12:04:00", "camera_end": "12:09:30"},
            ]
        )
        j = judge_station(payload([seg]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("缺口" in g for g in j.gaps))
        self.assertTrue(any("全程" in r for r in j.reasons))

    def test_mark_outside_calibration_pending(self):
        # 标记超出对时点覆盖，禁止外推
        seg = base_segment(
            calibrations=[
                calib("12:00:00", "2026-12-08T11:59:00Z"),
                calib("12:05:00", "2026-12-08T12:04:00Z"),
            ],
            marks=[{"kind": "disappearance", "camera_time": "12:03:11"}],
        )
        j = judge_station(payload([seg]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("外推" in r or "覆盖范围之外" in r for r in j.reasons))
        self.assertTrue(any("复现标记" in r for r in j.reasons))

    def test_missing_reappearance_pending(self):
        seg = base_segment(
            marks=[{"kind": "disappearance", "camera_time": "12:03:11"}]
        )
        j = judge_station(payload([seg]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("复现标记" in r for r in j.reasons))

    def test_reappearance_before_disappearance_pending(self):
        seg = base_segment(
            marks=[
                {"kind": "disappearance", "camera_time": "12:06:44"},
                {"kind": "reappearance", "camera_time": "12:03:11"},
            ]
        )
        j = judge_station(payload([seg]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("晚于" in r for r in j.reasons))

    def test_bad_interval_does_not_count_as_coverage(self):
        seg = base_segment(
            valid_intervals=[{"camera_start": "12:09:30", "camera_end": "11:55:30"}]
        )
        j = judge_station(payload([seg]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("有效录像区间" in r for r in j.reasons))


class NegativeTest(unittest.TestCase):
    def _negative_payload(self, **iv):
        # 相机比 UTC 慢 30 秒：11:54:30 相机 = 11:55:00 UTC
        interval = iv or {"camera_start": "11:54:30", "camera_end": "12:10:30"}
        seg = {
            "name": "值守段",
            "calibrations": [
                calib("11:54:00", "2026-12-08T11:54:30Z"),
                calib("12:11:00", "2026-12-08T12:11:30Z"),
            ],
            "valid_intervals": [interval],
            "marks": [],
        }
        return payload([seg], no_disappearance=True)

    def test_full_window_covered_negative(self):
        j = judge_station(self._negative_payload())
        self.assertEqual(j.status, NEGATIVE)
        self.assertEqual(j.gaps, [])

    def test_window_not_fully_covered_pending(self):
        j = judge_station(
            self._negative_payload(
                camera_start="11:57:00", camera_end="12:10:40"
            )
        )
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("预测窗录像缺口" in g for g in j.gaps))
        self.assertTrue(any("阴性" in r for r in j.reasons))

    def test_no_window_negative_impossible(self):
        p = self._negative_payload()
        p["predicted_start_utc"] = None
        p["predicted_end_utc"] = None
        j = judge_station(p)
        self.assertEqual(j.status, PENDING)


class GeneralTest(unittest.TestCase):
    def test_empty_submission_pending(self):
        j = judge_station(payload([]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("录制段" in r for r in j.reasons))

    def test_segment_without_calibration_pending(self):
        seg = base_segment(calibrations=[])
        j = judge_station(payload([seg]))
        self.assertEqual(j.status, PENDING)
        self.assertTrue(any("对时点" in r for r in j.reasons))

    def test_marks_take_precedence_over_no_disappearance(self):
        p = payload([base_segment()], no_disappearance=True)
        j = judge_station(p)
        self.assertEqual(j.status, POSITIVE)

    def test_clock_only_camera_time_uses_segment_base_date(self):
        # 跨午夜场景：首个对时点 UTC 日期决定钟面日期
        seg = {
            "name": "午夜段",
            "calibrations": [
                calib("23:58:00", "2026-12-08T23:57:00Z"),
                calib("00:05:00", "2026-12-09T00:04:00Z"),
            ],
            "valid_intervals": [
                {"camera_start": "23:58:10", "camera_end": "00:04:50"}
            ],
            "marks": [
                {"kind": "disappearance", "camera_time": "00:00:30"},
                {"kind": "reappearance", "camera_time": "00:03:00"},
            ],
        }
        p = payload(
            [seg],
            win_s="2026-12-08T23:55:00Z",
            win_e="2026-12-09T00:10:00Z",
        )
        j = judge_station(p)
        self.assertEqual(j.status, POSITIVE, j.reasons)
        self.assertEqual(
            j.disappearance_utc, parse_utc("2026-12-08T23:59:30Z")
        )


if __name__ == "__main__":
    unittest.main()
