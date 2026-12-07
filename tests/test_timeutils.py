"""时间解析与线性换算测试。"""

import unittest
from datetime import date, datetime

from app.timeutils import (
    Calibration,
    SegmentClock,
    TimeParseError,
    format_utc,
    parse_camera,
    parse_utc,
)

BASE = date(2026, 12, 8)


def cam(text: str) -> datetime:
    return parse_camera(text, BASE)


class TimeParseTest(unittest.TestCase):
    def test_parse_utc_z_and_offset_equivalent(self):
        a = parse_utc("2026-12-08T12:00:00Z")
        b = parse_utc("2026-12-08T12:00:00+00:00")
        self.assertEqual(a, b)
        self.assertEqual(format_utc(a), "2026-12-08T12:00:00.000Z")

    def test_parse_utc_requires_offset(self):
        with self.assertRaises(TimeParseError):
            parse_utc("2026-12-08T12:00:00")

    def test_clock_only_inherits_base_date(self):
        dt = parse_camera("12:03:10", datetime(2026, 12, 8).date())
        self.assertEqual(dt, datetime(2026, 12, 8, 12, 3, 10))

    def test_full_camera_time_is_naive(self):
        dt = parse_camera("2026-12-08T12:03:10")
        self.assertIsNone(dt.tzinfo)

    def test_camera_with_offset_rejected(self):
        with self.assertRaises(TimeParseError):
            parse_camera("2026-12-08T12:03:10Z")


class SegmentClockTest(unittest.TestCase):
    def setUp(self):
        # 相机挂钟比 UTC 快 60 秒：cam 12:00:00 -> utc 11:59:00
        self.clock = SegmentClock([
            Calibration(cam("12:00:00"), parse_utc("2026-12-08T11:59:00Z")),
            Calibration(cam("12:10:00"), parse_utc("2026-12-08T12:09:00Z")),
        ])

    def test_interpolation_linear(self):
        conv = self.clock.to_utc(cam("12:05:00"))
        self.assertEqual(conv.utc, parse_utc("2026-12-08T12:04:00Z"))

    def test_endpoint_exact(self):
        conv = self.clock.to_utc(cam("12:10:00"))
        self.assertEqual(conv.utc, parse_utc("2026-12-08T12:09:00Z"))

    def test_nonlinear_ratio(self):
        # 两点速率不同，验证按比例而非固定偏移
        clock = SegmentClock([
            Calibration(cam("12:00:00"), parse_utc("2026-12-08T12:00:00Z")),
            Calibration(cam("12:10:00"), parse_utc("2026-12-08T12:20:00Z")),
        ])
        conv = clock.to_utc(cam("12:02:30"))  # 1/4 处
        self.assertEqual(conv.utc, parse_utc("2026-12-08T12:05:00Z"))

    def test_extrapolation_forbidden(self):
        with self.assertRaises(TimeParseError):
            self.clock.to_utc(cam("12:10:01"))
        with self.assertRaises(TimeParseError):
            self.clock.to_utc(cam("11:59:59"))

    def test_duplicate_camera_time_rejected(self):
        with self.assertRaises(TimeParseError):
            SegmentClock([
                Calibration(cam("12:00:00"), parse_utc("2026-12-08T11:59:00Z")),
                Calibration(cam("12:00:00"), parse_utc("2026-12-08T12:00:00Z")),
            ])

    def test_monotonic_conflict_rejected(self):
        with self.assertRaises(TimeParseError):
            SegmentClock([
                Calibration(cam("12:00:00"), parse_utc("2026-12-08T12:05:00Z")),
                Calibration(cam("12:10:00"), parse_utc("2026-12-08T12:00:00Z")),
            ])

    def test_single_point_only_matches_itself(self):
        clock = SegmentClock([
            Calibration(cam("12:00:00"), parse_utc("2026-12-08T12:00:00Z")),
        ])
        self.assertEqual(
            clock.to_utc(cam("12:00:00")).utc,
            parse_utc("2026-12-08T12:00:00Z"),
        )
        with self.assertRaises(TimeParseError):
            clock.to_utc(cam("12:00:01"))


if __name__ == "__main__":
    unittest.main()
