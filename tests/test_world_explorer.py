import sys
import types
import unittest
from unittest import mock

import numpy as np

from world_explorer import (
    _parse_quest_and_progress,
    _parse_stamina,
    _verify_stamina_before_stop,
)


class _DummyPost:
    def __init__(self, val=None):
        self._val = val

    def wait(self):
        return self

    def get(self):
        return self._val


class _DummyController:
    def __init__(self, frames):
        self._frames = list(frames)
        self._idx = 0

    def post_screencap(self):
        frame = self._frames[min(self._idx, len(self._frames) - 1)]
        self._idx += 1
        return _DummyPost(frame)

    def post_click(self, _x, _y):
        return _DummyPost(True)


class _DummySess:
    def __init__(self, frames):
        self.controller = _DummyController(frames)


class TestWorldExplorerParsing(unittest.TestCase):
    def test_parse_stamina_low_values_and_rejects_leading_zero_clips(self) -> None:
        self.assertEqual(_parse_stamina([("3/600", (618, 34, 70, 30))]), 3)
        self.assertEqual(_parse_stamina([("0/600", (618, 34, 70, 30))]), 0)
        self.assertIsNone(_parse_stamina([("00/600", (618, 34, 70, 30))]))
        self.assertIsNone(_parse_stamina([("05/600", (618, 34, 70, 30))]))
        self.assertEqual(_parse_stamina([("191/600", (618, 34, 70, 30))]), 191)

    def test_parse_stamina_strips_icon_prefix_noise_and_protects_prefix_merge(self) -> None:
        self.assertEqual(
            _parse_stamina([("417/600", (612, 34, 80, 30))], ref_stamina=52),
            17,
        )
        self.assertEqual(
            _parse_stamina([("452/600", (612, 34, 80, 30))], ref_stamina=60),
            52,
        )
        self.assertEqual(
            _parse_stamina([("43/600", (612, 34, 80, 30))], ref_stamina=10),
            3,
        )
        self.assertEqual(
            _parse_stamina([("4520/600", (612, 34, 90, 30))], ref_stamina=550),
            520,
        )
        # Do not merge lightning-icon "4" at dx < 605 into "17/600"
        self.assertEqual(
            _parse_stamina(
                [("4", (590, 34, 10, 28)), ("17/600", (615, 34, 70, 30))],
                ref_stamina=25,
            ),
            17,
        )
        # Allow legitimate split digit inside digit box (dx >= 605)
        self.assertEqual(
            _parse_stamina(
                [("4", (610, 34, 12, 28)), ("17/600", (626, 34, 70, 30))],
                ref_stamina=420,
            ),
            417,
        )

    def test_verify_stamina_before_stop_ignores_417_spike(self) -> None:
        dummy_frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        sess = _DummySess([dummy_frame, dummy_frame, dummy_frame, dummy_frame])
        ocr_seq = [
            [("17/600", (615, 34, 70, 30))],
            [("417/600", (612, 34, 80, 30))],
            [("17/600", (615, 34, 70, 30))],
        ]
        fake_zjcs = types.ModuleType("zjcs_cli")
        fake_zjcs._is_on_home_screen = lambda _s, _f: True
        fake_zjcs.recover_to_home = lambda _s, timeout_sec=12.0: True

        with (
            mock.patch.dict(sys.modules, {"zjcs_cli": fake_zjcs}),
            mock.patch("world_explorer._ocr", side_effect=ocr_seq),
            mock.patch("world_explorer.time.sleep"),
        ):
            is_low, verified, went_home = _verify_stamina_before_stop(
                sess,
                min_stamina=20,
                last_trusted_stamina=25,
                observed_stam=17,
            )

        self.assertTrue(is_low)
        self.assertEqual(verified, 17)
        self.assertFalse(went_home)

    def test_verify_stamina_37_to_7_checks_home_and_recovers(self) -> None:
        dummy_frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        sess = _DummySess([dummy_frame] * 8)
        ocr_seq = [
            [("7/600", (630, 34, 55, 30))],
            [("7/600", (630, 34, 55, 30))],
            [("7/600", (630, 34, 55, 30))],
            [("家园", (330, 1230, 60, 30))],
            [("家园", (330, 1230, 60, 30))],
            [("37/600", (617, 36, 87, 29))],
            [("37/600", (617, 36, 87, 29))],
        ]
        fake_zjcs = types.ModuleType("zjcs_cli")
        fake_zjcs._is_on_home_screen = lambda _s, _f: True
        fake_zjcs.recover_to_home = lambda _s, timeout_sec=12.0: True

        with (
            mock.patch.dict(sys.modules, {"zjcs_cli": fake_zjcs}),
            mock.patch("world_explorer._ocr", side_effect=ocr_seq),
            mock.patch("world_explorer.time.sleep"),
        ):
            is_low, verified, went_home = _verify_stamina_before_stop(
                sess,
                min_stamina=20,
                last_trusted_stamina=37,
                observed_stam=7,
            )

        self.assertFalse(is_low)
        self.assertEqual(verified, 37)
        self.assertTrue(went_home)

    def test_verify_stamina_37_to_7_stops_when_home_confirms_low(self) -> None:
        dummy_frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        sess = _DummySess([dummy_frame] * 8)
        ocr_seq = [
            [("7/600", (630, 34, 55, 30))],
            [("7/600", (630, 34, 55, 30))],
            [("7/600", (630, 34, 55, 30))],
            [("家园", (330, 1230, 60, 30))],
            [("家园", (330, 1230, 60, 30))],
            [("3/600", (635, 36, 65, 29))],
            [("3/600", (635, 36, 65, 29))],
        ]
        fake_zjcs = types.ModuleType("zjcs_cli")
        fake_zjcs._is_on_home_screen = lambda _s, _f: True
        fake_zjcs.recover_to_home = lambda _s, timeout_sec=12.0: True

        with (
            mock.patch.dict(sys.modules, {"zjcs_cli": fake_zjcs}),
            mock.patch("world_explorer._ocr", side_effect=ocr_seq),
            mock.patch("world_explorer.time.sleep"),
        ):
            is_low, verified, went_home = _verify_stamina_before_stop(
                sess,
                min_stamina=20,
                last_trusted_stamina=37,
                observed_stam=7,
            )

        self.assertTrue(is_low)
        self.assertEqual(verified, 3)
        self.assertTrue(went_home)

    def test_parse_quest_and_progress_blocks_false_4_over_1(self) -> None:
        self.assertEqual(
            _parse_quest_and_progress([("探索哈帕迪五82/100", (30, 980, 220, 30)), ("4/1", (30, 1020, 50, 24))]),
            ("探索哈帕迪五82/100", (82, 100)),
        )
        self.assertEqual(
            _parse_quest_and_progress([("探索哈帕迪五", (30, 980, 180, 30)), ("4/1", (30, 1020, 50, 24))]),
            ("探索哈帕迪五", None),
        )
        self.assertEqual(
            _parse_quest_and_progress([("探索哈帕迪五84/1", (30, 980, 200, 30))]),
            ("探索哈帕迪五84/1", None),
        )
        self.assertEqual(
            _parse_quest_and_progress([("探索哈帕迪五4/10", (30, 980, 200, 30))]),
            ("探索哈帕迪五4/10", None),
        )
        self.assertEqual(
            _parse_quest_and_progress([("探索哈帕迪五100/100", (30, 980, 220, 30))]),
            ("探索哈帕迪五100/100", (100, 100)),
        )
        self.assertEqual(
            _parse_quest_and_progress([("前往神像", (30, 980, 140, 30)), ("3/5", (30, 1020, 60, 24))]),
            ("前往神像", (3, 5)),
        )


if __name__ == "__main__":
    unittest.main()
