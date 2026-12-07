#!/usr/bin/env python3
"""Zero-diamond, non-destructive auto-upgrade runner for 《杖剑传说》."""
from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

if TYPE_CHECKING:
    from zjcs_cli import MaaSession

LEAVE_TPLS = [f"button/leave_button{i}.png" for i in range(1, 6)]

# Strictly block any purchase, spend-confirmation, or shop prompt
MODAL_SPEND_KEYWORDS = (
    "充值",
    "命运果实",
    "商城",
    "首充",
    "月卡",
    "快捷购买",
    "快速购买",
    "去获取",
    "前往获取",
    "获取途径",
    "是否购买",
    "是否消耗",
    "花费",
    "去充值",
    "立即购买",
    "材料不足",
    "金币不足",
    "粗炼石不足",
)

STOP_UPGRADE_KEYWORDS = (
    "不足",
    "已满级",
    "满级",
    "已达上限",
    "上限",
    "传奇中位解锁",
    "等级不足",
    "获取途径",
    "前往获取",
)

EQUIP_TOP_SLOTS = [
    ("武器", 122, 142),
    ("副手", 258, 142),
    ("头饰", 394, 142),
    ("衣服", 530, 142),
    ("鞋子", 664, 142),
]

PET_GRID_CARDS = [
    (103, 715, (140, 515, 200, 575)),
    (274, 715, (310, 515, 370, 575)),
    (446, 715, (480, 515, 540, 575)),
    (618, 715, (650, 515, 712, 575)),
    (103, 940, (140, 740, 200, 800)),
    (274, 940, (310, 740, 370, 800)),
    (446, 940, (480, 740, 540, 800)),
    (618, 940, (650, 740, 712, 800)),
]

PET_ABILITY_NODES = [
    (108, 225, (132, 155, 190, 215)),
    (274, 225, (298, 155, 356, 215)),
    (445, 225, (468, 155, 526, 215)),
    (612, 225, (630, 155, 695, 215)),
    (360, 463, (384, 395, 444, 455)),
    (191, 678, (215, 610, 275, 670)),
    (529, 678, (553, 610, 613, 670)),
    (191, 888, (215, 820, 275, 880)),
    (529, 888, (553, 820, 613, 880)),
    (108, 1098, (132, 1030, 190, 1090)),
    (274, 1098, (298, 1030, 356, 1090)),
    (445, 1098, (468, 1030, 526, 1090)),
    (612, 1098, (630, 1030, 695, 1090)),
]


@dataclass
class UpgradeStats:
    before_stats: dict[str, Any] = field(default_factory=dict)
    after_stats: dict[str, Any] = field(default_factory=dict)
    actions: dict[str, int] = field(
        default_factory=lambda: {
            "equipment": 0,
            "gems": 0,
            "skills": 0,
            "pets": 0,
            "relics": 0,
            "costumes": 0,
            "gifts": 0,
        }
    )
    spend_guards_triggered: int = 0
    notes: list[str] = field(default_factory=list)


def _tap(sess: "MaaSession", x: int, y: int, jitter: int = 2) -> None:
    tx = max(8, min(712, int(x + random.randint(-jitter, jitter))))
    ty = max(8, min(1272, int(y + random.randint(-jitter, jitter))))
    sess.controller.post_click(tx, ty).wait()


def _snap(sess: "MaaSession") -> tuple[np.ndarray | None, list[tuple[str, tuple[int, int, int, int]]], str]:
    from zjcs_cli import _ocr_results

    frame = sess.controller.post_screencap().wait().get()
    if frame is None:
        return None, [], ""
    items = _ocr_results(sess, frame)
    joined = " ".join(t for t, _ in items)
    return frame, items, joined


def _find_blue_up_badges(
    frame: np.ndarray | None,
    x1: int = 0,
    y1: int = 0,
    x2: int = 720,
    y2: int = 1280,
) -> list[tuple[int, int]]:
    """Locate sky-blue circular up-arrow indicator centers inside [x1, y1, x2, y2]."""
    if frame is None:
        return []
    rx1, ry1 = max(0, x1), max(0, y1)
    rx2, ry2 = min(720, x2), min(1280, y2)
    roi = frame[ry1:ry2, rx1:rx2]
    if roi.size == 0:
        return []
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 0] >= 92) & (hsv[:, :, 0] <= 118) & (hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 145)).astype(np.uint8)
    cnt, _, stats, centroids = cv2.connectedComponentsWithStats(mask)
    badges: list[tuple[int, int]] = []
    for i in range(1, cnt):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if 100 <= area <= 450 and 13 <= bw <= 32 and 13 <= bh <= 32:
            badges.append((int(centroids[i][0]) + rx1, int(centroids[i][1]) + ry1))
    badges.sort(key=lambda pt: (pt[1], pt[0]))
    return badges


def _find_red_dot_badges(
    frame: np.ndarray | None,
    x1: int = 0,
    y1: int = 0,
    x2: int = 720,
    y2: int = 1280,
) -> list[tuple[int, int]]:
    """Locate circular red notification dot centers inside [x1, y1, x2, y2]."""
    if frame is None:
        return []
    rx1, ry1 = max(0, x1), max(0, y1)
    rx2, ry2 = min(720, x2), min(1280, y2)
    roi = frame[ry1:ry2, rx1:rx2]
    if roi.size == 0:
        return []
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = (((hsv[:, :, 0] <= 10) | (hsv[:, :, 0] >= 170)) & (hsv[:, :, 1] >= 150) & (hsv[:, :, 2] >= 150)).astype(np.uint8)
    cnt, _, stats, centroids = cv2.connectedComponentsWithStats(mask)
    dots: list[tuple[int, int]] = []
    for i in range(1, cnt):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if 36 <= area <= 360 and 6 <= bw <= 28 and 6 <= bh <= 28:
            dots.append((int(centroids[i][0]) + rx1, int(centroids[i][1]) + ry1))
    dots.sort(key=lambda pt: (pt[1], pt[0]))
    return dots


def _has_blue_up_badge(frame: np.ndarray | None, x1: int, y1: int, x2: int, y2: int, min_pixels: int = 24) -> bool:
    """Detect sky-blue circular up-arrow indicator inside [x1, y1, x2, y2]."""
    if _find_blue_up_badges(frame, x1, y1, x2, y2):
        return True
    if frame is None:
        return False
    roi = frame[max(0, y1) : min(1280, y2), max(0, x1) : min(720, x2)]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    blue_mask = (hsv[:, :, 0] >= 92) & (hsv[:, :, 0] <= 118) & (hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 145)
    return int(blue_mask.sum()) >= min_pixels


def _has_upgrade_spend_risk(items: list[tuple[str, tuple[int, int, int, int]]], joined: str) -> bool:
    if re.search(r"[¥￥]\s*\d+", joined):
        return True
    center_joined = " ".join(t for t, (_, y, _, _) in items if 180 <= y <= 1140)
    # Strip the static checkbox label "材料不足时自动补足" on the Pet Ability Activation panel
    filtered_center = center_joined.replace("材料不足时自动补足", "")
    if any(kw in filtered_center for kw in MODAL_SPEND_KEYWORDS):
        return True
    has_cancel = any(t == "取消" and 350 <= y <= 1050 for t, (_, y, _, _) in items)
    has_confirm = any(t in ("确定", "确认", "购买") and 350 <= y <= 1050 for t, (_, y, _, _) in items)
    if has_cancel and (has_confirm or any(k in filtered_center for k in ("钻石", "星钻", "晨星", "消耗", "购买"))):
        return True
    return False


def _dismiss_spend_guard(
    sess: "MaaSession",
    items: list[tuple[str, tuple[int, int, int, int]]],
    joined: str,
    stats: UpgradeStats,
    label: str,
) -> bool:
    if not _has_upgrade_spend_risk(items, joined):
        return False
    stats.spend_guards_triggered += 1
    stats.notes.append(f"spend_guard:{label}")
    cancel_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t in ("取消", "关闭")), None)
    _tap(sess, *(cancel_btn or (360, 80)), jitter=2)
    time.sleep(0.7)
    print(f"[AutoUpgrade] SPEND GUARD triggered at {label} -> dismissed", flush=True)
    return True


def _dismiss_reward_popups(sess: "MaaSession", max_tries: int = 3) -> int:
    dismissed = 0
    for _ in range(max_tries):
        _, items, joined = _snap(sess)
        if any(k in joined for k in ("点击空白处关闭", "获得奖励", "恭喜获得", "升级成功")):
            blank = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "空白" in t), (360, 1180))
            _tap(sess, *blank)
            dismissed += 1
            time.sleep(0.65)
        else:
            break
    return dismissed


def _click_leave(sess: "MaaSession", frame: np.ndarray | None = None) -> bool:
    from world_explorer import _template_match

    if frame is None:
        frame = sess.controller.post_screencap().wait().get()
    if frame is None:
        return False
    hit = _template_match(sess, frame, LEAVE_TPLS, roi=[10, 1170, 130, 100], threshold=0.68)
    if hit:
        _tap(sess, hit[0] + hit[2] // 2, hit[1] + hit[3] // 2, jitter=2)
        return True
    return False


def go_true_home(sess: "MaaSession", timeout_sec: float = 16.0) -> bool:
    """Return cleanly to Home ('家园') screen, never confusing Role tab or subpages."""
    from world_explorer import _parse_coords

    deadline = time.monotonic() + timeout_sec
    modals = (
        "角色属性",
        "幻兽列表",
        "幻兽详情",
        "幻兽喂养",
        "幻兽能力",
        "能力激活",
        "强化装备",
        "装备共鸣",
        "强化馈赠",
        "技能馈赠",
        "等级馈赠",
        "馈赠总览",
        "古遗物图鉴",
        "图鉴",
        "职业",
        "默认方案",
        "技能进阶",
        "进阶消耗材料",
        "宾果抽抽乐",
    )
    for _ in range(14):
        if time.monotonic() > deadline:
            break
        frame, items, joined = _snap(sess)
        if frame is None:
            time.sleep(0.5)
            continue
        if any(k in joined for k in ("点击空白处关闭", "获得奖励", "恭喜获得")):
            _tap(sess, 360, 1180)
            time.sleep(0.7)
            continue
        has_home_word = any("家园" in t and y > 1210 for t, (_, y, _, _) in items)
        has_role_word = any(t == "角色" and y > 1210 for t, (_, y, _, _) in items)
        if (
            has_home_word
            and _parse_coords(items) is None
            and not _click_leave_check(sess, frame)
            and not any(m in joined for m in modals)
            and not ("替换" in joined and "培养" in joined)
        ):
            return True
        if _click_leave(sess, frame):
            time.sleep(1.0)
            continue
        if any(m in joined for m in ("角色属性", "装备共鸣")) or ("替换" in joined and "培养" in joined):
            _tap(sess, 360, 80)
            time.sleep(0.9)
            continue
        if has_role_word or "宾果抽抽乐" in joined or "世界" in joined:
            _tap(sess, 360, 1195)
            time.sleep(1.2)
            continue
        _tap(sess, 76, 1218)
        time.sleep(0.6)
        _tap(sess, 360, 1195)
        time.sleep(1.0)
    return False


def _click_leave_check(sess: "MaaSession", frame: np.ndarray) -> bool:
    from world_explorer import _template_match

    return _template_match(sess, frame, LEAVE_TPLS, roi=[10, 1170, 130, 100], threshold=0.68) is not None


def _enter_character_panel(sess: "MaaSession") -> bool:
    if not go_true_home(sess):
        return False
    _tap(sess, 75, 1212)
    time.sleep(1.5)
    _, items, joined = _snap(sess)
    if any(t == "角色" and y > 1200 for t, (_, y, _, _) in items) or "属性" in joined:
        return True
    _tap(sess, 75, 1212)
    time.sleep(1.5)
    _, items, joined = _snap(sess)
    return any(t == "角色" and y > 1200 for t, (_, y, _, _) in items) or "属性" in joined


def _claim_all_free_gifts(sess: "MaaSession", stats: UpgradeStats, label: str, max_clicks: int = 16) -> int:
    """Claim visible free '领取' rewards cleanly under spend guard."""
    claimed = 0
    for _ in range(max_clicks):
        _dismiss_reward_popups(sess)
        _, items, joined = _snap(sess)
        if _dismiss_spend_guard(sess, items, joined, stats, label):
            break
        btns = [
            (x + w // 2, y + h // 2)
            for t, (x, y, w, h) in items
            if t == "领取" and x >= 480 and 150 <= y <= 1060
        ]
        if not btns:
            break
        btns.sort(key=lambda pt: pt[1])
        _tap(sess, *btns[0])
        time.sleep(0.95)
        _, after_items, after_joined = _snap(sess)
        if _dismiss_spend_guard(sess, after_items, after_joined, stats, f"{label}_after"):
            break
        _dismiss_reward_popups(sess)
        claimed += 1
        stats.actions["gifts"] += 1
    if claimed:
        print(f"[AutoUpgrade:{label}] Claimed {claimed} free gift(s)", flush=True)
    return claimed


def _parse_equip_level(items: list[tuple[str, tuple[int, int, int, int]]]) -> int | None:
    for t, (x, y, _, _) in items:
        if 485 <= y <= 585 and x <= 345:
            m = re.search(r"\+(\d{1,3})", t.replace(" ", ""))
            if m:
                return int(m.group(1))
    return None


def _upgrade_equipment(sess: "MaaSession", stats: UpgradeStats) -> None:
    if not _enter_character_panel(sess):
        stats.notes.append("equipment:enter_char_failed")
        return
    _tap(sess, 96, 440)
    time.sleep(1.3)
    _, items, joined = _snap(sess)
    train_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "培养" in t), (491, 988))
    _tap(sess, *train_btn)
    time.sleep(1.4)
    frame, items, joined = _snap(sess)
    if "强化装备" not in joined and "强化消耗材料" not in joined:
        stats.notes.append("equipment:train_page_not_opened")
        return

    slot_levels: dict[int, int] = {}
    slot_done: set[int] = set()
    for idx, (sname, sx, sy) in enumerate(EQUIP_TOP_SLOTS):
        if idx > 0:
            _tap(sess, sx, sy)
            time.sleep(0.7)
        frame, items, joined = _snap(sess)
        lvl = _parse_equip_level(items)
        if lvl is not None:
            slot_levels[idx] = lvl
        else:
            slot_levels[idx] = 999
        if not _has_blue_up_badge(frame, 460, 1040, 525, 1105, min_pixels=15) and any(k in joined for k in STOP_UPGRADE_KEYWORDS):
            slot_done.add(idx)

    print(f"[AutoUpgrade:equipment] Initial slot levels: {slot_levels}", flush=True)
    current_slot = len(EQUIP_TOP_SLOTS) - 1
    no_progress = {i: 0 for i in range(len(EQUIP_TOP_SLOTS))}
    for _ in range(60):
        avail = [i for i in range(len(EQUIP_TOP_SLOTS)) if i not in slot_done]
        if not avail:
            break
        target_idx = min(avail, key=lambda i: (slot_levels.get(i, 999), i))
        if target_idx != current_slot:
            _, sx, sy = EQUIP_TOP_SLOTS[target_idx]
            _tap(sess, sx, sy)
            time.sleep(0.7)
            current_slot = target_idx

        frame, items, joined = _snap(sess)
        if _dismiss_spend_guard(sess, items, joined, stats, "equipment"):
            break
        if any(k in joined for k in ("不足", "材料不足", "金币不足", "粗炼石不足")):
            stats.notes.append("equipment:materials_exhausted")
            break
        cur_lvl = _parse_equip_level(items) or slot_levels.get(target_idx, 0)
        slot_levels[target_idx] = cur_lvl

        has_badge = _has_blue_up_badge(frame, 470, 1040, 525, 1090, min_pixels=18)
        if not has_badge:
            slot_done.add(target_idx)
            continue

        _tap(sess, 360, 1086)
        time.sleep(0.7)
        frame2, items2, joined2 = _snap(sess)
        if _dismiss_spend_guard(sess, items2, joined2, stats, "equipment_after"):
            break
        _dismiss_reward_popups(sess)
        if any(k in joined2 for k in ("不足", "材料不足", "金币不足", "粗炼石不足")):
            stats.notes.append("equipment:materials_exhausted")
            break
        new_lvl = _parse_equip_level(items2)
        diff = float(np.abs(frame.astype(np.int16) - frame2.astype(np.int16)).mean()) if (frame is not None and frame2 is not None) else 0.0
        if new_lvl is not None and new_lvl > cur_lvl:
            slot_levels[target_idx] = new_lvl
            stats.actions["equipment"] += 1
            no_progress[target_idx] = 0
        elif diff >= 3.5 and "强化装备" in joined2:
            no_progress[target_idx] += 1
        else:
            no_progress[target_idx] += 1
        if no_progress[target_idx] >= 2:
            slot_done.add(target_idx)

    # Claim free 强化馈赠
    _tap(sess, 634, 1214)
    time.sleep(1.1)
    _, _, gift_joined = _snap(sess)
    if "馈赠" in gift_joined:
        _claim_all_free_gifts(sess, stats, "equip_gift")
    print(f"[AutoUpgrade:equipment] Upgraded {stats.actions['equipment']} time(s); final levels={slot_levels}", flush=True)


def _upgrade_skills(sess: "MaaSession", stats: UpgradeStats) -> None:
    if not _enter_character_panel(sess):
        stats.notes.append("skills:enter_char_failed")
        return
    _tap(sess, 225, 786)
    time.sleep(1.4)
    frame, items, joined = _snap(sess)
    if "战技" not in joined and "默认方案" not in joined:
        stats.notes.append("skills:page_not_opened")
        return

    for sub_name, sx, sy in [("战技", 112, 788), ("秘法", 285, 788)]:
        _tap(sess, sx, sy)
        time.sleep(0.8)
        stagnant = 0
        for _ in range(12):
            frame, items, joined = _snap(sess)
            if _dismiss_spend_guard(sess, items, joined, stats, f"skills_{sub_name}"):
                break
            has_badge = _has_blue_up_badge(frame, 525, 560, 575, 615, min_pixels=18)
            btn_hit = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "一键升级" in t), (518, 578))
            if not has_badge:
                break
            _tap(sess, *btn_hit)
            time.sleep(0.85)
            frame2, items2, joined2 = _snap(sess)
            if _dismiss_spend_guard(sess, items2, joined2, stats, f"skills_{sub_name}_after"):
                break
            _dismiss_reward_popups(sess)
            if any(k in joined2 for k in ("不足", "已满级", "已达上限")):
                break
            diff = float(np.abs(frame[170:620, 40:680].astype(np.int16) - frame2[170:620, 40:680].astype(np.int16)).mean()) if (frame is not None and frame2 is not None) else 0.0
            if diff >= 2.2 or has_badge:
                stats.actions["skills"] += 1
                stagnant = 0
            else:
                stagnant += 1
                if stagnant >= 2:
                    break
        _ascend_red_dot_skills(sess, stats, sub_name)

    # Claim free 技能馈赠 across 等级 & 品质 tabs
    _tap(sess, 555, 1226)
    time.sleep(1.2)
    _, _, gj = _snap(sess)
    if "技能馈赠" in gj or "馈赠" in gj:
        _claim_all_free_gifts(sess, stats, "skill_gift_level")
        _tap(sess, 460, 1120)
        time.sleep(0.9)
        _claim_all_free_gifts(sess, stats, "skill_gift_quality")
    print(f"[AutoUpgrade:skills] Actions={stats.actions['skills']}", flush=True)


def _ascend_red_dot_skills(sess: "MaaSession", stats: UpgradeStats, sub_name: str) -> None:
    """Safely open red-dot skill cards and ascend/star-up using owned fragments only."""
    swipes_left = 3
    visited: list[tuple[int, int]] = []
    for _ in range(28):
        frame, items, joined = _snap(sess)
        if _dismiss_spend_guard(sess, items, joined, stats, f"skills_{sub_name}_list"):
            break
        if "默认方案" not in joined and "战技" not in joined:
            break
        dots = _find_red_dot_badges(frame, 40, 820, 700, 1140)
        cand = next(
            ((bx, by) for bx, by in dots if not any(abs(bx - vx) < 42 and abs(by - vy) < 42 for vx, vy in visited)),
            None,
        )
        if cand is None:
            if swipes_left <= 0:
                break
            sess.controller.post_swipe(360, 1060, 360, 850, 350).wait()
            time.sleep(0.85)
            swipes_left -= 1
            visited.clear()
            continue

        visited.append(cand)
        _tap(sess, max(60, cand[0] - 45), min(1110, cand[1] + 40))
        time.sleep(1.0)
        _, c_items, c_joined = _snap(sess)
        if _dismiss_spend_guard(sess, c_items, c_joined, stats, f"skills_{sub_name}_card"):
            continue
        train_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in c_items if t == "培养" and 850 <= y <= 980), None)
        if not train_btn:
            if "培养" not in c_joined:
                _tap(sess, 360, 160)
                time.sleep(0.6)
            continue

        _tap(sess, *train_btn)
        time.sleep(1.1)
        for _ in range(6):
            tf, t_items, t_j = _snap(sess)
            if _dismiss_spend_guard(sess, t_items, t_j, stats, f"skills_{sub_name}_ascend"):
                break
            if "技能进阶" not in t_j or "自动补足" in t_j or "不足" in t_j:
                break
            ratio = None
            for t, (_, y, _, _) in t_items:
                if 950 <= y <= 1045:
                    m = re.search(r"(\d+)\s*/\s*(\d+)", t.replace(" ", ""))
                    if m:
                        ratio = (int(m.group(1)), int(m.group(2)))
                        break
            has_btn_badge = bool(_find_red_dot_badges(tf, 430, 1020, 540, 1125)) or _has_blue_up_badge(
                tf, 430, 1020, 540, 1125, min_pixels=18
            )
            asc_btn = next(
                (
                    (x + w // 2, y + h // 2)
                    for t, (x, y, w, h) in t_items
                    if t in ("进阶", "升星", "突破", "激活", "合成") and 1015 <= y <= 1135
                ),
                None,
            )
            if ratio is not None and ratio[0] >= ratio[1] > 0 and has_btn_badge and asc_btn:
                _tap(sess, *asc_btn)
                time.sleep(0.95)
                _, af_items, af_j = _snap(sess)
                if _dismiss_spend_guard(sess, af_items, af_j, stats, f"skills_{sub_name}_ascend_after"):
                    break
                _dismiss_reward_popups(sess)
                stats.actions["skills"] += 1
                print(f"[AutoUpgrade:skills] {sub_name} 进阶 +1 ({ratio[0]}/{ratio[1]})", flush=True)
            else:
                break

        # Return cleanly back to skill list tab
        for _ in range(4):
            rf, _, rj = _snap(sess)
            if "默认方案" in rj or ("战技" in rj and "秘法" in rj and "技能进阶" not in rj):
                break
            if not _click_leave(sess, rf):
                if "技能进阶" in rj:
                    _tap(sess, 76, 1218)
                else:
                    _tap(sess, 360, 160)
            time.sleep(0.9)


def _ensure_pet_auto_fill_unchecked(sess: "MaaSession", frame: np.ndarray | None, items: list[tuple[str, tuple[int, int, int, int]]]) -> None:
    """Uncheck '材料不足时自动补足' at (471, 879) if yellow-checked."""
    if frame is None:
        return
    if not any("自动补足" in t for t, _ in items):
        return
    roi = frame[864:894, 458:488]
    if roi.size == 0:
        return
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    yellow_px = int(((hsv[:, :, 0] >= 14) & (hsv[:, :, 0] <= 42) & (hsv[:, :, 1] >= 100) & (hsv[:, :, 2] >= 130)).sum())
    if yellow_px >= 18:
        _tap(sess, 471, 879, jitter=1)
        time.sleep(0.55)


def _upgrade_single_pet_ability(sess: "MaaSession", stats: UpgradeStats, pet_label: str) -> int:
    upgraded = 0
    _tap(sess, 565, 1214)
    time.sleep(1.2)
    for _ in range(15):
        frame, items, joined = _snap(sess)
        if _dismiss_spend_guard(sess, items, joined, stats, f"pet_{pet_label}"):
            break
        if "幻兽能力" not in joined:
            break
        badges = _find_blue_up_badges(frame, 40, 145, 680, 1125)
        cand = next(((bx - 36, by + 26) for bx, by in badges if by < 1140), None)
        if not cand:
            break
        _tap(sess, *cand)
        time.sleep(1.0)
        p_frame, p_items, p_joined = _snap(sess)
        if _dismiss_spend_guard(sess, p_items, p_joined, stats, f"pet_node_{pet_label}"):
            break
        if "能力激活" in p_joined:
            _ensure_pet_auto_fill_unchecked(sess, p_frame, p_items)
            p_frame, p_items, p_joined = _snap(sess)
            ratio = None
            for t, (_, y, _, _) in p_items:
                if 920 <= y <= 1050:
                    m = re.search(r"(\d+)\s*/\s*(\d+)", t.replace(" ", ""))
                    if m:
                        ratio = (int(m.group(1)), int(m.group(2)))
                        break
            has_act_badge = _has_blue_up_badge(p_frame, 455, 1045, 510, 1100, min_pixels=18)
            no_shortage = "不足" not in p_joined.replace("材料不足时自动补足", "")
            if ratio is not None and ratio[0] >= ratio[1] and ratio[1] > 0 and has_act_badge and no_shortage:
                act_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in p_items if t == "激活" and y >= 1000), (359, 1093))
                _tap(sess, *act_btn)
                time.sleep(0.95)
                _dismiss_reward_popups(sess)
                upgraded += 1
                stats.actions["pets"] += 1
                _, _, after_j = _snap(sess)
                if "能力激活" in after_j:
                    _click_leave(sess)
                    time.sleep(0.8)
            else:
                _click_leave(sess)
                time.sleep(0.8)
                break
        else:
            # Quick-activate mode succeeded without modal if frame changed
            upgraded += 1
            stats.actions["pets"] += 1
    return upgraded


def _upgrade_pets(sess: "MaaSession", stats: UpgradeStats) -> None:
    if not _enter_character_panel(sess):
        stats.notes.append("pets:enter_char_failed")
        return
    _tap(sess, 495, 786)
    time.sleep(1.4)
    frame, items, joined = _snap(sess)
    if "幻兽列表" not in joined:
        stats.notes.append("pets:list_not_opened")
        return

    visited_pts: list[tuple[int, int]] = []
    for _ in range(10):
        frame, items, joined = _snap(sess)
        if _dismiss_spend_guard(sess, items, joined, stats, "pets_list"):
            break
        badges = _find_blue_up_badges(frame, 100, 160, 712, 1060)
        target_badge = next(
            (
                (bx, by)
                for bx, by in badges
                if not any(abs(bx - vx) < 40 and abs(by - vy) < 40 for vx, vy in visited_pts)
            ),
            None,
        )
        if target_badge is None:
            break
        visited_pts.append(target_badge)
        _tap(sess, target_badge[0] - 65, target_badge[1] + 95)
        time.sleep(1.2)
        _, d_items, d_joined = _snap(sess)
        if "幻兽详情" in d_joined or "信息" in d_joined:
            _upgrade_single_pet_ability(sess, stats, f"pet_{len(visited_pts)}")
        # Exit back to 幻兽列表
        for _ in range(3):
            cur_f, _, cur_j = _snap(sess)
            if "幻兽列表" in cur_j:
                break
            if not _click_leave(sess, cur_f):
                _tap(sess, 76, 1218)
            time.sleep(1.0)

    # Claim free 幻兽馈赠 across 经验喂养 & 总能力值
    _, _, cur_j = _snap(sess)
    if "幻兽列表" in cur_j:
        _tap(sess, 564, 1212)
        time.sleep(1.1)
        _, _, gj = _snap(sess)
        if "等级馈赠" in gj or "馈赠" in gj:
            _claim_all_free_gifts(sess, stats, "pet_gift_exp")
            _tap(sess, 460, 1120)
            time.sleep(0.9)
            _claim_all_free_gifts(sess, stats, "pet_gift_ability")
    print(f"[AutoUpgrade:pets] Ability activations={stats.actions['pets']}", flush=True)


def _upgrade_gems(sess: "MaaSession", stats: UpgradeStats) -> None:
    """Inspect all 5 equipment gem slots and apply only zero-diamond upgrades/inlays."""
    if not _enter_character_panel(sess):
        stats.notes.append("gems:enter_char_failed")
        return
    _tap(sess, 98, 445)
    time.sleep(1.3)
    _, items, _ = _snap(sess)
    train_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "培养" in t), (492, 976))
    _tap(sess, *train_btn)
    time.sleep(1.3)
    # Click '镶嵌' tab (362, 1212); never click '洗炼' (498, 1212)
    _tap(sess, 362, 1212)
    time.sleep(1.2)
    frame, items, joined = _snap(sess)
    if "宝石镶嵌" not in joined and "镶嵌" not in joined:
        stats.notes.append("gems:page_not_opened")
        return

    gem_top_slots = [(112, 160), (235, 160), (358, 160), (482, 160), (606, 160)]
    for idx, (sx, sy) in enumerate(gem_top_slots):
        if idx > 0:
            _tap(sess, sx, sy)
            time.sleep(0.7)
        for _ in range(4):
            frame, items, joined = _snap(sess)
            if _dismiss_spend_guard(sess, items, joined, stats, f"gems_slot{idx}"):
                break
            slot_badges = _find_blue_up_badges(frame, 40, 490, 560, 880)
            inv_badges = _find_blue_up_badges(frame, 40, 920, 690, 1140)
            empty_slot = next(
                ((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t in ("可镶嵌", "未镶嵌", "点击镶嵌") and 490 <= y <= 880),
                None,
            )
            if not slot_badges and not inv_badges and not empty_slot:
                break
            target_pt = (
                (inv_badges[0][0] - 20, inv_badges[0][1] + 20)
                if inv_badges
                else (empty_slot or (slot_badges[0][0] - 20, slot_badges[0][1] + 15))
            )
            _tap(sess, *target_pt)
            time.sleep(0.9)
            _, p_items, p_joined = _snap(sess)
            if _dismiss_spend_guard(sess, p_items, p_joined, stats, f"gems_slot{idx}_modal"):
                break
            act_btn = next(
                (
                    (x + w // 2, y + h // 2)
                    for t, (x, y, w, h) in p_items
                    if t in ("镶嵌", "替换", "升级", "合成", "一键镶嵌") and 400 <= y <= 1130
                ),
                None,
            )
            if act_btn:
                _tap(sess, *act_btn)
                time.sleep(0.85)
                _, after_items, after_joined = _snap(sess)
                if _dismiss_spend_guard(sess, after_items, after_joined, stats, f"gems_slot{idx}_after"):
                    break
                _dismiss_reward_popups(sess)
                stats.actions["gems"] += 1
            else:
                # Close modal safely without touching '卸下'
                _tap(sess, 360, 180)
                time.sleep(0.6)
                break
    stats.notes.append("gems:checked_5_slots")
    print(f"[AutoUpgrade:gems] Actions={stats.actions['gems']}", flush=True)


def _upgrade_relics(sess: "MaaSession", stats: UpgradeStats) -> None:
    if not go_true_home(sess):
        stats.notes.append("relics:home_failed")
        return
    _tap(sess, 664, 982)
    time.sleep(1.1)
    _tap(sess, 360, 830)
    time.sleep(1.3)
    _, items, joined = _snap(sess)
    if "图鉴" not in joined:
        stats.notes.append("relics:tujian_not_opened")
        return
    relic_hit = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "古遗物" in t), (652, 416))
    _tap(sess, *relic_hit)
    time.sleep(1.2)
    _tap(sess, 360, 638)
    time.sleep(1.3)
    _, _, outer_j = _snap(sess)
    if "古遗物图鉴" not in outer_j and "森罗遗珍" not in outer_j:
        stats.notes.append("relics:outer_not_opened")
        return

    # Enter first nation card (森之国) to expose nation bottom tabs
    _tap(sess, 318, 278)
    time.sleep(1.2)
    nation_tabs = [
        ("森之国", (230, 1216)),
        ("山之国", (380, 1216)),
        ("泽之国", (526, 1216)),
        ("龙之国", (670, 1216)),
    ]
    checked = 0
    for n_name, tab_xy in nation_tabs:
        _tap(sess, *tab_xy)
        time.sleep(0.95)
        frame, items, joined = _snap(sess)
        if _dismiss_spend_guard(sess, items, joined, stats, f"relics_{n_name}"):
            break
        checked += 1
        badges = _find_blue_up_badges(frame, 20, 220, 700, 1140) + _find_red_dot_badges(frame, 20, 220, 700, 1140)
        visited: list[tuple[int, int]] = []
        for bx, by in badges[:6]:
            if any(abs(bx - vx) < 40 and abs(by - vy) < 40 for vx, vy in visited):
                continue
            visited.append((bx, by))
            _tap(sess, max(60, bx - 40), min(1100, by + 40))
            time.sleep(1.0)
            _, r_items, r_joined = _snap(sess)
            if _dismiss_spend_guard(sess, r_items, r_joined, stats, f"relics_{n_name}_item"):
                continue
            act_btn = next(
                (
                    (x + w // 2, y + h // 2)
                    for t, (x, y, w, h) in r_items
                    if t in ("激活", "升星", "升级", "觉醒", "一键升级", "一键激活", "领取") and 350 <= y <= 1130
                ),
                None,
            )
            if act_btn:
                _tap(sess, *act_btn)
                time.sleep(0.9)
                _, a_items, a_joined = _snap(sess)
                if not _dismiss_spend_guard(sess, a_items, a_joined, stats, f"relics_{n_name}_after"):
                    _dismiss_reward_popups(sess)
                    stats.actions["relics"] += 1
            _tap(sess, 360, 140)
            time.sleep(0.7)
    note = f"relics:checked_{checked}_nations"
    stats.notes.append(note)
    print(f"[AutoUpgrade:relics] Actions={stats.actions['relics']} ({note})", flush=True)


def _upgrade_costumes(sess: "MaaSession", stats: UpgradeStats) -> None:
    """Upgrade free 潮流等级 or free unlocked wardrobe attributes without touching paid cosmetics."""
    if not _enter_character_panel(sess):
        stats.notes.append("costumes:enter_char_failed")
        return
    # Top-right wardrobe button (655, 138)
    _tap(sess, 655, 138)
    time.sleep(1.4)
    frame, items, joined = _snap(sess)
    if "潮流等级" not in joined and "幻装" not in joined:
        stats.notes.append("costumes:page_not_opened")
        return

    trend_ratio = None
    for t, (_, y, _, _) in items:
        if 590 <= y <= 665:
            m = re.search(r"(\d{1,5})\s*/\s*(\d{1,5})", t.replace(" ", ""))
            if m:
                trend_ratio = (int(m.group(1)), int(m.group(2)))
                break

    if trend_ratio and trend_ratio[0] >= trend_ratio[1] > 0:
        up_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t == "升级" and 580 <= y <= 680), (560, 636))
        _tap(sess, *up_btn)
        time.sleep(1.0)
        _, a_items, a_joined = _snap(sess)
        if not _dismiss_spend_guard(sess, a_items, a_joined, stats, "costumes_trend"):
            _dismiss_reward_popups(sess)
            stats.actions["costumes"] += 1

    # Check owned cosmetics list for free activation/upgrade badges (never tick '全部' or tap '幻彩/装潢/形象重塑')
    frame, items, joined = _snap(sess)
    badges = _find_blue_up_badges(frame, 20, 780, 700, 1140) + _find_red_dot_badges(frame, 20, 780, 700, 1140)
    for bx, by in badges[:4]:
        _tap(sess, max(60, bx - 25), min(1120, by + 25))
        time.sleep(0.85)
        _, c_items, c_joined = _snap(sess)
        if _dismiss_spend_guard(sess, c_items, c_joined, stats, "costumes_item"):
            break
        act_btn = next(
            ((x + w // 2, y + h // 2) for t, (x, y, w, h) in c_items if t in ("激活", "升级", "领取") and 580 <= y <= 1120),
            None,
        )
        if act_btn:
            _tap(sess, *act_btn)
            time.sleep(0.85)
            _, a_items, a_joined = _snap(sess)
            if not _dismiss_spend_guard(sess, a_items, a_joined, stats, "costumes_item_after"):
                _dismiss_reward_popups(sess)
                stats.actions["costumes"] += 1

    stats.notes.append(f"costumes:trend={trend_ratio}")
    print(f"[AutoUpgrade:costumes] Actions={stats.actions['costumes']} (trend={trend_ratio})", flush=True)


def _claim_overview_gifts(sess: "MaaSession", stats: UpgradeStats) -> None:
    if not go_true_home(sess):
        stats.notes.append("gifts:home_failed")
        return
    _tap(sess, 664, 982)
    time.sleep(1.1)
    _tap(sess, 488, 962)
    time.sleep(1.3)
    _, _, joined = _snap(sess)
    if "馈赠" not in joined:
        stats.notes.append("gifts:overview_not_opened")
        return
    _claim_all_free_gifts(sess, stats, "overview_gifts", max_clicks=25)


def run_auto_upgrade(
    sess: "MaaSession",
    targets: list[str] | None = None,
) -> UpgradeStats:
    """Run zero-diamond auto-upgrades across equipment, gems, skills, pets, relics, costumes, and gifts."""
    from zjcs_cli import read_game_stats

    all_targets = ["equipment", "gems", "skills", "pets", "relics", "costumes", "gifts"]
    selected = [t.strip().lower() for t in (targets or all_targets) if t.strip()]
    if "all" in selected:
        selected = all_targets

    stats = UpgradeStats()
    go_true_home(sess)
    stats.before_stats = read_game_stats(sess, go_home_first=False)
    start_diamonds = stats.before_stats.get("diamonds")
    print(f"[AutoUpgrade] Starting targets={selected} | before={stats.before_stats}", flush=True)

    handlers = {
        "equipment": _upgrade_equipment,
        "gems": _upgrade_gems,
        "skills": _upgrade_skills,
        "pets": _upgrade_pets,
        "relics": _upgrade_relics,
        "costumes": _upgrade_costumes,
        "gifts": _claim_overview_gifts,
    }
    for name in selected:
        fn = handlers.get(name)
        if fn is None:
            stats.notes.append(f"unknown_target:{name}")
            continue
        fn(sess, stats)
        go_true_home(sess)

    go_true_home(sess)
    stats.after_stats = read_game_stats(sess, go_home_first=False)
    print(
        f"[AutoUpgrade] Finished: actions={stats.actions} spend_guards={stats.spend_guards_triggered} "
        f"before={stats.before_stats.get('power')}(💎{start_diamonds}) -> "
        f"after={stats.after_stats.get('power')}(💎{stats.after_stats.get('diamonds')})",
        flush=True,
    )
    return stats
