import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from local_vlm_rescue import (
    RescueDecision,
    VlmRescueConfig,
    check_vlm_health,
    ensure_vlm_ready,
    has_spend_risk,
    is_safe_fox_puzzle_solve,
    load_vlm_rescue_config,
    parse_vlm_reply,
    request_vlm_rescue,
    validate_rescue_decision,
)


class TestLocalVlmRescue(unittest.TestCase):
    def test_parse_vlm_reply_with_think_and_fence_norm1000(self) -> None:
        raw = (
            "<think>先观察弹窗，确定按钮在底部居中</think>\n"
            "```json\n"
            '{"reason":"点击激活按钮","action":"tap","x":500,"y":750,"spend_risk":false}\n'
            "```"
        )
        dec = parse_vlm_reply(raw, coord_mode="norm1000", width=720, height=1280)
        self.assertIsNotNone(dec)
        assert dec is not None
        self.assertEqual(dec.action, "tap")
        self.assertEqual(dec.x, 360)
        self.assertEqual(dec.y, 960)
        self.assertFalse(dec.spend_risk)
        self.assertEqual(dec.reason, "点击激活按钮")

    def test_parse_vlm_reply_pixel_and_clamp_and_coordinate_alias(self) -> None:
        raw = '{"reason":"滑动绕开障碍","action":"swipe","coordinate":[900,-10],"end_point":[100,1500]}'
        dec = parse_vlm_reply(raw, coord_mode="pixel", width=720, height=1280)
        self.assertIsNotNone(dec)
        assert dec is not None
        self.assertEqual(dec.action, "swipe")
        self.assertEqual((dec.x, dec.y), (719, 0))
        self.assertEqual((dec.x2, dec.y2), (100, 1279))

    def test_parse_invalid_reply_fail_open_none(self) -> None:
        self.assertIsNone(parse_vlm_reply("not json at all"))
        self.assertIsNone(parse_vlm_reply('{"action":"tap","reason":"missing xy"}'))

    def test_parse_repairs_missing_opening_quote_on_key(self) -> None:
        raw = '{"reason":"点草地绕行","action":"tap","x":650, y":450}'
        dec = parse_vlm_reply(raw, coord_mode="norm1000", width=720, height=1280)
        self.assertIsNotNone(dec)
        assert dec is not None
        self.assertEqual((dec.action, dec.x, dec.y), ("tap", 468, 576))

    def test_parse_repairs_shared_ore_malformed_json_variants(self) -> None:
        cases = [
            '{"reason":"点击共享矿石","action":"tap","x":499,638,"spend_risk":false}',
            '{"reason":"点击共享矿石","action":"tap","x":499,638,"y":638,"spend_risk":false}',
            '{"reason":"点击[共享矿石]","action":"tap","x":499,638,"y":638]',
            '{"reason":"点击共享矿石","action":"tap","x":499,638]',
            '{"reason":"点击共享矿石","action":"tap","x":499,638],"spend_risk":false}',
            '{"reason":"点击共享矿石","action":"tap","x":[499,638],"spend_risk":false}',
            '{"reason":"点击共享矿石","action":"tap","x":499,638, y":638,"spend_risk":false}',
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                dec = parse_vlm_reply(raw, coord_mode="norm1000", width=720, height=1280)
                self.assertIsNotNone(dec)
                assert dec is not None
                self.assertEqual((dec.action, dec.x, dec.y), ("tap", 359, 817))

    def test_parse_repairs_swipe_missing_y_keys_and_trailing_bracket(self) -> None:
        raw = '{"reason":"拖拽视野","action":"swipe","x":500,600,"x2":250,400]'
        dec = parse_vlm_reply(raw, coord_mode="norm1000", width=720, height=1280)
        self.assertIsNotNone(dec)
        assert dec is not None
        self.assertEqual((dec.action, dec.x, dec.y, dec.x2, dec.y2), ("swipe", 360, 768, 180, 512))

    def test_validate_blocks_rmb_and_diamond_spend(self) -> None:
        ocr = [
            ("超值礼包 ¥30", (200, 400, 320, 60)),
            ("立即购买", (280, 760, 160, 60)),
            ("取消", (110, 760, 120, 60)),
        ]
        dec = RescueDecision(action="tap", x=360, y=790, reason="点击购买", spend_risk=False)
        safe_dec, blocked, reason = validate_rescue_decision(
            dec,
            ocr_items=ocr,
            full_joined="超值礼包 ¥30 立即购买 取消",
            center_joined="超值礼包 ¥30 立即购买 取消",
            trigger="unknown_popup",
        )
        self.assertTrue(blocked)
        self.assertIn("rmb", reason)
        self.assertEqual((safe_dec.action, safe_dec.x, safe_dec.y), ("tap", 170, 790))

    def test_validate_blocks_diamond_time_crystal_and_orange_decompose(self) -> None:
        ocr = [
            ("是否消耗 200 星钻 加速？", (160, 480, 400, 50)),
            ("确定", (420, 760, 150, 60)),
        ]
        dec = RescueDecision(action="tap", x=480, y=790, reason="点确定", spend_risk=False)
        safe_dec, blocked, _ = validate_rescue_decision(
            dec,
            ocr_items=ocr,
            full_joined="是否消耗 200 星钻 加速？ 确定",
            center_joined="是否消耗 200 星钻 加速？ 确定",
            trigger="unknown_popup",
        )
        self.assertTrue(blocked)
        self.assertEqual(safe_dec.action, "dismiss")

        # Orange gear decompose near tap
        ocr_orange = [("确定分解橙色装备", (240, 740, 240, 60))]
        _, blocked_o, _ = validate_rescue_decision(
            RescueDecision(action="tap", x=350, y=770, reason="分解"),
            ocr_items=ocr_orange,
            full_joined="确定分解橙色装备",
            center_joined="确定分解橙色装备",
            trigger="unknown_popup",
        )
        self.assertTrue(blocked_o)

    def test_validate_allows_safe_fox_puzzle_and_blocks_rmb_fox(self) -> None:
        self.assertTrue(is_safe_fox_puzzle_solve("菲涅克 能量回路 使用圣金甲虫自动解谜 确定"))
        self.assertFalse(is_safe_fox_puzzle_solve("购买圣金甲虫礼包 ¥6 去充值"))

        ocr = [("自动解谜", (280, 760, 160, 60)), ("消耗1个圣金甲虫", (240, 640, 240, 40))]
        dec = RescueDecision(action="tap", x=360, y=790, reason="自动解谜", spend_risk=False)
        safe_dec, blocked, reason = validate_rescue_decision(
            dec,
            ocr_items=ocr,
            full_joined="自动解谜 消耗1个圣金甲虫",
            center_joined="自动解谜 消耗1个圣金甲虫",
            trigger="unknown_popup",
        )
        self.assertFalse(blocked, msg=reason)
        self.assertEqual((safe_dec.x, safe_dec.y), (360, 790))

    def test_validate_blocks_walk_top_and_bottom_bars(self) -> None:
        _, blocked_top, reason_top = validate_rescue_decision(
            RescueDecision(action="tap", x=450, y=50, reason="点顶栏"),
            ocr_items=[],
            full_joined="",
            center_joined="",
            trigger="stuck_moves",
        )
        self.assertTrue(blocked_top)
        self.assertEqual(reason_top, "walk_top_currency_bar")

        _, blocked_bot, reason_bot = validate_rescue_decision(
            RescueDecision(action="tap", x=420, y=1230, reason="点商城"),
            ocr_items=[],
            full_joined="",
            center_joined="",
            trigger="coords_none",
        )
        self.assertTrue(blocked_bot)
        self.assertEqual(reason_bot, "walk_bottom_menu_bar")

        # Return button near (79, 1218) is permitted
        _, blocked_back, _ = validate_rescue_decision(
            RescueDecision(action="tap", x=79, y=1218, reason="点返回"),
            ocr_items=[],
            full_joined="",
            center_joined="",
            trigger="coords_none",
        )
        self.assertFalse(blocked_back)

        _, blocked_mini, reason_mini = validate_rescue_decision(
            RescueDecision(action="tap", x=578, y=271, reason="点右上"),
            ocr_items=[],
            full_joined="",
            center_joined="",
            trigger="coords_none",
        )
        self.assertTrue(blocked_mini)
        self.assertEqual(reason_mini, "walk_top_right_minimap")

    def test_health_and_request_fail_open_when_unreachable(self) -> None:
        cfg = VlmRescueConfig(enabled=True, base_url="http://127.0.0.1:59999/v1", timeout_sec=0.5)
        ok, msg = check_vlm_health(cfg, timeout_sec=0.5)
        self.assertFalse(ok)
        self.assertTrue(len(msg) > 0)

        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        self.assertIsNone(request_vlm_rescue(frame, trigger="stuck_moves", cfg=cfg))

    def test_load_vlm_rescue_config_overrides(self) -> None:
        with mock.patch.dict(
            "os.environ",
            {"ZJCS_VLM_URL": "http://10.0.0.5:8095/v1", "ZJCS_VLM_COORD_MODE": "pixel"},
            clear=False,
        ):
            cfg = load_vlm_rescue_config(Path("/nonexistent/profile.json"), enabled=True, model="M2")
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.base_url, "http://10.0.0.5:8095/v1")
        self.assertEqual(cfg.model, "M2")
        self.assertEqual(cfg.coord_mode, "pixel")
        self.assertTrue(has_spend_risk("每日首充礼包"))

    def test_load_vlm_rescue_config_merges_profile_local_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "profile.json").write_text(
                json.dumps({"vlm_rescue": {"base_url": "http://10.0.0.1:8095/v1", "timeout_sec": 15}}),
                encoding="utf-8",
            )
            (root / "profile.local.json").write_text(
                json.dumps({"vlm_rescue": {"wake_cmd": "echo wake-now", "wake_timeout_sec": 75}}),
                encoding="utf-8",
            )
            with mock.patch.dict("os.environ", {"ZJCS_VLM_WAKE_CMD": ""}, clear=False):
                cfg = load_vlm_rescue_config(root / "profile.json", enabled=True)
            self.assertEqual(cfg.base_url, "http://10.0.0.1:8095/v1")
            self.assertEqual(cfg.wake_cmd, "echo wake-now")
            self.assertEqual(cfg.wake_timeout_sec, 75.0)

    def test_ensure_vlm_ready_wakes_and_polls_until_healthy(self) -> None:
        cfg = VlmRescueConfig(enabled=True, wake_cmd="echo wake", wake_timeout_sec=5.0)
        health_seq = [(False, "offline"), (False, "booting"), (True, "ok models=['M']")]
        with (
            mock.patch("local_vlm_rescue.check_vlm_health", side_effect=health_seq) as m_health,
            mock.patch("local_vlm_rescue.subprocess.run") as m_run,
            mock.patch("local_vlm_rescue.time.sleep") as m_sleep,
        ):
            m_run.return_value = mock.Mock(returncode=0, stdout="WAKE_OK", stderr="")
            ok, msg = ensure_vlm_ready(cfg, poll_interval_sec=0.05)
        self.assertTrue(ok)
        self.assertIn("woke in", msg)
        m_run.assert_called_once()
        self.assertEqual(m_health.call_count, 3)
        self.assertEqual(m_sleep.call_count, 1)

    def test_ensure_vlm_ready_fail_open_on_wake_failure(self) -> None:
        cfg = VlmRescueConfig(enabled=True, wake_cmd="false", wake_timeout_sec=0.1)
        with (
            mock.patch("local_vlm_rescue.check_vlm_health", return_value=(False, "still down")),
            mock.patch("local_vlm_rescue.subprocess.run", side_effect=RuntimeError("boom")),
        ):
            ok, msg = ensure_vlm_ready(cfg, poll_interval_sec=0.05)
        self.assertFalse(ok)
        self.assertIn("wake timeout", msg)


if __name__ == "__main__":
    unittest.main()
