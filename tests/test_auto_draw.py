import unittest

from auto_draw import (
    choose_draw_batch,
    diamonds_decreased,
    is_draw_spend_risk,
    matches_wish_pool,
    parse_daily_counter_pair,
    parse_diamond_value,
    parse_draw_balance_from_ocr,
    parse_merged_left_balance_from_ocr,
    parse_progress_badge,
)


class TestAutoDraw(unittest.TestCase):
    def test_parse_draw_balance_from_ocr_ignores_diamonds_and_requires_unique(self) -> None:
        items = [
            ("244", (516, 40, 46, 26)),
            ("5.61万+", (606, 41, 95, 24)),
            ("151+", (495, 40, 83, 24)),
        ]
        self.assertEqual(parse_draw_balance_from_ocr(items, (460, 28, 578, 76)), None)  # two distinct ints in same ROI
        gacha_items = [("244", (516, 40, 46, 26)), ("5.61万+", (606, 41, 95, 24))]
        self.assertEqual(parse_draw_balance_from_ocr(gacha_items, (460, 28, 578, 76)), 244)
        self.assertIsNone(parse_draw_balance_from_ocr(gacha_items, (580, 28, 705, 76)))
        wish_adv = [("56", (647, 40, 37, 26))]
        self.assertEqual(parse_draw_balance_from_ocr(wish_adv, (600, 28, 708, 76)), 56)
        tree_tight = [("220✨", (489, 41, 68, 24))]
        self.assertEqual(parse_draw_balance_from_ocr(tree_tight, (477, 26, 575, 80)), 220)

    def test_choose_draw_batch_prefers_largest_affordable_and_respects_cap(self) -> None:
        self.assertEqual(choose_draw_batch(244, 10, [10, 1]), 10)
        self.assertEqual(choose_draw_batch(94, 10, [10, 1]), 1)
        self.assertIsNone(choose_draw_batch(7, 10, [10, 1]))
        self.assertEqual(choose_draw_batch(151, 1, [100, 10, 1]), 100)
        self.assertEqual(choose_draw_batch(131, 25, [10, 1]), 1)
        self.assertIsNone(choose_draw_batch(24, 25, [10, 1]))
        self.assertEqual(choose_draw_batch(221, 1, [100, 10, 1], remaining_daily_cap=5), 1)
        self.assertIsNone(choose_draw_batch(221, 1, [100, 10, 1], remaining_daily_cap=0))

    def test_parse_progress_and_daily_counter(self) -> None:
        self.assertEqual(parse_progress_badge([("7/5", (79, 254, 53, 30))]), (7, 5))
        self.assertEqual(parse_progress_badge([("233/50", (58, 262, 82, 28))]), (233, 50))
        self.assertIsNone(parse_progress_badge([("244/10", (272, 996, 48, 9))]))
        self.assertEqual(
            parse_daily_counter_pair([("今日已结缘0/10000次", (248, 961, 221, 28))], "结缘"),
            (0, 10000),
        )

    def test_is_draw_spend_risk_blocks_diamond_and_purchase_modals(self) -> None:
        self.assertTrue(
            is_draw_spend_risk(
                [("是否消耗200星钻补足抽卡", (180, 480, 360, 40)), ("确定", (420, 760, 120, 50))],
                "是否消耗200星钻补足抽卡 确定",
            )
        )
        self.assertTrue(
            is_draw_spend_risk(
                [("结缘绳不足", (240, 480, 200, 40)), ("取消", (140, 760, 110, 50)), ("确认", (420, 760, 110, 50))],
                "结缘绳不足 取消 确认",
            )
        )
        self.assertFalse(
            is_draw_spend_risk(
                [("今日已祈愿230/10000次", (235, 809, 248, 28)), ("祈愿100次", (497, 962, 118, 32))],
                "今日已祈愿230/10000次 祈愿100次",
            )
        )
        self.assertFalse(
            is_draw_spend_risk(
                [("5.65万", (603, 41, 95, 24)), ("累计常驻祈愿次数", (172, 138, 194, 27))],
                "5.65万 累计常驻祈愿次数",
            )
        )
        # Misread skill fragment quantity '×30' -> '￥30' on result grid without purchase context
        self.assertFalse(
            is_draw_spend_risk(
                [("红莲战意碎片", (160, 420, 120, 28)), ("￥30", (200, 460, 45, 24)), ("四方斩", (380, 420, 90, 28))],
                "红莲战意碎片 绝影终结 ￥30 四方斩 点击空白处关闭",
            )
        )
        # Real currency price with purchase/decimal context must still be blocked
        self.assertTrue(
            is_draw_spend_risk(
                [("特惠礼包", (260, 400, 180, 32)), ("￥30", (310, 620, 70, 30)), ("购买", (300, 750, 120, 44))],
                "特惠礼包 ￥30 购买",
            )
        )
        self.assertTrue(is_draw_spend_risk([("¥6.00", (300, 620, 90, 30))], "¥6.00"))

    def test_diamond_drop_detection(self) -> None:
        self.assertEqual(parse_diamond_value("5.61万"), 56100.0)
        self.assertFalse(diamonds_decreased("5.61万", "5.61万"))
        self.assertFalse(diamonds_decreased("5.61万", "5.62万"))
        self.assertTrue(diamonds_decreased("5.61万", "5.59万"))

    def test_matches_wish_pool_unambiguous(self) -> None:
        adv_text = "高阶祈愿 再祈愿58次必出传说技能 必出破晓狂刃职业技能与碎片"
        reg_text = "常驻祈愿 再祈愿30次必出传说技能 今日已祈愿233/10000次"
        fri_text = "友情祈愿 消耗友情币祈愿 今日已祈愿0/10000次"

        self.assertTrue(matches_wish_pool(adv_text, "advanced"))
        self.assertFalse(matches_wish_pool(adv_text, "regular"))
        self.assertFalse(matches_wish_pool(adv_text, "friend"))

        self.assertTrue(matches_wish_pool(reg_text, "regular"))
        self.assertFalse(matches_wish_pool(reg_text, "advanced"))
        self.assertFalse(matches_wish_pool(reg_text, "friend"))

        self.assertTrue(matches_wish_pool(fri_text, "friend"))
        self.assertFalse(matches_wish_pool(fri_text, "regular"))
        self.assertFalse(matches_wish_pool(fri_text, "advanced"))

    def test_parse_merged_left_balance_from_ocr(self) -> None:
        items = [("祈愿", (34, 30, 75, 42)), ("71✨5.65万✨", (483, 40, 218, 26))]
        self.assertEqual(parse_merged_left_balance_from_ocr(items), 71)
        # Never parse standalone diamond text as draw balance
        self.assertIsNone(parse_merged_left_balance_from_ocr([("5.65万+", (590, 40, 100, 26))]))

    def test_run_auto_draw_enforces_exclusive_quota_journal_lock(self) -> None:
        from pathlib import Path
        import tempfile
        from unittest import mock
        import auto_draw
        from maazjcs.agent.draw_quota_journal import QuotaJournal

        class FakeSession:
            address = "127.0.0.1:16384"

        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "quota.json"
            journal_a = QuotaJournal(jpath)
            journal_b = QuotaJournal(jpath)

            # While journal_a holds exclusive_run, concurrent run_auto_draw on same journal fails closed before touching home/UI
            with journal_a.exclusive_run():
                with mock.patch.object(auto_draw, "go_true_home") as go_home:
                    with self.assertRaisesRegex(ValueError, "禁止并发抽取"):
                        auto_draw.run_auto_draw(FakeSession(), targets=[], journal=journal_b)
                    go_home.assert_not_called()

            # Once lock is released, run_auto_draw acquires lock cleanly and completes
            fake_cli = type("FakeCli", (), {"read_game_stats": staticmethod(lambda sess, go_home_first=False: {"diamonds": "5.61万", "power": "100"})})
            with (
                mock.patch.dict("sys.modules", {"zjcs_cli": fake_cli}),
                mock.patch.object(auto_draw, "go_true_home", return_value=True),
            ):
                stats = auto_draw.run_auto_draw(FakeSession(), targets=["noop"], journal_path=jpath)
                self.assertFalse(stats.diamond_abort)
                self.assertIn("unknown_target:noop", stats.notes)


if __name__ == "__main__":
    unittest.main()
