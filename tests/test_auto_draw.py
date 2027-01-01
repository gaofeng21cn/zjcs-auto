import unittest

from auto_draw import (
    check_diamonds_status,
    choose_draw_batch,
    diamonds_decreased,
    is_draw_spend_risk,
    matches_wish_pool,
    parse_daily_counter_pair,
    parse_diamond_value,
    parse_diamond_with_precision,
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
        self.assertEqual(parse_diamond_with_precision("1.00万"), (10000.0, 100.0))
        self.assertEqual(parse_diamond_with_precision("1.00亿"), (100000000.0, 1000000.0))
        self.assertEqual(parse_diamond_with_precision("56100"), (56100.0, 1.0))

        # Fail-closed when coarse 万/亿 display resolution > tolerance or OCR is missing/unparseable
        self.assertEqual(check_diamonds_status("1.00万", "1.00万"), "indeterminate")
        self.assertTrue(diamonds_decreased("1.00万", "1.00万"))
        self.assertEqual(check_diamonds_status("5.61万", "5.61万"), "indeterminate")
        self.assertTrue(diamonds_decreased("5.61万", "5.61万"))
        self.assertEqual(check_diamonds_status("1.00亿", "1.00亿"), "indeterminate")
        self.assertTrue(diamonds_decreased("1.00亿", "1.00亿"))
        self.assertEqual(check_diamonds_status(None, "5.00万"), "indeterminate")
        self.assertTrue(diamonds_decreased(None, "5.00万"))
        self.assertEqual(check_diamonds_status("invalid", "5.00万"), "indeterminate")
        self.assertTrue(diamonds_decreased("invalid", "5.00万"))

        # Definite decrease, provable rise, and exact integer comparisons
        self.assertEqual(check_diamonds_status("5.61万", "5.59万"), "decreased")
        self.assertTrue(diamonds_decreased("5.61万", "5.59万"))
        self.assertEqual(check_diamonds_status("5.61万", "5.62万"), "safe")
        self.assertFalse(diamonds_decreased("5.61万", "5.62万"))
        self.assertEqual(check_diamonds_status("56100", "56100"), "safe")
        self.assertFalse(diamonds_decreased("56100", "56100"))
        self.assertEqual(check_diamonds_status("56100", "56080"), "safe")
        self.assertFalse(diamonds_decreased("56100", "56080"))
        self.assertEqual(check_diamonds_status("56100", "56079"), "decreased")
        self.assertTrue(diamonds_decreased("56100", "56079"))
        self.assertEqual(check_diamonds_status("5.61万", "5.61万", tolerance=100.0), "safe")
        self.assertFalse(diamonds_decreased("5.61万", "5.61万", tolerance=100.0))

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

    def test_run_auto_draw_aborts_fail_closed_on_unverifiable_diamonds(self) -> None:
        from pathlib import Path
        import tempfile
        from unittest import mock
        import auto_draw

        class FakeSession:
            address = "127.0.0.1:16384"

        for before, after in (("1.00万", "1.00万"), (None, "5.00万")):
            readings = iter([
                {"diamonds": before, "power": "100"},
                {"diamonds": after, "power": "100"},
                {"diamonds": after, "power": "100"},
            ])
            fake_cli = type("FakeCli", (), {"read_game_stats": staticmethod(lambda sess, go_home_first=False, r=readings: next(r))})
            with tempfile.TemporaryDirectory() as tmp:
                with (
                    mock.patch.dict("sys.modules", {"zjcs_cli": fake_cli}),
                    mock.patch.object(auto_draw, "go_true_home", return_value=True),
                    mock.patch.object(auto_draw, "_draw_gacha") as draw_gacha,
                    mock.patch.object(auto_draw, "_draw_wish") as draw_wish,
                ):
                    stats = auto_draw.run_auto_draw(
                        FakeSession(), targets=["gacha", "wish"], journal_path=Path(tmp) / "quota.json"
                    )
                    self.assertTrue(stats.diamond_abort)
                    self.assertTrue(any(n.startswith("diamond_unverifiable_after:gacha:") for n in stats.notes))
                    draw_gacha.assert_called_once()
                    draw_wish.assert_not_called()

    def test_draw_quota_state_blocks_overflow_past_max_global_count(self) -> None:
        from pathlib import Path
        import tempfile
        from maazjcs.agent.draw_quota_journal import QuotaJournal
        from maazjcs.agent.draw_quota_state import (
            MAX_GLOBAL_COUNT,
            QuotaState,
            begin_draw,
            confirm_draw,
            validate_state,
        )

        # Normal transition up to MAX_GLOBAL_COUNT remains allowed
        s9999 = QuotaState("acc1", "2027-01-01T00:00:00", MAX_GLOBAL_COUNT - 1, {"p1": 0})
        s9999_pending = begin_draw(s9999, "acc1", "2027-01-01T00:00:00", MAX_GLOBAL_COUNT - 1, "p1", 10)
        s10000 = confirm_draw(s9999_pending, MAX_GLOBAL_COUNT)
        validate_state(s10000)
        self.assertEqual(s10000.global_count, MAX_GLOBAL_COUNT)
        self.assertIsNone(s10000.pending_pool)

        # begin_draw refuses global_count == 10000 so journal never persists stuck pending_pool
        with self.assertRaises(ValueError):
            begin_draw(s10000, "acc1", "2027-01-01T00:00:00", MAX_GLOBAL_COUNT, "p1", 10)

        # confirm_draw also refuses producing 10001 even from a pre-existing pending state
        corrupted_pending = QuotaState("acc1", "2027-01-01T00:00:00", MAX_GLOBAL_COUNT, {"p1": 0}, pending_pool="p1")
        with self.assertRaises(ValueError):
            confirm_draw(corrupted_pending, MAX_GLOBAL_COUNT + 1)

        with tempfile.TemporaryDirectory() as tmp:
            journal = QuotaJournal(Path(tmp) / "quota.json")
            with journal.exclusive_run():
                journal._write(s10000)
                with self.assertRaises(ValueError):
                    journal.begin("acc1", "2027-01-01T00:00:00", MAX_GLOBAL_COUNT, "p1", 10)
                self.assertIsNone(journal.read().pending_pool)

    def test_run_auto_draw_forwards_journal_and_persists_begin_confirm(self) -> None:
        from pathlib import Path
        import tempfile
        from unittest import mock
        import auto_draw
        from maazjcs.agent.draw_quota_journal import QuotaJournal

        class FakeSession:
            address = "127.0.0.1:16384"

        fake_cli = type("FakeCli", (), {"read_game_stats": staticmethod(lambda sess, go_home_first=False: {"diamonds": "5000", "power": "100"})})

        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "quota.json"
            journal = QuotaJournal(jpath)
            events: list[str] = []

            # 1. Verify run_auto_draw forwards active_journal into _run_auto_draw_locked and handler
            with (
                mock.patch.dict("sys.modules", {"zjcs_cli": fake_cli}),
                mock.patch.object(auto_draw, "go_true_home", return_value=True),
                mock.patch.object(auto_draw, "_draw_tree") as draw_tree,
            ):
                auto_draw.run_auto_draw(FakeSession(), targets=["tree"], journal=journal)
                self.assertIs(draw_tree.call_args.kwargs["active_journal"], journal)

            # 2. Verify _draw_tree persists begin() BEFORE tap and confirm() after counter +1
            snaps = [
                ("frame", [("幻兽结缘", (200, 100, 120, 30)), ("今日已结缘0/10000次", (240, 960, 220, 28)), ("结缘1次", (220, 1090, 100, 36)), ("结缘10次", (420, 1090, 120, 36))], "幻兽结缘 今日已结缘0/10000次 结缘1次 结缘10次"),
                ("frame", [("幻兽结缘", (200, 100, 120, 30)), ("今日已结缘1/10000次", (240, 960, 220, 28)), ("结缘1次", (220, 1090, 100, 36))], "幻兽结缘 今日已结缘1/10000次 结缘1次"),
                ("frame", [("幻兽结缘", (200, 100, 120, 30)), ("今日已结缘1/10000次", (240, 960, 220, 28))], "幻兽结缘 今日已结缘1/10000次"),
            ]
            snap_iter = iter(snaps)

            def fake_tap(sess, x, y, jitter=2):
                events.append("tap")
                self.assertEqual(journal.read().pending_pool, "tree")

            with (
                journal.exclusive_run(),
                mock.patch.object(auto_draw, "_open_tree_draw", return_value=True),
                mock.patch.object(auto_draw, "_claim_top_left_milestones", return_value=0),
                mock.patch.object(auto_draw, "_claim_bottom_gift_tab", return_value=0),
                mock.patch.object(auto_draw, "_read_tight_draw_balance", side_effect=[5, 0]),
                mock.patch.object(auto_draw, "_snap", side_effect=lambda sess: next(snap_iter)),
                mock.patch.object(auto_draw, "_wait_draw_result_and_return", return_value=True),
                mock.patch.object(auto_draw, "_tap", side_effect=fake_tap),
            ):
                stats = auto_draw.DrawStats()
                auto_draw._draw_tree(FakeSession(), stats, active_journal=journal)
                self.assertEqual(events, ["tap"])
                self.assertEqual(stats.tree_draws, 1)
                final_state = journal.read()
                self.assertEqual(final_state.global_count, 1)
                self.assertEqual(final_state.pool_counts, {"tree": 1})
                self.assertIsNone(final_state.pending_pool)

            # 3. Simulate crash/unconfirmed counter after tap -> pending_pool persists and blocks retry
            crash_path = Path(tmp) / "crash.json"
            crash_journal = QuotaJournal(crash_path)
            crash_snaps = [
                ("frame", [("幻兽结缘", (200, 100, 120, 30)), ("今日已结缘0/10000次", (240, 960, 220, 28)), ("结缘1次", (220, 1090, 100, 36))], "幻兽结缘 今日已结缘0/10000次 结缘1次"),
                ("frame", [("幻兽结缘", (200, 100, 120, 30)), ("今日已结缘0/10000次", (240, 960, 220, 28)), ("结缘1次", (220, 1090, 100, 36))], "幻兽结缘 今日已结缘0/10000次 结缘1次"),
            ]
            with (
                crash_journal.exclusive_run(),
                mock.patch.object(auto_draw, "_open_tree_draw", return_value=True),
                mock.patch.object(auto_draw, "_claim_top_left_milestones", return_value=0),
                mock.patch.object(auto_draw, "_read_tight_draw_balance", return_value=5),
                mock.patch.object(auto_draw, "_snap", side_effect=crash_snaps),
                mock.patch.object(auto_draw, "_wait_draw_result_and_return", return_value=True),
                mock.patch.object(auto_draw, "_tap"),
            ):
                with self.assertRaisesRegex(ValueError, "未能确认"):
                    auto_draw._draw_tree(FakeSession(), auto_draw.DrawStats(), active_journal=crash_journal)
                self.assertEqual(crash_journal.read().pending_pool, "tree")

            with crash_journal.exclusive_run():
                with self.assertRaisesRegex(ValueError, "禁止重试"):
                    auto_draw._journal_prepare_and_begin(
                        crash_journal,
                        FakeSession(),
                        [("今日已结缘0/10000次", (240, 960, 220, 28))],
                        "结缘",
                        "tree",
                    )

            # 4. Verify multi-target run isolates sibling journals for distinct game counters
            multi_path = Path(tmp) / "multi.json"
            multi_journal = QuotaJournal(multi_path)
            seen_journals: dict[str, Path] = {}

            def capture_gacha(sess, stats, *, active_journal=None):
                seen_journals["gacha"] = active_journal.path

            def capture_wish(sess, stats, *, active_journal=None):
                seen_journals["wish"] = active_journal.path

            with (
                mock.patch.dict("sys.modules", {"zjcs_cli": fake_cli}),
                mock.patch.object(auto_draw, "go_true_home", return_value=True),
                mock.patch.object(auto_draw, "_draw_gacha", side_effect=capture_gacha),
                mock.patch.object(auto_draw, "_draw_wish", side_effect=capture_wish),
            ):
                auto_draw.run_auto_draw(FakeSession(), targets=["gacha", "wish"], journal=multi_journal)
                self.assertEqual(seen_journals["gacha"].name, "multi.gacha.json")
                self.assertEqual(seen_journals["wish"].name, "multi.wish.json")

            # 5. Legacy active_journal=None keeps batch=10 without touching journal
            legacy_snaps = [
                ("frame", [("幻兽结缘", (200, 100, 120, 30)), ("结缘10次", (420, 1090, 120, 36)), ("结缘1次", (220, 1090, 100, 36))], "幻兽结缘 结缘10次 结缘1次"),
                ("frame", [("幻兽结缘", (200, 100, 120, 30))], "幻兽结缘"),
            ]
            with (
                mock.patch.object(auto_draw, "_open_tree_draw", return_value=True),
                mock.patch.object(auto_draw, "_claim_top_left_milestones", return_value=0),
                mock.patch.object(auto_draw, "_claim_bottom_gift_tab", return_value=0),
                mock.patch.object(auto_draw, "_read_tight_draw_balance", side_effect=[15, 0]),
                mock.patch.object(auto_draw, "_snap", side_effect=legacy_snaps),
                mock.patch.object(auto_draw, "_wait_draw_result_and_return", return_value=True),
                mock.patch.object(auto_draw, "_tap"),
            ):
                stats = auto_draw.DrawStats()
                auto_draw._draw_tree(FakeSession(), stats, active_journal=None)
                self.assertEqual(stats.tree_draws, 10)


if __name__ == "__main__":
    unittest.main()
