#!/usr/bin/env python3
"""Zero-diamond, zero-RMB auto-draw engine for 《杖剑传说》 (gacha / wish / tree)."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
import math
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

from auto_upgrade import (
    _click_leave,
    _dismiss_reward_popups,
    _snap,
    _tap,
    go_true_home,
)
from local_vlm_rescue import STRICT_FORBIDDEN_SPEND_KEYWORDS

if TYPE_CHECKING:
    from zjcs_cli import MaaSession

DRAW_SPEND_BLOCK_KEYWORDS = STRICT_FORBIDDEN_SPEND_KEYWORDS + (
    "时间结晶",
    "快捷购买",
    "快速购买",
    "是否购买",
    "是否消耗",
    "花费",
    "补齐",
    "补足",
    "去充值",
    "立即购买",
)

DRAW_SHORTAGE_PROMPT_KEYWORDS = (
    "去获取",
    "前往获取",
    "获取途径",
    "余额不足",
    "道具不足",
    "券不足",
    "星钻不足",
    "结缘绳不足",
)

TIGHT_BAL_LEFT_ROI = [478, 30, 68, 46]
TIGHT_BAL_RIGHT_ROI = [628, 30, 82, 46]

GACHA_POOLS = [
    ("blue", "国度蓝券", (159, 964), "daily_draw/gacha_blue_selected.png", [85, 840, 150, 130]),
    ("purple", "国度紫券", (293, 964), "daily_draw/gacha_purple_selected.png", [227, 840, 133, 130]),
    ("orange", "国度橙券", (427, 964), "daily_draw/gacha_orange_selected.png", [361, 840, 133, 130]),
    ("gold", "国度金券", (561, 964), "daily_draw/gacha_gold_selected.png", [493, 840, 133, 130]),
]

ELEMENT_POOLS = [
    ("风元素", (150, 530)),
    ("水元素", (360, 530)),
    ("火元素", (570, 530)),
    ("光元素", (255, 840)),
    ("暗元素", (465, 840)),
]


@dataclass
class DrawStats:
    before_stats: dict[str, Any] = field(default_factory=dict)
    after_stats: dict[str, Any] = field(default_factory=dict)
    gacha_draws: dict[str, int] = field(
        default_factory=lambda: {"blue": 0, "purple": 0, "orange": 0, "gold": 0, "element": 0}
    )
    wish_draws: dict[str, int] = field(
        default_factory=lambda: {"advanced": 0, "regular": 0, "friend": 0}
    )
    tree_draws: int = 0
    milestone_claims: int = 0
    gift_claims: int = 0
    spend_guards_triggered: int = 0
    diamond_abort: bool = False
    notes: list[str] = field(default_factory=list)


def parse_diamond_with_precision(raw: str | None) -> tuple[float, float] | None:
    """Parse diamond string into (numeric_value, display_resolution_step)."""
    if not raw or not isinstance(raw, str):
        return None
    clean = raw.strip().replace(",", "").replace(" ", "")
    m = re.search(r"(\d+)(?:\.(\d+))?\s*(万|亿)?", clean)
    if not m:
        return None
    whole, frac, unit = m.group(1), m.group(2) or "", m.group(3)
    scale = 10000.0 if unit == "万" else 100000000.0 if unit == "亿" else 1.0
    val = float(f"{whole}.{frac}" if frac else whole) * scale
    step = (10.0 ** (-len(frac))) * scale
    if not (math.isfinite(val) and math.isfinite(step)):
        return None
    return val, step


def parse_diamond_value(raw: str | None) -> float | None:
    """Parse diamond string like '5.61万' or '56100' into numeric amount."""
    parsed = parse_diamond_with_precision(raw)
    return parsed[0] if parsed is not None else None


def check_diamonds_status(
    before_raw: str | None,
    after_raw: str | None,
    tolerance: float = 20.0,
) -> str:
    """Classify diamond change as 'safe', 'decreased', or 'indeterminate' (fail-closed)."""
    b_parsed = parse_diamond_with_precision(before_raw)
    a_parsed = parse_diamond_with_precision(after_raw)
    if b_parsed is None or a_parsed is None or not math.isfinite(tolerance) or tolerance < 0:
        return "indeterminate"
    b_val, b_step = b_parsed
    a_val, a_step = a_parsed
    if (b_val - a_val) > tolerance:
        return "decreased"
    min_resolution = max(b_step, a_step)
    # Coarser display units (e.g. '1.00万' step=100, '1.00亿' step=1e6) hide drops > tolerance
    # unless the displayed reading rose by at least one full resolution step.
    if min_resolution > tolerance and (a_val - b_val) < min_resolution:
        return "indeterminate"
    return "safe"


def diamonds_decreased(before_raw: str | None, after_raw: str | None, tolerance: float = 20.0) -> bool:
    """Fail-closed check: return True if diamonds decreased or safety cannot be proven."""
    return check_diamonds_status(before_raw, after_raw, tolerance=tolerance) != "safe"


def parse_draw_balance_from_ocr(
    items: list[tuple[str, tuple[int, int, int, int]]],
    roi: tuple[int, int, int, int],
) -> int | None:
    """Parse a non-diamond integer ticket/token balance strictly inside ROI (x1, y1, x2, y2)."""
    x1, y1, x2, y2 = roi
    candidates: set[int] = set()
    for txt, (bx, by, bw, bh) in items:
        cx = bx + bw // 2
        cy = by + bh // 2
        if not (x1 <= cx <= x2 and y1 <= cy <= y2):
            continue
        cleaned = txt.strip().replace(" ", "").rstrip("+✨")
        if not cleaned or any(u in cleaned for u in ("万", "亿", ".", "/", "／")):
            continue
        if re.fullmatch(r"\d{1,6}", cleaned):
            candidates.add(int(cleaned))
    if len(candidates) != 1:
        return None
    return candidates.pop()


def parse_merged_left_balance_from_ocr(
    items: list[tuple[str, tuple[int, int, int, int]]],
) -> int | None:
    """Safely extract left draw balance when OCR merges '71✨5.65万✨' across the top bar."""
    matches: set[int] = set()
    for txt, (bx, by, bw, bh) in items:
        if not (468 <= bx <= 535 and 24 <= by <= 76 and bw >= 120):
            continue
        clean = txt.strip().replace(" ", "")
        m = re.match(r"^(\d{1,5})[✨+]+\d+(?:\.\d+)?[万亿]", clean)
        if m:
            matches.add(int(m.group(1)))
    if len(matches) != 1:
        return None
    return matches.pop()


def _read_tight_draw_balance(
    sess: "MaaSession",
    frame: np.ndarray | None,
    items: list[tuple[str, tuple[int, int, int, int]]],
    tight_roi: list[int],
) -> int | None:
    """Read draw balance cleanly: prefer uncropped merged top-bar pattern for left boxes, then tight ROI."""
    from world_explorer import _ocr

    if tight_roi == TIGHT_BAL_LEFT_ROI:
        merged = parse_merged_left_balance_from_ocr(items)
        if merged is not None:
            return merged

    x, y, w, h = tight_roi
    bounds = (x - 8, y - 4, x + w + 12, y + h + 4)
    val = parse_draw_balance_from_ocr(items, bounds)
    if val is not None:
        return val
    if frame is not None:
        t_items = _ocr(sess, frame, roi=tight_roi)
        val = parse_draw_balance_from_ocr(t_items, bounds)
        if val is not None:
            return val
    return None


def _parse_gacha_card_balance(
    items: list[tuple[str, tuple[int, int, int, int]]],
    card_center_x: int,
) -> int | None:
    """Parse '14/10' style balance under a selected country gacha card as secondary check."""
    for txt, (bx, by, bw, bh) in items:
        cx = bx + bw // 2
        cy = by + bh // 2
        if abs(cx - card_center_x) <= 65 and 950 <= cy <= 1030:
            m = re.fullmatch(r"(\d{1,5})\s*[/／]\s*10", txt.strip().replace(" ", ""))
            if m:
                return int(m.group(1))
    return None


def parse_progress_badge(
    items: list[tuple[str, tuple[int, int, int, int]]],
) -> tuple[int, int] | None:
    """Parse top-left progress badge like '7/5' or '233/50' around x<=160, 210<=y<=295."""
    for txt, (bx, by, bw, bh) in items:
        cx, cy = bx + bw // 2, by + bh // 2
        if cx <= 165 and 210 <= cy <= 300:
            cleaned = re.sub(r"[^\d/／]", "", txt)
            m = re.search(r"(\d{1,4})[/／](\d{1,4})", cleaned)
            if m:
                cur, cap = int(m.group(1)), int(m.group(2))
                if cap > 0:
                    return cur, cap
    return None


def parse_daily_counter_pair(
    items: list[tuple[str, tuple[int, int, int, int]]],
    activity_keyword: str,
) -> tuple[int, int] | None:
    """Parse '今日已<活动>X/10000次' counter."""
    for txt, (_, by, _, _) in items:
        if by >= 650 and activity_keyword in txt:
            m = re.search(r"(\d{1,5})\s*[/／]\s*(\d{1,5})", txt.replace(" ", ""))
            if m:
                return int(m.group(1)), int(m.group(2))
    return None


def choose_draw_batch(
    balance: int | None,
    unit_cost: int,
    available_batches: list[int],
    remaining_daily_cap: int | None = None,
) -> int | None:
    """Choose largest affordable batch size from available_batches, or None if unaffordable."""
    if balance is None or unit_cost <= 0 or balance < unit_cost:
        return None
    max_by_balance = balance // unit_cost
    cap_limit = max_by_balance if remaining_daily_cap is None else min(max_by_balance, max(0, remaining_daily_cap))
    if cap_limit <= 0:
        return None
    for b in sorted(available_batches, reverse=True):
        if b > 0 and cap_limit >= b:
            return b
    return None


CURRENCY_CONTEXT_KEYWORDS = (
    "购买",
    "充值",
    "支付",
    "礼包",
    "特惠",
    "限购",
    "月卡",
    "基金",
    "首充",
    "订单",
    "确定",
    "确认",
    "取消",
    "RMB",
    "商店",
    "续费",
)


def is_draw_spend_risk(items: list[tuple[str, tuple[int, int, int, int]]], joined: str) -> bool:
    """Detect centered purchase/diamond/time-crystal confirmation modals on draw screens."""
    # Decimal prices (¥6.00) or currency symbol paired with purchase/dialog context are strictly blocked.
    if re.search(r"[¥￥]\s*\d+\.\d{1,2}", joined):
        return True
    if re.search(r"[¥￥]\s*\d+", joined) and any(k in joined for k in CURRENCY_CONTEXT_KEYWORDS):
        return True
    # Only scan modal/center region (excludes top HUD y<180, pool cards y>920, bottom tabs y>1140)
    modal_items = [(t, (bx, by, bw, bh)) for t, (bx, by, bw, bh) in items if 180 <= by <= 940 and 40 <= bx <= 680]
    modal_joined = " ".join(t for t, _ in modal_items)
    if any(kw in modal_joined for kw in DRAW_SPEND_BLOCK_KEYWORDS):
        return True
    has_cancel = any(t in ("取消", "暂不", "关闭") and 320 <= by <= 940 for t, (_, by, _, _) in modal_items)
    has_confirm = any(t in ("确定", "确认", "购买", "去购买") and 320 <= by <= 940 for t, (_, by, _, _) in modal_items)
    if any(kw in modal_joined for kw in DRAW_SHORTAGE_PROMPT_KEYWORDS) and (has_cancel or has_confirm):
        return True
    if has_cancel and has_confirm:
        return True
    return False


def _dismiss_draw_spend_guard(
    sess: "MaaSession",
    items: list[tuple[str, tuple[int, int, int, int]]],
    joined: str,
    stats: DrawStats,
    label: str,
) -> bool:
    if not is_draw_spend_risk(items, joined):
        return False
    stats.spend_guards_triggered += 1
    stats.notes.append(f"spend_guard:{label}")
    cancel_btn = next(
        ((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t in ("取消", "关闭", "暂不") and y >= 300),
        None,
    )
    modal_preview = [t for t, (_, by, _, _) in items if 180 <= by <= 940][:8]
    _tap(sess, *(cancel_btn or (360, 80)), jitter=2)
    time.sleep(0.8)
    print(f"[AutoDraw] SPEND GUARD triggered at {label} ({modal_preview}) -> aborted pool safely", flush=True)
    return True


def _measure_home_shift(before: np.ndarray, after: np.ndarray, swipe_dx: int) -> int | None:
    expected = int(swipe_dx * 1.85)
    tol = max(25, int(abs(expected) * 0.45))
    shifts: list[int] = []
    for y in (748, 780, 805, 850, 885, 918):
        for x in (240, 310, 380, 450, 520):
            left = max(18, x + expected - tol)
            right = min(680, x + expected + tol + 100)
            if right - left < 108:
                continue
            patch = before[y : y + 46, x : x + 100, :3]
            if patch.std() < 15:
                continue
            search = after[y - 16 : y + 62, left:right, :3]
            if search.shape[0] < 46 or search.shape[1] < 100:
                continue
            _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED))
            shift = left + u - x
            if score >= 0.80 and abs(v - 16) <= 14 and shift * swipe_dx > 0:
                shifts.append(shift)
    if not shifts:
        return None
    return round(float(np.median(shifts)))


def _swipe_home_to_left_edge(sess: "MaaSession") -> np.ndarray | None:
    from world_explorer import _template_match

    for _ in range(10):
        f = sess.controller.post_screencap().wait().get()
        if f is None:
            return None
        hit = _template_match(
            sess,
            f,
            ["furniture/airship1.png", "furniture/airship2.png", "furniture/airship3.png"],
            roi=[324, 650, 360, 290],
            threshold=0.72,
        )
        if hit and 330 <= hit[0] <= 365:
            return f
        sess.controller.post_swipe(220, 500, 480, 500, 350).wait()
        time.sleep(0.8)
    return sess.controller.post_screencap().wait().get()


def _open_home_building(
    sess: "MaaSession",
    *,
    world_xy: tuple[int, int] | None,
    templates: list[str] | None,
    expected_words: tuple[str, ...],
    y_offset: int = 0,
) -> bool:
    from world_explorer import _template_match

    if not go_true_home(sess):
        return False

    # 1. Try world_x coordinate navigation first when available
    if world_xy is not None:
        target_x, target_y = world_xy
        f = _swipe_home_to_left_edge(sess)
        offset = 0
        for _ in range(18):
            if f is None:
                break
            x = target_x + offset
            if 145 <= x <= 555:
                _tap(sess, x, target_y, jitter=2)
                time.sleep(2.0)
                _, items, joined = _snap(sess)
                if any(w in joined for w in expected_words):
                    return True
                go_true_home(sess)
                break
            sess.controller.post_swipe(415, 500, 305, 500, 350).wait()
            time.sleep(0.75)
            f_next = sess.controller.post_screencap().wait().get()
            if f_next is None:
                break
            mv = _measure_home_shift(f, f_next, -110)
            offset += mv if mv is not None else -205
            f = f_next

    # 2. Fallback: left-to-right scan via TemplateMatch
    if templates:
        if not go_true_home(sess):
            return False
        _swipe_home_to_left_edge(sess)
        for _ in range(18):
            f = sess.controller.post_screencap().wait().get()
            if f is None:
                break
            hit = _template_match(sess, f, templates, roi=[0, 400, 720, 600], threshold=0.52)
            if hit:
                tx = hit[0] + hit[2] // 2
                ty = hit[1] + hit[3] // 2 + y_offset
                if 70 <= tx <= 620 and 380 <= ty <= 920:
                    _tap(sess, tx, ty, jitter=2)
                    time.sleep(2.0)
                    _, items, joined = _snap(sess)
                    if any(w in joined for w in expected_words):
                        return True
                    go_true_home(sess)
            sess.controller.post_swipe(450, 500, 220, 500, 350).wait()
            time.sleep(0.75)
    return False


def _claim_top_left_milestones(
    sess: "MaaSession",
    stats: DrawStats,
    label: str,
    max_claims: int = 12,
) -> int:
    claimed = 0
    for _ in range(max_claims):
        _, items, joined = _snap(sess)
        if _dismiss_draw_spend_guard(sess, items, joined, stats, f"{label}_milestone"):
            break
        badge = parse_progress_badge(items)
        if not badge or badge[0] < badge[1]:
            break
        _tap(sess, 86, 185, jitter=2)
        time.sleep(1.1)
        _, m_items, m_joined = _snap(sess)
        if _dismiss_draw_spend_guard(sess, m_items, m_joined, stats, f"{label}_milestone_after"):
            break
        if any(k in m_joined for k in ("点击空白处关闭", "恭喜获得", "获得奖励")):
            _dismiss_reward_popups(sess, max_tries=3)
            claimed += 1
            stats.milestone_claims += 1
        elif any(k in m_joined for k in ("领取", "确定")) and not is_draw_spend_risk(m_items, m_joined):
            btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in m_items if t in ("领取", "确定") and y >= 400), None)
            if btn:
                _tap(sess, *btn)
                time.sleep(0.9)
                _dismiss_reward_popups(sess, max_tries=2)
                claimed += 1
                stats.milestone_claims += 1
            else:
                break
        else:
            break
    if claimed:
        print(f"[AutoDraw:{label}] Claimed {claimed} progress milestone(s)", flush=True)
    return claimed


def _claim_bottom_gift_tab(
    sess: "MaaSession",
    stats: DrawStats,
    label: str,
) -> int:
    """Click bottom-right '馈赠' tab (612, 1216) and claim free rewards; NEVER click '兑换' (428, 1216)."""
    _, items, _ = _snap(sess)
    gift_tab = next(
        ((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "馈赠" in t and y > 1150 and x > 500),
        (612, 1216),
    )
    _tap(sess, *gift_tab, jitter=2)
    time.sleep(1.2)
    claimed = 0
    for _ in range(15):
        _dismiss_reward_popups(sess, max_tries=2)
        _, g_items, g_joined = _snap(sess)
        if _dismiss_draw_spend_guard(sess, g_items, g_joined, stats, f"{label}_gift"):
            break
        if "馈赠" not in g_joined and "领取" not in g_joined:
            break
        btns = [
            (x + w // 2, y + h // 2)
            for t, (x, y, w, h) in g_items
            if (t == "领取" and x >= 470 and 150 <= y <= 1080)
            or (t == "一键领取" and x >= 200 and 150 <= y <= 1120)
        ]
        if not btns:
            break
        btns.sort(key=lambda pt: pt[1])
        _tap(sess, *btns[0], jitter=2)
        time.sleep(0.9)
        _, after_items, after_joined = _snap(sess)
        if _dismiss_draw_spend_guard(sess, after_items, after_joined, stats, f"{label}_gift_after"):
            break
        _dismiss_reward_popups(sess, max_tries=2)
        claimed += 1
        stats.gift_claims += 1
    if claimed:
        print(f"[AutoDraw:{label}] Claimed {claimed} gift tab reward(s)", flush=True)
    return claimed


def _wait_draw_result_and_return(
    sess: "MaaSession",
    stats: DrawStats,
    label: str,
    pool_markers: tuple[str, ...],
    ready_markers: tuple[str, ...] = (),
    timeout_sec: float = 22.0,
) -> bool:
    """Wait for draw animation/result and safely return to the pool's main screen."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        time.sleep(1.0)
        frame, items, joined = _snap(sess)
        if frame is None:
            continue
        if _dismiss_draw_spend_guard(sess, items, joined, stats, f"{label}_result"):
            return False
        has_bottom_tabs = "馈赠" in joined or "兑换" in joined
        is_ready = any(r in joined for r in ready_markers) if ready_markers else any("今日已" in t for t, _ in items)
        if any(m in joined for m in pool_markers) and is_ready and not _click_leave_check(sess, frame):
            return True
        if any(k in joined for k in ("点击空白处关闭", "恭喜获得", "获得奖励")):
            _tap(sess, 360, 1180, jitter=2)
            time.sleep(0.8)
            continue
        # Only click leave (<) on dedicated result screens WITHOUT bottom tabs (馈赠/兑换),
        # otherwise in-page tree drop animations would exit the building back to Home.
        if not has_bottom_tabs and _click_leave_check(sess, frame) and _click_leave(sess, frame):
            time.sleep(1.1)
            f2, _, r_joined = _snap(sess)
            r_ready = any(r in r_joined for r in ready_markers) if ready_markers else ("今日已" in r_joined)
            if any(m in r_joined for m in pool_markers) and r_ready and (f2 is None or not _click_leave_check(sess, f2)):
                return True
            continue
        if has_bottom_tabs and not is_ready:
            # In-page drop animation (e.g. 幻兽结缘): tap center-lower neutral area gently
            _tap(sess, 360, 720, jitter=2)
            time.sleep(0.9)
            continue
        if any(m in joined for m in pool_markers) and any("今日已" in t for t, _ in items) and is_ready:
            return True
    # Fallback: only tap leave when no bottom tabs are present; otherwise dismiss overlay cleanly
    for _ in range(2):
        frame, _, final_j = _snap(sess)
        has_tabs = "馈赠" in final_j or "兑换" in final_j
        if not has_tabs and frame is not None and _click_leave(sess, frame):
            time.sleep(1.0)
        elif not has_tabs:
            _tap(sess, 76, 1216, jitter=2)
            time.sleep(1.0)
        else:
            _tap(sess, 360, 1180, jitter=2)
            time.sleep(1.0)
        _, _, post_j = _snap(sess)
        post_ready = any(r in post_j for r in ready_markers) if ready_markers else True
        if any(m in post_j for m in pool_markers) and post_ready:
            return True
    return False


def _click_leave_check(sess: "MaaSession", frame: np.ndarray) -> bool:
    from auto_upgrade import LEAVE_TPLS
    from world_explorer import _template_match

    # When on result screen, LeaveCurrentPage appears at bottom-left, whereas main pool screens have bottom tabs (y~1216) too.
    # Only treat as result page if '今日已开启' or no bottom gift tab.
    items = None
    hit = _template_match(sess, frame, LEAVE_TPLS, roi=[10, 1170, 130, 100], threshold=0.68)
    if not hit:
        return False
    from zjcs_cli import _ocr_results

    items = _ocr_results(sess, frame)
    joined = " ".join(t for t, _ in items)
    return "今日已开启" in joined or "点击空白处关闭" in joined or ("馈赠" not in joined and "兑换" not in joined)


def _find_batch_button(
    items: list[tuple[str, tuple[int, int, int, int]]],
    prefix: str,
    batch_size: int,
    y_range: tuple[int, int],
) -> tuple[int, int] | None:
    target = f"{prefix}{batch_size}次"
    y1, y2 = y_range
    for t, (bx, by, bw, bh) in items:
        clean = t.replace(" ", "")
        if clean.startswith(target) and y1 <= by <= y2:
            return bx + bw // 2, by + bh // 2
    return None


def _journal_account(sess: "MaaSession") -> str:
    explicit = getattr(sess, "account", None)
    if explicit:
        return str(explicit)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(getattr(sess, "address", None) or "default")).strip("_") or "default"


def _journal_prepare_and_begin(
    active_journal: Any,
    sess: "MaaSession",
    items: list[tuple[str, tuple[int, int, int, int]]],
    activity_keyword: str,
    pool: str,
) -> int:
    from maazjcs.agent.draw_quota_state import MAX_GLOBAL_COUNT

    counter = parse_daily_counter_pair(items, activity_keyword)
    if counter is None:
        raise ValueError(f"无法读取今日已{activity_keyword}次数，拒绝点击")
    current, daily_cap = counter
    account = _journal_account(sess)
    now_iso = datetime.now().isoformat()
    if not active_journal.path.exists():
        state = active_journal.initialize(account, now_iso, current)
    else:
        state = active_journal.read()
        if state.pending_pool is not None:
            raise ValueError("上一次抽取结果未确认，禁止重试")
        previous_date = datetime.fromisoformat(state.cycle).date()
        current_date = datetime.now().date()
        if current == 0 and (state.global_count > 0 or previous_date != current_date):
            state = active_journal.advance_cycle(account, now_iso, current)
        elif previous_date != current_date:
            raise ValueError("记录已跨日且今日次数不为零，无法确认各池手动次数")
    target = min(daily_cap, MAX_GLOBAL_COUNT)
    active_journal.begin(account, state.cycle, current, pool, target)
    return current


def _journal_confirm_after_draw(
    active_journal: Any,
    sess: "MaaSession",
    activity_keyword: str,
    previous_count: int,
) -> int:
    _, post_items, _ = _snap(sess)
    post_counter = parse_daily_counter_pair(post_items, activity_keyword)
    if post_counter is None or post_counter[0] != previous_count + 1:
        raise ValueError(f"抽取后未能确认今日已{activity_keyword}次数恰好+1，已保留待确认记录")
    active_journal.confirm(post_counter[0])
    return post_counter[0]


def _draw_gacha(
    sess: "MaaSession",
    stats: DrawStats,
    *,
    active_journal: Any | None = None,
) -> None:
    from world_explorer import _template_match

    if not _open_home_building(
        sess,
        world_xy=(2150, 820),
        templates=["daily_draw/gacha_day.png", "daily_draw/gacha_alternate.png"],
        expected_words=("时光扭蛋机", "今日已扭蛋"),
    ):
        stats.notes.append("gacha:open_failed")
        return

    _claim_top_left_milestones(sess, stats, "gacha")

    for key, label, card_xy, tpl_name, tpl_roi in GACHA_POOLS:
        for _ in range(30):
            frame, items, joined = _snap(sess)
            if frame is None:
                break
            if _dismiss_draw_spend_guard(sess, items, joined, stats, f"gacha_{key}"):
                break
            if "时光扭蛋机" not in joined:
                break
            if not _template_match(sess, frame, [tpl_name], roi=tpl_roi, threshold=0.78):
                _tap(sess, *card_xy, jitter=2)
                time.sleep(0.95)
                frame, items, joined = _snap(sess)
                if frame is None or not _template_match(sess, frame, [tpl_name], roi=tpl_roi, threshold=0.78):
                    stats.notes.append(f"gacha:{key}:select_unconfirmed")
                    break

            bal = _read_tight_draw_balance(sess, frame, items, TIGHT_BAL_LEFT_ROI)
            if bal is None:
                bal = _parse_gacha_card_balance(items, card_xy[0])
            allowed_batches = (1,) if active_journal is not None else (10, 1)
            avail = [b for b in allowed_batches if _find_batch_button(items, "扭蛋", b, (1040, 1160)) is not None]
            batch = choose_draw_batch(bal, 10, avail)
            if batch is None:
                stats.notes.append(f"gacha:{key}:done(bal={bal})")
                break

            btn = _find_batch_button(items, "扭蛋", batch, (1040, 1160))
            if not btn:
                break
            prev_count = None
            if active_journal is not None:
                prev_count = _journal_prepare_and_begin(active_journal, sess, items, "扭蛋", f"gacha:{key}")
            _tap(sess, *btn, jitter=2)
            if not _wait_draw_result_and_return(
                sess, stats, f"gacha_{key}", ("时光扭蛋机", "今日已扭蛋"), ready_markers=("扭蛋1次",)
            ):
                break
            if active_journal is not None and prev_count is not None:
                _journal_confirm_after_draw(active_journal, sess, "扭蛋", prev_count)
            stats.gacha_draws[key] += batch
            print(f"[AutoDraw:gacha] {label} +{batch} (bal {bal} -> ~{bal - batch * 10})", flush=True)
            _claim_top_left_milestones(sess, stats, "gacha")

    # Check Element Gacha tab (428, 1216) cleanly without blind draws
    _, items, joined = _snap(sess)
    if "时光扭蛋机" in joined:
        elem_tab = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t == "元素" and y > 1150), (428, 1216))
        _tap(sess, *elem_tab, jitter=2)
        time.sleep(1.1)
        _, e_items, e_joined = _snap(sess)
        elem_bal = _read_tight_draw_balance(sess, None, e_items, TIGHT_BAL_RIGHT_ROI)
        if elem_bal is not None and elem_bal >= 10:
            # Enter first element pool only if element ticket balance >= 10
            _tap(sess, *ELEMENT_POOLS[3][1], jitter=2)  # 光元素
            time.sleep(1.1)
            for _ in range(15):
                ep_frame, ep_items, ep_joined = _snap(sess)
                if _dismiss_draw_spend_guard(sess, ep_items, ep_joined, stats, "gacha_element"):
                    break
                cur_bal = _read_tight_draw_balance(sess, ep_frame, ep_items, TIGHT_BAL_LEFT_ROI) or _read_tight_draw_balance(
                    sess, ep_frame, ep_items, TIGHT_BAL_RIGHT_ROI
                )
                allowed_batches = (1,) if active_journal is not None else (10, 1)
                avail = [b for b in allowed_batches if _find_batch_button(ep_items, "扭蛋", b, (1040, 1160)) is not None]
                batch = choose_draw_batch(cur_bal, 10, avail)
                if batch is None:
                    break
                btn = _find_batch_button(ep_items, "扭蛋", batch, (1040, 1160))
                if not btn:
                    break
                prev_count = None
                if active_journal is not None:
                    prev_count = _journal_prepare_and_begin(active_journal, sess, ep_items, "扭蛋", "gacha:element")
                _tap(sess, *btn, jitter=2)
                if not _wait_draw_result_and_return(
                    sess, stats, "gacha_element", ("扭蛋", "时光扭蛋机"), ready_markers=("扭蛋1次",)
                ):
                    break
                if active_journal is not None and prev_count is not None:
                    _journal_confirm_after_draw(active_journal, sess, "扭蛋", prev_count)
                stats.gacha_draws["element"] += batch
        else:
            stats.notes.append(f"gacha:element:skip(bal={elem_bal})")
        # Switch back to 国度 tab for gift claim
        _tap(sess, 244, 1216, jitter=2)
        time.sleep(0.9)

    _claim_top_left_milestones(sess, stats, "gacha")
    _claim_bottom_gift_tab(sess, stats, "gacha")


def _open_wish_statue(sess: "MaaSession") -> bool:
    return _open_home_building(
        sess,
        world_xy=None,
        templates=["daily_draw/angel_day.png"],
        expected_words=("祈愿", "今日已祈愿", "友情祈愿"),
        y_offset=-30,
    )


def matches_wish_pool(joined: str, pool_key: str) -> bool:
    """Return True when OCR screen text unambiguously matches the requested wish pool."""
    if pool_key == "advanced":
        return "职业技能" in joined
    if pool_key == "regular":
        return "传说技能" in joined and "职业技能" not in joined and "友情币" not in joined
    if pool_key == "friend":
        return "友情币" in joined
    return False


def _select_wish_pool(sess: "MaaSession", pool_key: str) -> bool:
    for _ in range(4):
        _, items, joined = _snap(sess)
        if matches_wish_pool(joined, pool_key):
            return True
        if pool_key == "advanced":
            hit = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "阶祈愿" in t and 1030 <= y <= 1160), None)
            _tap(sess, *(hit or (88, 1085)), jitter=2)
        elif pool_key == "regular":
            hit = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "常驻祈愿" in t and 1030 <= y <= 1160), None)
            _tap(sess, *(hit or (357, 1088)), jitter=2)
        else:
            hit = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "友情祈" in t and 1030 <= y <= 1160), None)
            _tap(sess, *(hit or (630, 1085)), jitter=2)
        time.sleep(1.0)
    _, _, final_j = _snap(sess)
    return matches_wish_pool(final_j, pool_key)


def _draw_wish(
    sess: "MaaSession",
    stats: DrawStats,
    *,
    active_journal: Any | None = None,
) -> None:
    if not _open_wish_statue(sess):
        stats.notes.append("wish:open_failed")
        return

    pool_specs = [
        ("advanced", "高阶祈愿", TIGHT_BAL_RIGHT_ROI, 1),
        ("regular", "常驻祈愿", TIGHT_BAL_LEFT_ROI, 1),
        ("friend", "友情祈愿", TIGHT_BAL_RIGHT_ROI, 25),
    ]
    for pool_key, label, bal_roi, unit_cost in pool_specs:
        if not _select_wish_pool(sess, pool_key):
            stats.notes.append(f"wish:{pool_key}:select_failed")
            continue
        _claim_top_left_milestones(sess, stats, f"wish_{pool_key}")
        for _ in range(60):
            if not _select_wish_pool(sess, pool_key):
                break
            w_frame, items, joined = _snap(sess)
            if _dismiss_draw_spend_guard(sess, items, joined, stats, f"wish_{pool_key}"):
                break
            bal = _read_tight_draw_balance(sess, w_frame, items, bal_roi)
            # Use (10, 1) batches to avoid in-game 100x confirmation dialogs tripping spend guards;
            # enforce single-draw batches when recording per-draw QuotaJournal state.
            allowed_batches = (1,) if active_journal is not None else (10, 1)
            avail = [b for b in allowed_batches if _find_batch_button(items, "祈愿", b, (930, 1030)) is not None]
            batch = choose_draw_batch(bal, unit_cost, avail)
            if batch is None:
                stats.notes.append(f"wish:{pool_key}:done(bal={bal})")
                break
            btn = _find_batch_button(items, "祈愿", batch, (930, 1030))
            if not btn:
                break
            prev_count = None
            if active_journal is not None:
                prev_count = _journal_prepare_and_begin(active_journal, sess, items, "祈愿", f"wish:{pool_key}")
            _tap(sess, *btn, jitter=2)
            if not _wait_draw_result_and_return(
                sess, stats, f"wish_{pool_key}", ("祈愿", "友情币", "传说技能"), ready_markers=("祈愿1次",)
            ):
                break
            if active_journal is not None and prev_count is not None:
                _journal_confirm_after_draw(active_journal, sess, "祈愿", prev_count)
            stats.wish_draws[pool_key] += batch
            print(f"[AutoDraw:wish] {label} +{batch} (bal {bal} -> ~{bal - batch * unit_cost})", flush=True)
            _claim_top_left_milestones(sess, stats, f"wish_{pool_key}")

    _claim_bottom_gift_tab(sess, stats, "wish")


def _open_tree_draw(sess: "MaaSession") -> bool:
    if not _open_home_building(
        sess,
        world_xy=(1668, 748),
        templates=[
            "furniture/tree_light.png",
            "furniture/tree_night.png",
            "furniture/tree_afternoon.png",
            "furniture/tree_light_snow.png",
            "furniture/tree_night_snow.png",
        ],
        expected_words=("结缘", "幻兽结缘"),
        y_offset=-100,
    ):
        return False
    _, items, joined = _snap(sess)
    if "结缘1次" not in joined:
        jy = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "结缘" in t and y > 1150), None)
        if jy:
            _tap(sess, *jy, jitter=2)
            time.sleep(1.3)
    _, _, j2 = _snap(sess)
    return "结缘1次" in j2 or "幻兽结缘" in j2


def _draw_tree(
    sess: "MaaSession",
    stats: DrawStats,
    *,
    active_journal: Any | None = None,
) -> None:
    if not _open_tree_draw(sess):
        stats.notes.append("tree:open_failed")
        return

    _claim_top_left_milestones(sess, stats, "tree")
    for _ in range(60):
        t_frame, items, joined = _snap(sess)
        if _dismiss_draw_spend_guard(sess, items, joined, stats, "tree"):
            break
        if "幻兽结缘" not in joined and "结缘1次" not in joined:
            break
        bal = _read_tight_draw_balance(sess, t_frame, items, TIGHT_BAL_LEFT_ROI)
        counter = parse_daily_counter_pair(items, "结缘")
        rem_cap = (counter[1] - counter[0]) if counter else None
        # Use (10, 1) batches to avoid 100x secondary confirmation modals;
        # enforce single-draw batches when recording per-draw QuotaJournal state.
        allowed_batches = (1,) if active_journal is not None else (10, 1)
        avail = [b for b in allowed_batches if _find_batch_button(items, "结缘", b, (1040, 1160)) is not None]
        batch = choose_draw_batch(bal, 1, avail, remaining_daily_cap=rem_cap)
        if batch is None:
            stats.notes.append(f"tree:done(bal={bal},cap={counter})")
            break
        btn = _find_batch_button(items, "结缘", batch, (1040, 1160))
        if not btn:
            break
        prev_count = None
        if active_journal is not None:
            prev_count = _journal_prepare_and_begin(active_journal, sess, items, "结缘", "tree")
        _tap(sess, *btn, jitter=2)
        if not _wait_draw_result_and_return(
            sess, stats, "tree", ("幻兽结缘", "结缘1次"), ready_markers=("结缘1次",)
        ):
            break
        if active_journal is not None and prev_count is not None:
            _journal_confirm_after_draw(active_journal, sess, "结缘", prev_count)
        stats.tree_draws += batch
        print(f"[AutoDraw:tree] 幻兽结缘 +{batch} (bal {bal} -> ~{bal - batch})", flush=True)
        _claim_top_left_milestones(sess, stats, "tree")

    _claim_bottom_gift_tab(sess, stats, "tree")


def _resolve_auto_draw_journal(
    sess: "MaaSession",
    journal: Any | None = None,
    journal_path: Any | None = None,
) -> Any:
    from pathlib import Path
    from maazjcs.agent.draw_quota_journal import QuotaJournal

    if journal is not None:
        return journal
    explicit = journal_path or getattr(sess, "quota_journal_path", None)
    if explicit is not None:
        return QuotaJournal(Path(explicit))
    account_tag = _journal_account(sess)
    default_path = Path.home() / ".local" / "state" / "zjcs-auto" / f"quota-{account_tag}.json"
    return QuotaJournal(default_path)


def _activity_journal_for(active_journal: Any | None, name: str, target_count: int) -> tuple[Any | None, bool]:
    """Keep single-target runs on active_journal; isolate distinct game counters when multiple activities run."""
    if active_journal is None:
        return None, False
    from maazjcs.agent.draw_quota_journal import QuotaJournal

    if not isinstance(active_journal, QuotaJournal):
        return active_journal, False
    sibling = QuotaJournal(
        active_journal.path.with_name(f"{active_journal.path.stem}.{name}{active_journal.path.suffix}")
    )
    if target_count == 1 and not sibling.path.exists():
        return active_journal, False
    return sibling, True


def run_auto_draw(
    sess: "MaaSession",
    targets: list[str] | None = None,
    *,
    journal: Any | None = None,
    journal_path: Any | None = None,
) -> DrawStats:
    """Drain all zero-diamond gacha, wish, and tree draw tickets safely under an exclusive QuotaJournal lock."""
    active_journal = _resolve_auto_draw_journal(sess, journal=journal, journal_path=journal_path)
    with active_journal.exclusive_run():
        return _run_auto_draw_locked(sess, targets=targets, active_journal=active_journal)


def _run_auto_draw_locked(
    sess: "MaaSession",
    targets: list[str] | None = None,
    *,
    active_journal: Any | None = None,
) -> DrawStats:
    from zjcs_cli import read_game_stats

    all_targets = ["gacha", "wish", "tree"]
    selected = [t.strip().lower() for t in (targets or all_targets) if t.strip()]
    if "all" in selected:
        selected = all_targets

    stats = DrawStats()
    go_true_home(sess)
    stats.before_stats = read_game_stats(sess, go_home_first=False)
    start_diamonds = stats.before_stats.get("diamonds")
    print(f"[AutoDraw] Starting targets={selected} | before={stats.before_stats}", flush=True)

    handlers = {
        "gacha": _draw_gacha,
        "wish": _draw_wish,
        "tree": _draw_tree,
    }
    valid_target_count = sum(1 for name in selected if name in handlers)
    for name in selected:
        fn = handlers.get(name)
        if fn is None:
            stats.notes.append(f"unknown_target:{name}")
            continue
        act_journal, needs_lock = _activity_journal_for(active_journal, name, valid_target_count)
        ctx = act_journal.exclusive_run() if needs_lock and act_journal is not None else nullcontext()
        with ctx:
            fn(sess, stats, active_journal=act_journal)
        go_true_home(sess)
        cur_stats = read_game_stats(sess, go_home_first=False)
        diamond_status = check_diamonds_status(start_diamonds, cur_stats.get("diamonds"))
        if diamond_status != "safe":
            stats.diamond_abort = True
            if diamond_status == "decreased":
                stats.notes.append(f"diamond_abort_after:{name}:{start_diamonds}->{cur_stats.get('diamonds')}")
                print(
                    f"[AutoDraw] CRITICAL SAFETY ABORT: diamonds dropped {start_diamonds}->{cur_stats.get('diamonds')}!",
                    flush=True,
                )
            else:
                stats.notes.append(f"diamond_unverifiable_after:{name}:{start_diamonds}->{cur_stats.get('diamonds')}")
                print(
                    f"[AutoDraw] FAIL-CLOSED ABORT: diamonds unverifiable {start_diamonds}->{cur_stats.get('diamonds')}!",
                    flush=True,
                )
            break

    go_true_home(sess)
    stats.after_stats = read_game_stats(sess, go_home_first=False)
    print(
        f"[AutoDraw] Finished: gacha={stats.gacha_draws} wish={stats.wish_draws} tree={stats.tree_draws} "
        f"milestones={stats.milestone_claims} gifts={stats.gift_claims} guards={stats.spend_guards_triggered} "
        f"before={stats.before_stats.get('power')}(💎{start_diamonds}) -> "
        f"after={stats.after_stats.get('power')}(💎{stats.after_stats.get('diamonds')})",
        flush=True,
    )
    return stats
