#!/usr/bin/env python3
"""Zero-token OpenCV + MaaFramework local-OCR world explorer v2 for 《杖剑传说》."""
from __future__ import annotations

import json
import math
import os
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np

from local_vlm_rescue import (
    FOX_PUZZLE_ACTION_KEYWORDS,
    FOX_PUZZLE_ITEM_KEYWORDS,
    FOX_PUZZLE_SCREEN_KEYWORDS,
    RMB_FORBIDDEN_KEYWORDS,
    SPEND_KEYWORDS,
    STRICT_FORBIDDEN_SPEND_KEYWORDS,
    VlmRescueConfig,
    check_vlm_health,
    ensure_vlm_ready,
    has_spend_risk as _has_spend_risk,
    is_safe_fox_puzzle_solve as _is_safe_fox_puzzle_solve,
    request_vlm_rescue,
    validate_rescue_decision,
)

if TYPE_CHECKING:
    from zjcs_cli import MaaSession

# Verified 720x1280 HUD boundaries & world landmarks
MINIMAP_CENTER = (616, 176)
MINIMAP_RADIUS = 58
AVATAR_CENTER = (358, 660)

# Safe clickable map playfield (strictly excludes top bars, minimap, right icons, quest/chat/nav)
SAFE_MAP_RECT = (45, 135, 545, 895)  # x1, y1, x2, y2
# Tight top-right stamina digits box matching maazjcs EnergyMainNumbers (excludes left lightning icon)
STAMINA_TIGHT_ROI = [610, 20, 105, 70]

MODAL_CONFIRM_WORDS = ("确定", "确认", "继续", "前往", "进入", "领取", "挑战", "开始战斗", "进入战斗")

WALL_GATE_KEYWORDS = ("等级不足", "需要达到", "暂未开放", "请先完成", "解锁条件", "未解锁")
COMBAT_ACTIVE_KEYWORDS = ("倍速", "x2", "x3", "跳过", "回合", "战斗中")


@dataclass
class WorldStats:
    steps: int = 0
    moves: int = 0
    maps_completed: int = 0
    combats_entered: int = 0
    wins: int = 0
    defeats: int = 0
    consecutive_defeats: int = 0
    dialogues: int = 0
    popups_dismissed: int = 0
    spend_guards_triggered: int = 0
    vlm_rescue_calls: int = 0
    vlm_rescue_executed: int = 0
    vlm_rescue_blocked: int = 0
    start_stamina: int | None = None
    end_stamina: int | None = None
    start_progress: tuple[int, int] | None = None
    end_progress: tuple[int, int] | None = None
    coords_visited: list[tuple[str, int, int]] = field(default_factory=list)
    maps_seen: list[str] = field(default_factory=list)
    stop_reason: str = ""


def _ocr(sess: "MaaSession", frame: np.ndarray, roi: list[int] | None = None) -> list[tuple[str, tuple[int, int, int, int]]]:
    from maa.pipeline import JOCR, JRecognitionType

    td = sess.tasker.post_recognition(
        JRecognitionType.OCR,
        JOCR(roi=roi or [0, 0, 720, 1280]),
        frame,
    ).wait().get()
    if not td or not td.node_id_list:
        return []
    nd = sess.tasker.get_node_detail(td.node_id_list[0])
    out = []
    for r in nd.recognition.all_results:
        txt = r.text.strip()
        if txt:
            bx, by, bw, bh = tuple(r.box) if not hasattr(r.box, "x") else (r.box.x, r.box.y, r.box.w, r.box.h)
            out.append((txt, (int(bx), int(by), int(bw), int(bh))))
    return out


def _template_match(sess: "MaaSession", frame: np.ndarray, templates: list[str], roi: list[int], threshold: float = 0.78):
    from maa.pipeline import JRecognitionType, JTemplateMatch

    td = sess.tasker.post_recognition(
        JRecognitionType.TemplateMatch,
        JTemplateMatch(roi=roi, template=templates, threshold=threshold),
        frame,
    ).wait().get()
    if not td or not td.node_id_list:
        return None
    best = sess.tasker.get_node_detail(td.node_id_list[0]).recognition.best_result
    if best is None:
        return None
    bx, by, bw, bh = tuple(best.box) if not hasattr(best.box, "x") else (best.box.x, best.box.y, best.box.w, best.box.h)
    return int(bx), int(by), int(bw), int(bh)


def _tap(sess: "MaaSession", x: int, y: int, jitter: int = 4) -> None:
    tx = max(8, min(712, int(x + random.randint(-jitter, jitter))))
    ty = max(8, min(1272, int(y + random.randint(-jitter, jitter))))
    sess.controller.post_click(tx, ty).wait()


def _parse_stamina(
    items: list[tuple[str, tuple[int, int, int, int]]],
    require_roi_bounds: bool = True,
    ref_stamina: int | None = None,
) -> int | None:
    for txt, (x, y, _, _) in items:
        if (not require_roi_bounds) or (y < 95 and x > 500):
            m = re.search(r"(\d+)\s*/\s*600", txt.replace(" ", ""))
            if m:
                raw_d = m.group(1)
                # Ignore clipped leading-digit artifacts like "00/600" or "05/600", while keeping true 0..9/600
                if len(raw_d) >= 2 and raw_d.startswith("0"):
                    continue
                if len(raw_d) <= 2:
                    prefix_tokens = [
                        (dx, d_txt)
                        for d_txt, (dx, dy, dw, _) in items
                        if d_txt.isdigit()
                        and dx >= 605
                        and 1 <= len(d_txt) <= 2
                        and abs(dy - y) <= 18
                        and 0 <= x - (dx + dw) <= 28
                    ]
                    if prefix_tokens:
                        prefix_tokens.sort(key=lambda item: item[0], reverse=True)
                        combined = prefix_tokens[0][1] + raw_d
                        if not (len(combined) >= 2 and combined.startswith("0")):
                            comb_val = int(combined)
                            base_val = int(raw_d)
                            if comb_val <= 1500 and (
                                ref_stamina is None
                                or (comb_val <= ref_stamina + 25 and abs(comb_val - ref_stamina) < abs(base_val - ref_stamina))
                            ):
                                raw_d = combined
                # Strip stray leading icon-misread digits on >=4-digit OCR except real overflow 1xxx/600
                if len(raw_d) >= 4:
                    if ref_stamina is not None and ref_stamina < 600:
                        chosen = None
                        for k in (len(raw_d) - 3, len(raw_d) - 2):
                            if k <= 0:
                                continue
                            tail = raw_d[k:]
                            if len(tail) >= 2 and tail.startswith("0"):
                                continue
                            c = int(tail)
                            if 0 <= c <= ref_stamina + 25:
                                chosen = c
                                break
                        val = chosen if chosen is not None else (
                            int(raw_d) if (len(raw_d) == 4 and raw_d.startswith("1")) else int(raw_d[-3:])
                        )
                    else:
                        val = int(raw_d) if (len(raw_d) == 4 and raw_d.startswith("1")) else int(raw_d[-3:])
                else:
                    val = int(raw_d)

                # Strip 1-2 icon-misread leading digits when reading spikes far above ref_stamina (e.g. 52->452, 17->417, 3->43)
                if ref_stamina is not None and val > ref_stamina + 25 and len(raw_d) >= 2:
                    for k in (1, 2):
                        if k >= len(raw_d):
                            break
                        tail = raw_d[k:]
                        if len(tail) >= 2 and tail.startswith("0"):
                            continue
                        c = int(tail)
                        if 0 <= c <= ref_stamina + 15 and ((ref_stamina - c) <= 80 or raw_d[0] in ("4", "7")):
                            val = c
                            break

                if val < 0 or val > 2000:
                    continue
                return val
    return None


def _read_stamina_tight(
    sess: "MaaSession",
    frame: np.ndarray,
    ref_stamina: int | None = None,
) -> int | None:
    return _parse_stamina(
        _ocr(sess, frame, roi=STAMINA_TIGHT_ROI),
        require_roi_bounds=False,
        ref_stamina=ref_stamina,
    )


def _verify_stamina_before_stop(
    sess: "MaaSession",
    min_stamina: int,
    last_trusted_stamina: int | None,
    observed_stam: int,
) -> tuple[bool, int | None, bool]:
    """Verify low stamina via tight-ROI multi-frame OCR and HomePage fallback on >=15 drops or <10 clips."""
    from zjcs_cli import _is_on_home_screen, recover_to_home

    samples: list[int] = []
    for idx in range(3):
        if idx > 0:
            time.sleep(0.45)
        vf = sess.controller.post_screencap().wait().get()
        if vf is None:
            continue
        s = _read_stamina_tight(sess, vf, ref_stamina=last_trusted_stamina)
        if s is None:
            s = _parse_stamina(_ocr(sess, vf), require_roi_bounds=True, ref_stamina=last_trusted_stamina)
        if s is not None:
            samples.append(s)

    valid_high = [
        s
        for s in samples
        if s >= min_stamina
        and not (last_trusted_stamina is not None and (last_trusted_stamina - s) > 60)
        and not (last_trusted_stamina is not None and (s - last_trusted_stamina) > 40)
    ]
    if valid_high:
        return False, max(valid_high), False

    needs_home_check = (
        (last_trusted_stamina is None)
        or ((last_trusted_stamina - observed_stam) >= 15)
        or (observed_stam < 10)
    )
    if not needs_home_check:
        return True, (min(samples) if samples else observed_stam), False

    print(
        f"[StaminaVerify] Suspect drop {last_trusted_stamina}->{observed_stam} (samples={samples}); "
        "returning to 家园 for authoritative recheck",
        flush=True,
    )
    cur_f = sess.controller.post_screencap().wait().get()
    if cur_f is not None:
        cur_items = _ocr(sess, cur_f)
        if _parse_coords(cur_items) is not None:
            home_btn = _template_match(sess, cur_f, ["button/home.png"], roi=[3, 1147, 714, 133])
            if home_btn:
                _tap(sess, home_btn[0] + home_btn[2] // 2, home_btn[1] + home_btn[3] // 2, jitter=2)
            else:
                home_ocr = next(
                    ((bx + bw // 2, by + bh // 2) for t, (bx, by, bw, bh) in cur_items if "家园" in t and by > 1140),
                    None,
                )
                _tap(sess, *(home_ocr or (350, 1245)), jitter=2)
            time.sleep(1.8)

    chk_f = sess.controller.post_screencap().wait().get()
    chk_items = _ocr(sess, chk_f) if chk_f is not None else []
    if chk_f is None or _parse_coords(chk_items) is not None or not _is_on_home_screen(sess, chk_f):
        recover_to_home(sess, timeout_sec=12.0)
        chk_f = sess.controller.post_screencap().wait().get()
        chk_items = _ocr(sess, chk_f) if chk_f is not None else []
        if chk_f is not None and (
            _parse_coords(chk_items) is not None or any("羽之国" in t for t, _ in chk_items)
        ):
            _tap(sess, 350, 1245, jitter=2)
            time.sleep(1.5)

    home_tight_samples: list[int] = []
    home_full_samples: list[int] = []
    for idx in range(2):
        if idx > 0:
            time.sleep(0.5)
        hf = sess.controller.post_screencap().wait().get()
        if hf is None:
            continue
        hs_roi = _read_stamina_tight(sess, hf, ref_stamina=last_trusted_stamina)
        if hs_roi is not None:
            home_tight_samples.append(hs_roi)
        else:
            hs_full = _parse_stamina(_ocr(sess, hf), require_roi_bounds=True, ref_stamina=last_trusted_stamina)
            if hs_full is not None:
                home_full_samples.append(hs_full)

    pool = home_tight_samples or home_full_samples
    if last_trusted_stamina is not None:
        filtered = [s for s in pool if s <= last_trusted_stamina + 40]
        if filtered:
            pool = filtered
    home_stam = sorted(pool)[len(pool) // 2] if pool else None
    if home_stam is not None and home_stam >= min_stamina:
        return False, home_stam, True
    if home_stam is not None and home_stam < min_stamina:
        return True, home_stam, True
    if home_stam is None and last_trusted_stamina is not None and (
        (last_trusted_stamina - observed_stam) >= 15 or observed_stam < 10
    ):
        return False, last_trusted_stamina, True
    return True, observed_stam, True


def _parse_quest_and_progress(items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[str | None, tuple[int, int] | None]:
    region_title = None
    prog = None
    quest_items = [(txt, (x, y, bw, bh)) for txt, (x, y, bw, bh) in items if 940 <= y <= 1070 and x < 340]
    for txt, _ in quest_items:
        if ("探索" in txt or "深空" in txt or "前往" in txt) and region_title is None:
            region_title = txt
        if prog is None:
            m100 = re.search(r"(\d{1,3})\s*/\s*100(?!\d)", txt)
            if m100:
                cur = int(m100.group(1))
                if 0 <= cur <= 100:
                    prog = (cur, 100)
    if prog is None and not (region_title and "探索" in region_title):
        for txt, _ in quest_items:
            if "探索" in txt:
                continue
            m = re.search(r"(\d{1,3})\s*/\s*(\d{1,3})", txt)
            if m:
                cur, total = int(m.group(1)), int(m.group(2))
                if total >= 2 and 0 <= cur <= total:
                    prog = (cur, total)
                    break
    return region_title, prog


def _parse_coords(items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[str, int, int] | None:
    for txt, (x, y, _, _) in items:
        if 240 <= y <= 310 and x >= 450:
            clean = txt.replace("，", ",").replace("（", "(").replace("）", ")").replace(".", ",")
            m = re.search(r"([^\d(]+)?\((\d+)\s*,\s*(\d+)\)", clean)
            if m:
                name = (m.group(1) or "").strip().replace("—", "一")
                return name, int(m.group(2)), int(m.group(3))
    return None


_STORY_EXCLUDE_WORDS = (
    "推荐", "虚空", "界域", "等级", "战斗力", "解锁条件",
    "解锁道具", "道具不足", "激活条件", "激活奖励", "探索度", "多位阶压制", "家园",
    "玩家编号", "职业等级", "攻击", "生命", "防御", "速度", "幻兽", "装备", "战技",
    "秘法", "料理", "一键治疗", "确定", "确认", "取消", "关闭", "传送", "购买",
    "充值", "开始战斗", "进入战斗", "挑战", "伤害加成", "伤害抵抗", "古遗物", "套装属性", "限购",
)


def _load_avatar_tokens() -> tuple[str, ...]:
    """Load optional player nameplate tokens from env ZJCS_AVATAR_NAME or config/profile.json."""
    tokens: list[str] = []
    name = os.environ.get("ZJCS_AVATAR_NAME", "").strip()
    if not name:
        try:
            cfg_path = Path(__file__).resolve().parent / "config" / "profile.json"
            if cfg_path.exists():
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                name = str(cfg.get("device", {}).get("avatar_name") or cfg.get("avatar_name") or "").strip()
        except Exception:
            name = ""
    if name:
        tokens.append(name)
        if len(name) >= 5:
            tokens.extend([name[:5], name[-5:]])
    return tuple(dict.fromkeys(t for t in tokens if len(t) >= 3))


_CONFIGURED_AVATAR_TOKENS = _load_avatar_tokens()


def _detect_hud_avatar_name(items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[str, ...]:
    """Auto-detect player's name token from top-left HUD nameplate when not configured."""
    if _CONFIGURED_AVATAR_TOKENS:
        return _CONFIGURED_AVATAR_TOKENS
    for txt, (bx, by, _, _) in items:
        clean = txt.strip()
        if (
            by < 115
            and 60 <= bx <= 260
            and 2 <= len(clean) <= 16
            and not any(k in clean for k in ("级", "万", "亿", "/", ":", "：", "+", "%", "×"))
            and not clean.isdigit()
        ):
            out = [clean]
            if len(clean) >= 5:
                out.extend([clean[:5], clean[-5:]])
            return tuple(dict.fromkeys(out))
    return ()


def _detect_story_action(
    items: list[tuple[str, tuple[int, int, int, int]]],
    joined: str,
    center_joined: str,
    chat_box: tuple[int, int, int, int] | None = None,
    coords: tuple[str, int, int] | None = None,
    is_home: bool = False,
    attempt: int = 0,
) -> tuple[int, int, str] | None:
    """Detect dialogue choice pills, skip/continue buttons, or fullscreen cutscene advance clicks."""
    raw_joined = " ".join(t for t, _ in items)
    if (_has_spend_risk(center_joined) and not _is_safe_fox_puzzle_solve(center_joined)) or any(
        k in joined
        for k in (
            "玩家编号", "职业等级", "更换装备", "宝石镶嵌", "剩余生命", "其他属性",
            "其它属性", "角色属性", "主要属性", "综合", "细分",
            "古遗物", "套装属性", "伤害加成", "伤害抵抗", "国度扭蛋", "元素扭蛋",
            "解锁道具不足", "默认方案", "发送", "点击输入", "私聊", "跨服",
        )
    ):
        return None
    on_live_hud = (
        coords is not None
        or "界域挑战赛" in raw_joined
        or "虚空裂隙" in raw_joined
        or "推荐：" in raw_joined
        or any(t.startswith(("[界域]", "[世界]", "[公会]", "[队伍]")) for t, _ in items)
    )
    if on_live_hud and chat_box is None:
        return None
    has_subtitle = any(
        by >= 980
        and len(t) >= 6
        and not t.startswith("[")
        and not any(k in t for k in ("开采出了", "加入了", "采矿吧", "默认方案", "点击输入", "发送"))
        for t, (_, by, _, _) in items
    )
    has_storybook_nav = any(t in ("下一页", "下一章") for t, _ in items)
    prose_ys = [
        y
        for t, (x, y, _, _) in items
        if 60 <= x <= 160 and 380 <= y <= 1040 and len(t) >= 12 and not t.startswith("[")
    ]
    is_storybook = bool(has_storybook_nav or len(prose_ys) >= 4)
    min_choice_y = (max(prose_ys) + 45) if (is_storybook and prose_ys) else (895 if is_storybook else 680)
    max_choice_y = 1185 if is_storybook else 1070
    has_down_chevron = any(t in ("√", "く", "v", "V", "⌄") and 300 <= x <= 420 and 1130 <= y <= 1220 for t, (x, y, _, _) in items)
    already_voted_poll = bool(is_storybook and (re.search(r"\d+\s*%", joined) or ("的选择" in joined and "的是" not in joined)))
    actions: list[tuple[int, int, str]] = []

    skip_btn = next(
        (
            (x + w // 2, y + h // 2)
            for t, (x, y, w, h) in items
            if t in ("跳过", "点击继续", "全部跳过", "下一页", "下一章")
            or ("跳过" in t and len(t) <= 6 and not (coords is not None and x > 565 and 350 <= y <= 850))
        ),
        None,
    )
    if already_voted_poll:
        if skip_btn:
            actions.append((skip_btn[0], skip_btn[1], "next_page_voted"))
        else:
            actions.append((360, 900, "storybook_scroll_down"))

    if coords is None and not is_home and not ("星域" in joined and "探索度" in joined):
        choice_cands = [
            (x + w // 2, y + h // 2, t, y)
            for t, (x, y, w, h) in items
            if 160 <= x <= 540
            and min_choice_y <= y <= max_choice_y
            and len(t) >= (3 if is_storybook else 4)
            and t not in ("下一页", "下一章", "点击继续", "全部跳过", "跳过")
            and not any(ch in t for ch in "[]【】：:")
            and not ("的选择" in t and "的是" not in t)
            and not re.match(r"^[+\-\d.%万亿/]+$", t)
            and (
                _is_safe_fox_puzzle_solve(t)
                or not any(k.lower() in t.lower() for k in (_STORY_EXCLUDE_WORDS + _detect_hud_avatar_name(items)))
            )
        ]
        if choice_cands and (
            chat_box is not None
            or is_storybook
            or len(choice_cands) >= 2
            or (has_subtitle and ("？" in joined or "?" in joined or "企图" in joined or "怎么办" in joined or "怎么看" in joined))
        ):
            def _choice_priority(c: tuple[int, int, str, int]) -> tuple[int, int]:
                lbl = c[2]
                if (
                    any(k in lbl for k in FOX_PUZZLE_ACTION_KEYWORDS + FOX_PUZZLE_ITEM_KEYWORDS + ("自动", "跳过", "破解", "答案"))
                    and not any(bad in lbl for bad in RMB_FORBIDDEN_KEYWORDS)
                ):
                    return (0, c[3])
                if any(neg in lbl for neg in ("重置", "算了", "再想想", "离开", "不用")):
                    return (2, c[3])
                return (1, c[3])

            choice_cands.sort(key=_choice_priority)
            for cx, cy, label, _ in choice_cands:
                actions.append((cx, cy, f"choice:{label}"))

    if skip_btn and not already_voted_poll:
        actions.append((skip_btn[0], skip_btn[1], "skip"))

    if chat_box is not None:
        actions.append((chat_box[0] + chat_box[2] // 2, chat_box[1] + chat_box[3] // 2, "next_chat"))

    if is_storybook and coords is None and not is_home:
        end_btn = next(
            (
                (x + w // 2, y + h // 2, t)
                for t, (x, y, w, h) in items
                if (t in ("完成", "结束", "领取", "全部领取", "确认", "确定", "继续") and 600 <= y <= 1220)
                or (t in ("く", "<", "返回", "关闭") and x < 160 and y >= 1120)
            ),
            None,
        )
        if end_btn:
            actions.append((end_btn[0], end_btn[1], f"storybook_end:{end_btn[2]}"))
        if has_down_chevron and not skip_btn and not already_voted_poll:
            actions.append((360, 900, "storybook_scroll_down"))
        actions.append((360, 1100, "storybook_advance"))
    elif coords is None and not is_home and not ("星域" in joined and "探索度" in joined) and len(items) <= 18 and has_subtitle:
        actions.append((360, 1080, "fullscreen_next"))

    if not actions:
        return None
    if attempt > 0:
        if is_storybook and not skip_btn and not any(a[2] == "storybook_scroll_down" for a in actions):
            actions.append((360, 900, "storybook_scroll_down"))
        back_cand = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t in ("く", "<", "返回", "关闭") and x < 160 and y >= 1100), None)
        if back_cand:
            actions.append((back_cand[0], back_cand[1], "story_back"))
        actions.append((360, 1110, "story_fallback"))
        return actions[attempt % len(actions)]
    return actions[0]


def _inside_hud(x: int, y: int) -> bool:
    x1, y1, x2, y2 = SAFE_MAP_RECT
    if not (x1 <= x <= x2 and y1 <= y <= y2):
        return True
    if x < 295 and y < 145:
        return True
    if x > 460 and y < 310:
        return True
    if x > 565 and 300 <= y <= 840:
        return True
    return False


def _detect_offscreen_avatar_or_compass(frame: np.ndarray, avatar_visible: bool = True) -> tuple[int, int] | None:
    """Detect offscreen avatar indicator or yellow quest compass buoy along dark-map edges."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    # Bright daytime/toy maps have yellow scenery everywhere; always rely on Overview snap on bright frames.
    if float(hsv[200:850, 80:540, 2].mean()) >= 110.0:
        return None
    yellow = cv2.inRange(hsv, (14, 120, 150), (36, 255, 255))

    # Scan playfield edges only (exclude bottom nav slot (450..610, 1170..1265) to avoid tapping shop/tab buttons)
    edge_zones = [
        (10, 210, 105, 920),    # left edge
        (520, 310, 595, 920),   # inner right edge
        (615, 675, 710, 930),   # outer right edge below Void Rift
        (95, 115, 515, 195),    # top edge
        (95, 845, 515, 935),    # bottom edge above quest tracker
    ]
    best = None
    best_score = -1.0
    for rx1, ry1, rx2, ry2 in edge_zones:
        patch = yellow[ry1:ry2, rx1:rx2]
        cnt, _, stats, centroids = cv2.connectedComponentsWithStats(patch)
        for i in range(1, cnt):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if 110 <= area <= 3200:
                cx, cy = int(centroids[i][0]) + rx1, int(centroids[i][1]) + ry1
                score = area + (1000.0 if (not avatar_visible and cy > 600) else 0.0)
                if score > best_score:
                    best_score = score
                    best = (cx, cy)
    return best


def _find_avatar_center(items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[tuple[int, int], bool]:
    """Locate player's live screen position from the avatar nameplate when visible."""
    tokens = _detect_hud_avatar_name(items)
    if tokens:
        for txt, (x, y, w, h) in items:
            if y > 135 and any(tok in txt for tok in tokens):
                return (x + w // 2, max(160, y - 35)), True
    return AVATAR_CENTER, False


def _detect_minimap_frontier_directions(
    frame: np.ndarray,
    angle_penalties: dict[int, float],
    prefer_north_east: bool = False,
) -> list[tuple[float, float, float]]:
    """Run true walkable-corridor BFS on the top-right minimap to choose reachable move directions."""
    cx, cy, r = MINIMAP_CENTER[0], MINIMAP_CENTER[1], MINIMAP_RADIUS
    patch = frame[cy - r : cy + r + 1, cx - r : cx + r + 1]
    if patch.shape[0] < 2 * r or patch.shape[1] < 2 * r:
        return [(0.0, -1.0, 9.0)]

    h_img, w_img = patch.shape[:2]
    yy, xx = np.ogrid[:h_img, :w_img]
    dist_sq = (xx - r) ** 2 + (yy - r) ** 2
    inside_circle = dist_sq <= (r - 4) ** 2

    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    explored = ((h >= 95) & (h <= 142) & (s >= 20) & (v >= 35)) & inside_circle
    white_center = (dist_sq <= 10 ** 2) & (v >= 165)
    walkable = cv2.dilate((explored | white_center).astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1) > 0
    unexplored = (s <= 30) & (v >= 16) & (v <= 82) & inside_circle

    visited = np.zeros((h_img, w_img), dtype=bool)
    parent_x = np.full((h_img, w_img), -1, dtype=np.int16)
    parent_y = np.full((h_img, w_img), -1, dtype=np.int16)
    dist_map = np.full((h_img, w_img), -1, dtype=np.int32)

    q: deque[tuple[int, int]] = deque([(r, r)])
    visited[r, r] = True
    dist_map[r, r] = 0

    frontier_goals: list[tuple[int, int, int]] = []
    far_walkable_goals: list[tuple[int, int, int]] = []

    while q:
        px, py = q.popleft()
        d = int(dist_map[py, px])
        is_frontier = False
        for nx, ny in ((px - 2, py), (px + 2, py), (px, py - 2), (px, py + 2)):
            if 0 <= nx < w_img and 0 <= ny < h_img and unexplored[ny, nx]:
                is_frontier = True
                break
        if is_frontier and d >= 8:
            frontier_goals.append((px, py, d))
        elif d >= 14:
            far_walkable_goals.append((px, py, d))

        for nx, ny in ((px - 1, py), (px + 1, py), (px, py - 1), (px, py + 1)):
            if 0 <= nx < w_img and 0 <= ny < h_img and not visited[ny, nx] and walkable[ny, nx]:
                visited[ny, nx] = True
                parent_x[ny, nx] = px
                parent_y[ny, nx] = py
                dist_map[ny, nx] = d + 1
                q.append((nx, ny))

    def first_step_angle(gx: int, gy: int) -> int:
        cx_p, cy_p = gx, gy
        while dist_map[cy_p, cx_p] > 18:
            px, py = int(parent_x[cy_p, cx_p]), int(parent_y[cy_p, cx_p])
            if px < 0:
                break
            cx_p, cy_p = px, py
        return int((math.degrees(math.atan2(cy_p - r, cx_p - r)) + 360) % 360 // 30)

    sector_scores: dict[int, float] = {}
    goals = frontier_goals if frontier_goals else far_walkable_goals
    for gx, gy, d in goals:
        ang = first_step_angle(gx, gy)
        geo_boost = 1.0
        if prefer_north_east:
            if gy < r - 8:
                geo_boost = 2.2
            elif gx < r - 8:
                geo_boost = 1.4
        score = geo_boost / max(6.0, float(d)) * 20.0
        sector_scores[ang] = sector_scores.get(ang, 0.0) + score

    if not sector_scores:
        for ang in (6, 7, 8, 9, 10, 11, 0, 3):
            sector_scores[ang] = 1.0

    ranked = []
    for ang, sc in sector_scores.items():
        penalty = angle_penalties.get(ang, 0.0)
        eff = sc / (1.0 + penalty * 2.5)
        rad = math.radians(ang * 30 + 15)
        ranked.append((eff, math.cos(rad), math.sin(rad), ang))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [(ux, uy, float(ang)) for _, ux, uy, ang in ranked]


def _detect_minimap_frontier_v2(
    frame: np.ndarray,
    angle_penalties: dict[int, float],
    prefer_north_east: bool = False,
    ignore_poi: bool = False,
) -> list[tuple[float, float, float]]:
    """Walkable-corridor BFS on minimap supporting both bright and dimmed (位阶压制) tiles."""
    cx, cy = MINIMAP_CENTER
    r = MINIMAP_RADIUS
    h_img, w_img = frame.shape[:2]
    if cy - r < 0 or cy + r + 1 > h_img or cx - r < 0 or cx + r + 1 > w_img:
        return [(0.0, -1.0, 9.0)]

    patch = frame[cy - r : cy + r + 1, cx - r : cx + r + 1]
    yy, xx = np.ogrid[: 2 * r + 1, : 2 * r + 1]
    dist_c = np.sqrt((xx - r) ** 2 + (yy - r) ** 2)
    circle = dist_c <= (r - 2)

    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    b_ch = patch[:, :, 0].astype(np.int16)
    r_ch = patch[:, :, 2].astype(np.int16)

    # Walkable floor across biomes: detect indoor grey tile maps (奇巧钟楼/factories) vs bright/dark outdoor biomes
    center_s = float(np.median(sat[r - 12 : r + 13, r - 12 : r + 13]))
    center_v = float(np.median(val[r - 12 : r + 13, r - 12 : r + 13]))
    indoor_grey = (center_s <= 15.0 and center_v >= 111.0)
    dark_underground = (not indoor_grey) and (center_v < 72.0)
    poi = circle & (val >= 145) & (sat >= 90) & ((hue <= 34) | (hue >= 142))
    if indoor_grey:
        floor = circle & (val >= 111)
        walkable_u8 = ((floor | poi | (dist_c <= 8)).astype(np.uint8)) * 255
        walkable = cv2.morphologyEx(walkable_u8, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0
        dark_frontier = circle & (~walkable) & (sat <= 28) & (val >= 82) & (val <= 108)
    elif dark_underground:
        floor = circle & (sat <= 58) & (val >= max(44, int(center_v) - 6))
        walkable_u8 = ((floor | poi | (dist_c <= 8)).astype(np.uint8)) * 255
        walkable = cv2.morphologyEx(walkable_u8, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0
        raw_fog = circle & (~walkable) & (sat <= 20) & (val <= 44)
        dark_frontier = cv2.morphologyEx(raw_fog.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    else:
        cool_floor = circle & (sat <= 98) & (val >= 72)
        warm_floor = circle & (hue <= 35) & (val >= 72) & ((r_ch - b_ch) >= 12)
        vivid_floor = circle & (val >= 78)
        floor = cool_floor | warm_floor | vivid_floor
        walkable_u8 = ((floor | poi | (dist_c <= 8)).astype(np.uint8)) * 255
        # Close tiny 1-2px marker gaps without eroding narrow 1-tile stone bridges
        walkable = cv2.morphologyEx(walkable_u8, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0
        dark_frontier = circle & (~walkable) & (val <= 52)

    # Dynamically locate player white dot inside minimap (handles camera edge clamping like (618, 198))
    start_x, start_y = r, r
    white_mask = (dist_c <= r - 8) & (val >= 230) & (sat <= 35)
    wy_idx, wx_idx = np.where(white_mask)
    if len(wx_idx) > 0:
        dists_to_c = (wx_idx - r) ** 2 + (wy_idx - r) ** 2
        best_i = int(np.argmin(dists_to_c))
        near = ((wx_idx - wx_idx[best_i]) ** 2 + (wy_idx - wy_idx[best_i]) ** 2) <= 36
        start_x = int(np.round(np.mean(wx_idx[near])))
        start_y = int(np.round(np.mean(wy_idx[near])))
        walkable[max(0, start_y - 3) : start_y + 4, max(0, start_x - 3) : start_x + 4] = True

    q: deque[tuple[int, int]] = deque([(start_x, start_y)])
    dist_map = np.full((2 * r + 1, 2 * r + 1), -1, dtype=np.int32)
    parent_x = np.full((2 * r + 1, 2 * r + 1), -1, dtype=np.int32)
    parent_y = np.full((2 * r + 1, 2 * r + 1), -1, dtype=np.int32)
    dist_map[start_y, start_x] = 0

    poi_goals: list[tuple[int, int, int]] = []
    frontier_goals: list[tuple[int, int, int]] = []
    far_goals: list[tuple[int, int, int]] = []

    while q:
        px, py = q.popleft()
        d = int(dist_map[py, px])
        if poi[py, px] and d >= 10:
            poi_goals.append((px, py, d))
        if d >= 12:
            if np.any(dark_frontier[max(0, py - 2) : py + 3, max(0, px - 2) : px + 3]):
                frontier_goals.append((px, py, d))
            elif d >= 20:
                far_goals.append((px, py, d))
        for nx, ny in (
            (px + 1, py), (px - 1, py), (px, py + 1), (px, py - 1),
            (px + 1, py + 1), (px - 1, py - 1), (px + 1, py - 1), (px - 1, py + 1),
        ):
            if 0 <= nx < 2 * r + 1 and 0 <= ny < 2 * r + 1 and dist_map[ny, nx] < 0 and walkable[ny, nx]:
                dist_map[ny, nx] = d + 1
                parent_x[ny, nx] = px
                parent_y[ny, nx] = py
                q.append((nx, ny))

    def first_step_angle(gx: int, gy: int) -> int:
        cx_p, cy_p = gx, gy
        while dist_map[cy_p, cx_p] > 16:
            nx, ny = int(parent_x[cy_p, cx_p]), int(parent_y[cy_p, cx_p])
            if nx < 0:
                break
            cx_p, cy_p = nx, ny
        deg = (math.degrees(math.atan2(cy_p - start_y, cx_p - start_x)) + 360.0) % 360.0
        return int((deg + 15.0) % 360.0 // 30.0)

    sector_scores: dict[int, float] = {}
    if not ignore_poi:
        poi_by_sector: dict[int, float] = {}
        for gx, gy, d in poi_goals:
            ang = first_step_angle(gx, gy)
            poi_by_sector[ang] = poi_by_sector.get(ang, 0.0) + 60.0 / max(8.0, float(d))
        for ang, p_sc in poi_by_sector.items():
            sector_scores[ang] = sector_scores.get(ang, 0.0) + min(20.0, p_sc)

    for gx, gy, d in frontier_goals:
        ang = first_step_angle(gx, gy)
        geo_boost = 1.0
        if prefer_north_east:
            if gy < r - 8:
                geo_boost = 2.2
            elif gx < r - 8:
                geo_boost = 1.4
        sector_scores[ang] = sector_scores.get(ang, 0.0) + geo_boost * 20.0 / max(10.0, float(d))

    # Keep open long corridors scored alongside frontier edges so penalized dead-end walls yield smoothly
    far_weight = 0.45 if frontier_goals else 5.0
    for gx, gy, d in far_goals:
        ang = first_step_angle(gx, gy)
        sector_scores[ang] = sector_scores.get(ang, 0.0) + far_weight / max(16.0, float(d))

    if not sector_scores:
        for ang in (9, 6, 8, 10, 11, 0, 3):
            sector_scores[ang] = 1.0

    ranked = []
    for ang, sc in sector_scores.items():
        penalty = angle_penalties.get(ang, 0.0)
        eff = sc / (1.0 + penalty * 2.5)
        rad = math.radians(ang * 30.0)
        ranked.append((eff, math.cos(rad), math.sin(rad), ang))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [(ux, uy, float(ang)) for _, ux, uy, ang in ranked]


@dataclass
class StarCruiseStats:
    clears: int = 0
    story_logs_resolved: int = 0
    gifts_claimed: int = 0
    quests_claimed: int = 0
    milestones_seen: list[str] = field(default_factory=list)
    entered_world: bool = False
    stop_reason: str = ""


def run_star_cruise(
    sess: "MaaSession",
    max_clears: int = 40,
    claim_quests: bool = True,
    enter_world_on_pause: bool = False,
) -> StarCruiseStats:
    """Safely auto-clear eligible 位阶压制 star sectors, story logs, gifts & 100/100 quests."""
    from zjcs_cli import recover_to_home

    cstats = StarCruiseStats()
    no_more_env = False
    checked_gifts = False
    lever_taps = 0

    # Navigate from HomePage / 63 羽之国 to 星海巡游 if not already there
    f0 = sess.controller.post_screencap().wait().get()
    if f0 is not None:
        i0 = _ocr(sess, f0)
        j0 = " ".join(t for t, _ in i0 if not t.startswith("[界域]"))
        if "星海巡游" not in j0 and "航行记录" not in j0:
            if "羽之国" in j0:
                _tap(sess, 350, 1245)
                time.sleep(1.5)
                f0 = sess.controller.post_screencap().wait().get()
                i0 = _ocr(sess, f0) if f0 is not None else []
            qb = next(((x, y, w, h) for t, (x, y, w, h) in i0 if "探索" in t and 880 <= y <= 1060), None)
            if qb:
                _tap(sess, max(258, qb[0] + qb[2] + 35), max(1000, qb[1] - 4))
                time.sleep(1.6)
                fc = sess.controller.post_screencap().wait().get()
                if fc is not None:
                    ic = _ocr(sess, fc)
                    jc = " ".join(t for t, _ in ic)
                    if not _has_spend_risk(jc):
                        cbtn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in ic if t in ("确定", "确认", "前往") and 500 <= y <= 1000), None)
                        if cbtn:
                            _tap(sess, *cbtn)
                            time.sleep(2.2)

    for _ in range(220):
        frame = sess.controller.post_screencap().wait().get()
        if frame is None:
            time.sleep(0.8)
            continue
        items = _ocr(sess, frame)
        joined = " ".join(t for t, _ in items)

        if _has_spend_risk(joined) and any(k in joined for k in ("购买", "充值", "是否消耗", "花费")):
            cstats.stop_reason = "spend_risk_blocked"
            break
        if "快速清图中" in joined or "加载" in joined:
            time.sleep(1.4)
            continue
        if "点击空白处关闭" in joined or ("获得奖励" in joined and "领取奖励" not in joined):
            _tap(sess, 35, 180)
            time.sleep(0.9)
            continue
        if "清图完成" in joined:
            time.sleep(1.2)
            continue

        # Resolve 航行记录 story logs safely
        if "航行记录" in joined:
            claim_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "领取奖励" in t and y > 950), None)
            if claim_btn:
                _tap(sess, *claim_btn)
                cstats.story_logs_resolved += 1
                time.sleep(1.1)
                continue
            next_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "下一页" in t and y > 850), None)
            if "%" not in joined:
                opt1 = next(
                    (
                        (x + w // 2, y + h // 2)
                        for t, (x, y, w, h) in items
                        if 915 <= y <= 1190
                        and 150 <= x <= 420
                        and len(t) >= 3
                        and not any(k in t for k in ("下一页", "领取", "记录", "所有远航", "请做出"))
                    ),
                    None,
                )
                if opt1:
                    _tap(sess, *opt1)
                    time.sleep(0.7)
            if next_btn:
                _tap(sess, *next_btn)
                time.sleep(1.0)
                continue
            sess.controller.post_swipe(360, 950, 360, 500, 350).wait()
            time.sleep(0.8)
            continue

        if "星海巡游" in joined or "巡游馈赠" in joined:
            if "巡游馈赠" in joined:
                btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t in ("领取", "可领取") and x > 450), None)
                if btn:
                    _tap(sess, *btn)
                    cstats.gifts_claimed += 1
                    time.sleep(1.0)
                    continue
                _tap(sess, 292, 1221)
                time.sleep(1.0)
                continue

            m_mile = re.search(r"0\d{3}", joined)
            cur_m = m_mile.group(0) if m_mile else "?"
            if cur_m != "?" and (not cstats.milestones_seen or cstats.milestones_seen[-1] != cur_m):
                cstats.milestones_seen.append(cur_m)
                no_more_env = False
                checked_gifts = False

            qc = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "快速完成" in t and x < 260 and 760 <= y <= 920), None)
            if qc:
                if cstats.clears >= max_clears:
                    cstats.stop_reason = f"max_clears ({max_clears}) at {cur_m}"
                    break
                _tap(sess, *qc)
                cstats.clears += 1
                time.sleep(1.8)
                continue

            if not no_more_env:
                _tap(sess, 522, 922)
                time.sleep(1.1)
                fn = sess.controller.post_screencap().wait().get()
                if fn is not None and "航行记录" not in " ".join(t for t, _ in _ocr(sess, fn)):
                    no_more_env = True
                continue

            if not checked_gifts:
                checked_gifts = True
                _tap(sess, 567, 1221)
                time.sleep(1.1)
                continue

            # Fallback for 0052 end-state cockpit glowing lever + red '!' badge (x=460..690, y=975..1130)
            if lever_taps < 3:
                lever_roi = frame[975:1130, 460:690]
                if lever_roi.size > 0:
                    lhsv = cv2.cvtColor(lever_roi, cv2.COLOR_BGR2HSV)
                    red_badge = int(
                        np.sum(
                            (((lhsv[:, :, 0] <= 10) | (lhsv[:, :, 0] >= 170)) & (lhsv[:, :, 1] >= 150) & (lhsv[:, :, 2] >= 150))
                        )
                    )
                    if red_badge >= 35:
                        lever_taps += 1
                        _tap(sess, 546, 1032)
                        print(f"[StarCruise] Pulled red-badged cockpit lever at (546, 1032) (red_px={red_badge})", flush=True)
                        time.sleep(2.2)
                        continue

            cstats.stop_reason = f"no_quick_clear at {cur_m}"
            if enter_world_on_pause:
                _tap(sess, 360, 480)
                time.sleep(3.5)
                cstats.entered_world = True
            break

        if _parse_coords(items) is not None and enter_world_on_pause:
            cstats.entered_world = True
            cstats.stop_reason = "entered_live_world"
            break

        # Handle fullscreen cutscene / dialogue choices triggered during Star Cruise transitions
        center_j = " ".join(t for t, (_, by, _, _) in items if 240 <= by <= 940)
        sc_story = _detect_story_action(items, joined, center_j, coords=None, is_home=False)
        if sc_story:
            _tap(sess, sc_story[0], sc_story[1])
            time.sleep(0.9)
            continue

        cstats.stop_reason = "not_in_star_cruise"
        break

    if claim_quests and not enter_world_on_pause:
        recover_to_home(sess, timeout_sec=14.0)
        fh = sess.controller.post_screencap().wait().get()
        if fh is not None and any("羽之国" in t for t, _ in _ocr(sess, fh)):
            _tap(sess, 350, 1245)
            time.sleep(1.5)
        for _ in range(95):
            fq = sess.controller.post_screencap().wait().get()
            if fq is None:
                break
            iq = _ocr(sess, fq)
            jq = " ".join(t for t, _ in iq if not t.startswith("[界域]"))
            if "点击空白处关闭" in jq:
                _tap(sess, 360, 1180)
                time.sleep(0.7)
                continue
            q100 = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in iq if x < 300 and 880 <= y <= 1050 and "100/100" in t), None)
            if not q100:
                break
            _tap(sess, *q100)
            cstats.quests_claimed += 1
            time.sleep(1.0)

    print(
        f"[StarCruise] reason={cstats.stop_reason} clears={cstats.clears} stories={cstats.story_logs_resolved} "
        f"gifts={cstats.gifts_claimed} quests={cstats.quests_claimed} milestones={cstats.milestones_seen}",
        flush=True,
    )
    return cstats


def _detect_playfield_targets(
    frame: np.ndarray,
    cooldown_pts: list[tuple[int, int, float]],
    now: float,
    avatar_pos: tuple[int, int] = AVATAR_CENTER,
) -> list[tuple[int, int, str]]:
    """Detect interactive colorful objects (portals, chests, monsters, NPCs) in safe playfield."""
    x1, y1, x2, y2 = SAFE_MAP_RECT
    roi = frame[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

    red1 = cv2.inRange(hsv, (0, 150, 140), (10, 255, 255))
    red2 = cv2.inRange(hsv, (170, 150, 140), (179, 255, 255))
    gold = cv2.inRange(hsv, (16, 145, 165), (34, 255, 255))
    cyan = cv2.inRange(hsv, (85, 130, 150), (108, 255, 255))

    mask = cv2.bitwise_or(cv2.bitwise_or(red1, red2), cv2.bitwise_or(gold, cyan))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

    cnt, _, stats, centroids = cv2.connectedComponentsWithStats(mask)
    candidates: list[tuple[float, int, int, str]] = []
    for i in range(1, cnt):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if not (90 <= area <= 4500):
            continue
        cx = int(centroids[i][0]) + x1
        cy = int(centroids[i][1]) + y1
        if _inside_hud(cx, cy):
            continue
        if math.hypot(cx - avatar_pos[0], cy - avatar_pos[1]) < 95 or (
            abs(cx - avatar_pos[0]) <= 55 and -25 <= (cy - avatar_pos[1]) <= 115
        ):
            continue
        if any(math.hypot(cx - px, cy - py) < 42 and now < exp for px, py, exp in cooldown_pts):
            continue
        dist = math.hypot(cx - avatar_pos[0], cy - avatar_pos[1])
        score = min(area, 1500) / max(dist, 60.0)
        candidates.append((score, cx, cy, f"object(area={area})"))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [(cx, cy, label) for _, cx, cy, label in candidates[:6]]


def _quest_crosshair_xy(items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[int, int]:
    """Locate yellow quest-locator crosshair on bottom-left quest card (default ~(286, 1018))."""
    qb_row = next(
        (
            (x, y, w, h)
            for t, (x, y, w, h) in items
            if ("探索" in t or "/100" in t) and 0 <= x <= 265 and 980 <= y <= 1055
        ),
        None,
    )
    if qb_row:
        x, y, w, h = qb_row
        return (min(300, max(280, x + w + 22)), max(1008, min(1030, y + h // 2)))
    return (286, 1018)


def _build_coords_none_escape_detours(
    loop_secs: set[int],
    cycle_idx: int,
) -> list[tuple[int, int, str]]:
    """Build a 3-step escape detour opposite to the oscillating sector cluster."""
    if loop_secs:
        mx = sum(math.cos(math.radians(s * 30.0)) for s in loop_secs)
        my = sum(math.sin(math.radians(s * 30.0)) for s in loop_secs)
        mag = math.hypot(mx, my)
        ex, ey = ((-mx / mag, -my / mag) if mag > 0.25 else (-1.0, 0.0))
    else:
        ex, ey = -1.0, 0.0
    ox, oy = -ey, ex
    opp_1 = (int(round(ex * 210)), int(round(ey * 210)), "Escape-Opp1")
    orth = (
        int(round((ex * 0.45 + ox * 0.85) * 210)),
        int(round((ey * 0.45 + oy * 0.85) * 210)),
        "Escape-Orth",
    )
    opp_2 = (int(round(ex * 220)), int(round(ey * 220)), "Escape-Opp2")
    escape_patterns = [
        [opp_1, orth, opp_2],
        [(-210, 0, "Escape-W"), (-150, 150, "Escape-SW"), (0, 220, "Escape-S")],
        [(-210, 0, "Escape-W"), (-150, -150, "Escape-NW"), (0, -220, "Escape-N")],
        [(210, 0, "Escape-E"), (150, 150, "Escape-SE"), (0, 220, "Escape-S")],
    ]
    return list(escape_patterns[cycle_idx % len(escape_patterns)])


def run_world_explorer(
    sess: "MaaSession",
    max_steps: int = 80,
    max_minutes: float = 10.0,
    min_stamina: int = 50,
    max_defeats: int = 3,
    max_no_progress: int = 18,
    initial_stamina: int | None = None,
    vlm_cfg: VlmRescueConfig | None = None,
) -> WorldStats:
    """Run zero-token v2 world exploration loop with combat awareness and multi-map chaining."""
    from zjcs_cli import _is_on_home_screen

    stats = WorldStats()
    vlm_active = bool(vlm_cfg and vlm_cfg.enabled)
    last_vlm_at = 0.0
    last_vlm_wake_at = 0.0
    recent_vlm_actions: list[str] = []
    if vlm_active and vlm_cfg is not None:
        vlm_ok, vlm_msg = ensure_vlm_ready(vlm_cfg)
        if vlm_ok:
            print(f"[VLM-Rescue] Enabled ({vlm_cfg.base_url} model={vlm_cfg.model} mode={vlm_cfg.coord_mode}): {vlm_msg}", flush=True)
        else:
            print(f"[VLM-Rescue] Health check failed ({vlm_msg}) -> fail-open to script-only mode", flush=True)
            vlm_active = False
    t_start = time.monotonic()
    deadline = t_start + max_minutes * 60.0
    last_coords: tuple[str, int, int] | None = None
    last_avatar_pos: tuple[int, int] | None = None
    last_frame: np.ndarray | None = None
    offscreen_streak = 0
    last_prog: tuple[int, int] | None = None
    last_region_name: str | None = None
    completed_regions: set[str] = set()
    visited_tile_set: set[tuple[str, int, int]] = set()
    stuck_moves = 0
    no_progress_steps = 0
    ug_no_prog = 0
    surfaced_from_pipe_at: float = 0.0
    missing_coords_streak = 0
    low_stamina_streak = 0
    last_trusted_stamina: int | None = (
        initial_stamina if (initial_stamina is not None and 0 <= initial_stamina <= 2000) else None
    )
    stamina_clip_cooldown_until: float = 0.0
    cooldown_pts: list[tuple[int, int, float]] = []
    object_blacklist_pts: list[tuple[tuple[str, int, int] | None, int, int, float]] = []
    portal_blacklist_coords: list[tuple[tuple[str, int, int] | None, int, int, float]] = []
    last_tap_point: tuple[int, int] | None = None
    last_tap_was_object = False
    angle_penalties_by_map: dict[str, dict[int, float]] = {}
    angle_penalties: dict[int, float] = angle_penalties_by_map.setdefault("", {})
    recent_coords_window: list[tuple[str, int, int]] = []
    tile_visits: dict[tuple[str, int, int], int] = {}
    detour_queue: list[tuple[int, int, str]] = []
    detour_cycle = 0
    coords_none_streak = 0
    coords_none_escape_cycle = 0
    recent_none_sectors: list[int] = []
    recent_none_frames: deque[np.ndarray] = deque(maxlen=4)
    last_sector_used: int | None = None
    last_map_name_seen: str | None = None
    poi_suppress_until: float = 0.0
    dialogue_streak = 0
    prev_story_fp: tuple[str, ...] | None = None
    same_story_repeats = 0
    combat_wait_streak = 0
    home_subtab_taps = 0
    spiral_idx = 0
    wall_gate_hits = 0
    fox_puzzle_attempts = 0
    last_locator_tap_at: float = 0.0

    print(
        f"[WorldExplorer v2] Starting: max_steps={max_steps}, max_minutes={max_minutes}, "
        f"min_stamina={min_stamina}, max_defeats={max_defeats}, max_no_progress={max_no_progress}",
        flush=True,
    )

    def _try_vlm_rescue(trigger: str) -> bool:
        nonlocal last_vlm_at, last_vlm_wake_at, last_tap_point, last_sector_used
        cur_now = time.monotonic()
        if not vlm_active or vlm_cfg is None:
            return False
        if cur_now - last_vlm_at < vlm_cfg.cooldown_sec:
            return False
        if stats.vlm_rescue_calls >= vlm_cfg.max_calls_per_wave:
            return False

        last_vlm_at = cur_now
        stats.vlm_rescue_calls += 1
        dec = request_vlm_rescue(
            frame,
            trigger=trigger,
            quest_title=quest_title,
            progress=prog,
            coords=coords,
            ocr_items=items,
            recent_actions=recent_vlm_actions,
            cfg=vlm_cfg,
        )
        if (
            dec is None
            and vlm_cfg.wake_cmd.strip()
            and cur_now - last_vlm_wake_at >= vlm_cfg.wake_cooldown_sec
        ):
            ok_now, _ = check_vlm_health(vlm_cfg, timeout_sec=2.0)
            if not ok_now:
                last_vlm_wake_at = cur_now
                woke_ok, woke_msg = ensure_vlm_ready(vlm_cfg)
                print(f"[VLM-Rescue] Mid-wave wake={'ok' if woke_ok else 'fail'} ({woke_msg})", flush=True)
                if woke_ok:
                    dec = request_vlm_rescue(
                        frame,
                        trigger=trigger,
                        quest_title=quest_title,
                        progress=prog,
                        coords=coords,
                        ocr_items=items,
                        recent_actions=recent_vlm_actions,
                        cfg=vlm_cfg,
                    )
        if dec is None:
            return False

        safe_dec, was_blocked, block_reason = validate_rescue_decision(
            dec,
            ocr_items=items,
            full_joined=joined,
            center_joined=center_joined,
            trigger=trigger,
        )
        if was_blocked:
            stats.vlm_rescue_blocked += 1
            if safe_dec.spend_risk:
                stats.spend_guards_triggered += 1

        print(
            f"[Step {stats.steps}] [VLM-Rescue trigger={trigger}] {safe_dec.action} ({safe_dec.x},{safe_dec.y}) "
            f"blocked={was_blocked}({block_reason}) {safe_dec.latency_ms:.0f}ms reason={safe_dec.reason!r}",
            flush=True,
        )
        act = safe_dec.action
        if act == "none":
            return False
        if act == "wait":
            stats.vlm_rescue_executed += 1
            stats.steps += 1
            recent_vlm_actions.append(f"{trigger}:wait")
            time.sleep(1.4)
            return True
        if act == "back":
            back_btn = next(
                ((bx + bw // 2, by + bh // 2) for txt, (bx, by, bw, bh) in items if txt.strip() in ("返回", "关闭") and by > 300),
                (79, 1218),
            )
            _tap(sess, *back_btn)
            stats.vlm_rescue_executed += 1
            stats.steps += 1
            recent_vlm_actions.append(f"{trigger}:back@{back_btn}")
            return True
        if act == "dismiss":
            _tap(sess, safe_dec.x or 35, safe_dec.y or 180, jitter=2)
            stats.vlm_rescue_executed += 1
            stats.steps += 1
            recent_vlm_actions.append(f"{trigger}:dismiss")
            return True
        if act == "swipe" and safe_dec.x is not None and safe_dec.y is not None and safe_dec.x2 is not None and safe_dec.y2 is not None:
            sess.controller.post_swipe(safe_dec.x, safe_dec.y, safe_dec.x2, safe_dec.y2, 380).wait()
            stats.vlm_rescue_executed += 1
            stats.steps += 1
            recent_vlm_actions.append(f"{trigger}:swipe({safe_dec.x},{safe_dec.y})->({safe_dec.x2},{safe_dec.y2})")
            return True
        if act == "tap" and safe_dec.x is not None and safe_dec.y is not None:
            _tap(sess, safe_dec.x, safe_dec.y)
            if trigger in ("stuck_moves", "coords_none", "no_progress") and not was_blocked:
                last_tap_point = (safe_dec.x, safe_dec.y)
                last_sector_used = None
                stats.moves += 1
            stats.vlm_rescue_executed += 1
            stats.steps += 1
            recent_vlm_actions.append(f"{trigger}:tap({safe_dec.x},{safe_dec.y})")
            return True
        return False

    while stats.steps < max_steps and time.monotonic() < deadline:
        now = time.monotonic()
        cooldown_pts = [p for p in cooldown_pts if p[2] > now]
        object_blacklist_pts = [b for b in object_blacklist_pts if b[3] > now]

        frame = sess.controller.post_screencap().wait().get()
        if frame is None:
            time.sleep(0.8)
            continue

        items = _ocr(sess, frame)
        joined = " ".join(t for t, _ in items if not t.startswith("[界域]"))
        center_items = [(t, b) for t, b in items if 70 <= b[0] <= 580 and 240 <= b[1] <= 940]
        center_joined = " ".join(t for t, _ in center_items)

        stam = _parse_stamina(items, ref_stamina=last_trusted_stamina)
        need_tight_stam = (
            stats.start_stamina is None
            or (stam is None and (last_trusted_stamina is None or last_trusted_stamina <= 100))
            or (stam is not None and (stam < min_stamina + 30 or 400 <= stam <= 499 or 700 <= stam <= 799))
            or (
                last_trusted_stamina is not None
                and stam is not None
                and ((last_trusted_stamina - stam) > 60 or (stam - last_trusted_stamina) > 40)
            )
        )
        if need_tight_stam:
            tight_stam = _read_stamina_tight(sess, frame, ref_stamina=last_trusted_stamina)
            if tight_stam is not None:
                stam = tight_stam

        suspect_stamina_drop = bool(
            stam is not None
            and last_trusted_stamina is not None
            and (
                (last_trusted_stamina - stam) >= 20
                or (stam < 10 and last_trusted_stamina >= 15)
            )
        )
        suspect_stamina_spike = bool(
            stam is not None
            and last_trusted_stamina is not None
            and (stam - last_trusted_stamina) > 40
        )
        if stam is not None and not suspect_stamina_drop and not suspect_stamina_spike:
            if stats.start_stamina is None:
                stats.start_stamina = stam
            stats.end_stamina = stam
            last_trusted_stamina = stam
        elif stam is not None and stats.start_stamina is None and not suspect_stamina_spike:
            stats.start_stamina = stam

        quest_title, prog = _parse_quest_and_progress(items)
        coords = _parse_coords(items)
        if coords is not None:
            missing_coords_streak = 0
            dialogue_streak = 0
            prev_story_fp = None
            same_story_repeats = 0
            combat_wait_streak = 0
            home_subtab_taps = 0
            fox_puzzle_attempts = 0
            coords_none_streak = 0
            coords_none_escape_cycle = 0
            recent_none_sectors.clear()
            recent_none_frames.clear()
            valid_map = coords[0] if len(coords[0]) >= 3 else ""
            vmap_key = valid_map or (last_map_name_seen or "")
            tile_visits[(vmap_key, coords[1], coords[2])] = tile_visits.get((vmap_key, coords[1], coords[2]), 0) + 1
            is_brand_new_map = bool(valid_map and valid_map not in stats.maps_seen)
            angle_penalties = angle_penalties_by_map.setdefault(valid_map or (last_map_name_seen or ""), {})
            if is_brand_new_map:
                detour_queue.clear()
                detour_cycle = 0
                stuck_moves = 0
                wall_gate_hits = 0
                poi_suppress_until = 0.0
                if "地下" in valid_map:
                    ug_no_prog = 0
            if valid_map:
                last_map_name_seen = valid_map
                if "地下" in valid_map:
                    ug_no_prog += 1
                else:
                    ug_no_prog = 0
            if not stats.coords_visited or stats.coords_visited[-1] != coords:
                stats.coords_visited.append(coords)
            if coords not in visited_tile_set:
                visited_tile_set.add(coords)
                no_progress_steps = 0
            if valid_map and valid_map not in stats.maps_seen:
                stats.maps_seen.append(valid_map)

        # Progress & multi-map chaining detection
        progress_improved = False
        if prog is not None:
            prev_prog = last_prog
            if stats.start_progress is None:
                stats.start_progress = prog
            if prev_prog is not None and (
                (prog[1] == prev_prog[1] and prog[0] > prev_prog[0])
                or (quest_title and last_region_name and quest_title != last_region_name)
            ):
                progress_improved = True
                no_progress_steps = 0
                ug_no_prog = 0
                wall_gate_hits = 0
                poi_suppress_until = 0.0
                coords_none_streak = 0
                coords_none_escape_cycle = 0
                recent_none_sectors.clear()
            stats.end_progress = prog
            last_prog = prog
            if quest_title:
                last_region_name = quest_title

            # If current map hit 100/100 (or valid non-explore N/N), clear detours & chain next objective!
            is_explore_prog = bool((quest_title and "探索" in quest_title) or (prev_prog is not None and prev_prog[1] == 100))
            is_map_completed = (
                prog == (100, 100)
                if is_explore_prog
                else (prog[1] >= 2 and prog[0] == prog[1])
            )
            if is_map_completed:
                reg_key = quest_title or last_map_name_seen or f"{prog[0]}/{prog[1]}"
                if reg_key not in completed_regions:
                    completed_regions.add(reg_key)
                    stats.maps_completed += 1
                detour_queue.clear()
                print(f"[Step {stats.steps}] MAP COMPLETED ({quest_title} {prog[0]}/{prog[1]}) -> chaining next objective!", flush=True)
                _tap(sess, *_quest_crosshair_xy(items))
                stats.steps += 1
                no_progress_steps = 0
                time.sleep(2.5)
                continue

        # 1. Fail-closed spending guard (strictly central modal region; allows safe beetle fox-puzzle solve)
        if _has_spend_risk(center_joined) and not _is_safe_fox_puzzle_solve(center_joined) and any(
            t in ("取消", "确定", "确认", "购买", "去充值", "立即购买")
            or "是否购买" in t or "是否消耗" in t or "花费" in t
            for t, _ in center_items
        ):
            stats.spend_guards_triggered += 1
            cancel_btn = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in center_items if t == "取消"), None)
            _tap(sess, *(cancel_btn or (35, 180)), jitter=2)
            print(f"[Step {stats.steps}] SPEND GUARD triggered -> dismissed safely", flush=True)
            stats.steps += 1
            time.sleep(0.7)
            continue

        # 2. Explicit level / unlock gate check: blacklist locked side-border & retreat before declaring wall
        if any(g in center_joined for g in WALL_GATE_KEYWORDS):
            _tap(sess, 35, 180, jitter=2)
            wall_gate_hits += 1
            if last_tap_point is not None:
                lx, ly = last_tap_point
                cooldown_pts.append((lx, ly, now + 300.0))
                portal_blacklist_coords.append((last_coords, lx, ly, now + 300.0))
                if not detour_queue:
                    rdx = -1 if lx >= 360 else 1
                    rdy = -1 if ly >= 600 else 1
                    detour_queue.extend(
                        [
                            (rdx * 210, 0, "GateRetreat-X"),
                            (rdx * 160, rdy * 150, "GateRetreat-Diag"),
                        ]
                    )
                last_tap_point = None
            if last_sector_used is not None:
                angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 10.0
                for nbr in ((last_sector_used - 1) % 12, (last_sector_used + 1) % 12):
                    angle_penalties[nbr] = angle_penalties.get(nbr, 0.0) + 5.0
            poi_suppress_until = now + 240.0
            print(
                f"[Step {stats.steps}] Locked border/gate ({wall_gate_hits}/5): {center_joined[:60]!r} -> blacklisted & retreating",
                flush=True,
            )
            if wall_gate_hits >= 5 or (wall_gate_hits >= 2 and no_progress_steps >= max_no_progress - 5):
                stats.stop_reason = f"unlock_gate_wall ({center_joined[:60]})"
                break
            stats.steps += 1
            time.sleep(0.9)
            continue

        # 3. Loading screen -> wait without wasting step budget
        if any(k in joined for k in ("加载", "稍候", "资源清单", "初始化")) and len(items) <= 8:
            time.sleep(1.5)
            continue

        # 4. Overview map ("星域...") -> exit back to live map, blacklist portal point & penalize sector that walked into it
        if ("星域" in joined and "探索度" in joined) or ("传送门" in joined and "失落神像" in joined):
            if last_tap_point is not None:
                lx, ly = last_tap_point
                cooldown_pts.append((lx, ly, now + 300.0))
                portal_blacklist_coords.append((last_coords, lx, ly, now + 300.0))
                last_tap_point = None
            if last_sector_used is not None:
                angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 4.0
            _tap(sess, 79, 1218)
            print(f"[Step {stats.steps}] Exited overview map (portal blacklisted 180s) -> back to live map", flush=True)
            stats.steps += 1
            time.sleep(1.2)
            continue

        # 4b2. Sector exit warp pad blocked until sector reaches 100% -> blacklist & move away
        if "该地图尚未全部探索完毕" in joined:
            if last_tap_point is not None:
                lx, ly = last_tap_point
                cooldown_pts.append((lx, ly, now + 300.0))
                portal_blacklist_coords.append((last_coords, lx, ly, now + 300.0))
                last_tap_point = None
            if last_sector_used is not None:
                angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 6.0

        # 4b3. Unmet unlock condition / missing key item / dimmed statue / void rift / return sewer pipe -> dismiss & blacklist target
        cur_q_str = quest_title or last_region_name or ""
        completed_surface_src = any(
            k in (last_map_name_seen or "")
            for k in ("哈帕迪二", "玩偶森林", "童话山谷", "发条旷野", "哈帕迪一")
        )
        is_down_pipe_cooldown = (
            ("通往地下" in joined or "封闭区域" in joined)
            and "传送" in joined
            and (
                (now - surfaced_from_pipe_at < 240.0)
                or (completed_surface_src and "地下" not in cur_q_str and "哈帕迪二" not in cur_q_str)
            )
        )
        is_return_pipe = (
            ("通往地上" in joined or "可返回" in joined)
            or (
                "下水管道" in joined
                and "通往地下" not in joined
                and "封闭区域" not in joined
                and "地下" in (last_map_name_seen or "")
            )
        ) and "传送" in joined
        # Once underground has >=12 steps without quest progress while seeking a surface quest, allow surfacing!
        if is_return_pipe and (ug_no_prog >= 12 or no_progress_steps >= 8) and "地下" not in cur_q_str:
            is_return_pipe = False
        is_void_rift = ("虚空裂隙" in joined and "裂隙掉落" in joined)
        if any(k in joined for k in ("解锁条件未达成", "条件未达成", "解锁道具不足", "道具不足", "依然暗淡的小神像")) or is_void_rift or is_return_pipe or is_down_pipe_cooldown:
            blk_ttl = 240.0 if is_down_pipe_cooldown else (90.0 if is_return_pipe else 180.0)
            if last_tap_point is not None:
                lx, ly = last_tap_point
                cooldown_pts.append((lx, ly, now + blk_ttl))
                portal_blacklist_coords.append((last_coords, lx, ly, now + blk_ttl))
                last_tap_point = None
            if last_sector_used is not None and not is_return_pipe:
                angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 8.0
            if not is_return_pipe and not is_void_rift:
                poi_suppress_until = now + 240.0
            if is_void_rift:
                _tap(sess, 360, 1230, jitter=2)
            else:
                _tap(sess, 35, 180, jitter=2)
            missing_coords_streak = 0
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Dismissed {'return-pipe' if is_return_pipe else 'unmet unlock/item'} prompt -> blacklisted target {int(blk_ttl)}s | ocr={joined[:100]!r}", flush=True)
            stats.steps += 1
            time.sleep(0.8)
            continue

        # 4b4. Story gate ("先去那边看看" / "很让人在意" barrier) -> advance dialogue & blacklist tap point
        if any(k in joined for k in ("先去那边看看", "很让人在意")):
            if last_tap_point is not None:
                lx, ly = last_tap_point
                cooldown_pts.append((lx, ly, now + 180.0))
                portal_blacklist_coords.append((last_coords, lx, ly, now + 180.0))
                last_tap_point = None
            if last_sector_used is not None:
                angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 8.0
            _tap(sess, 360, 1250)
            missing_coords_streak = 0
            stats.dialogues += 1
            print(f"[Step {stats.steps}] Story barrier prompt -> blacklisted tap 180s", flush=True)
            stats.steps += 1
            time.sleep(1.5)
            continue

        # 4b. Quest Details modal ("说明" & "探索度达到100%") -> dismiss safely
        if "说明" in joined and ("探索度达到100%" in joined or "绝无遗漏地探索" in joined):
            _tap(sess, 35, 180, jitter=2)
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Closed Quest Details modal", flush=True)
            stats.steps += 1
            time.sleep(0.8)
            continue

        # 4c. 星海巡游 screen -> run quick-clear if available, else click center purple rift (360, 480) to enter live map
        if coords is None and ("星海巡游" in joined or "巡游馈赠" in joined):
            qc = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "快速完成" in t and x < 260 and 760 <= y <= 920), None)
            if qc:
                _tap(sess, *qc)
                print(f"[Step {stats.steps}] Triggered 星海巡游 快速完成", flush=True)
                stats.steps += 1
                time.sleep(2.2)
            else:
                _tap(sess, 360, 480)
                print(f"[Step {stats.steps}] Entered live sector via purple rift (360, 480)", flush=True)
                stats.steps += 1
                time.sleep(3.2)
            continue

        # 4d. Fox-puzzle auto-solve via owned/in-game-purchased 圣金甲虫 / 黄金甲虫 (strictly 0-RMB)
        if _is_safe_fox_puzzle_solve(joined):
            solve_btn = next(
                (
                    (x + w // 2, y + h // 2, t)
                    for t, (x, y, w, h) in items
                    if 100 <= y <= 1180
                    and t not in ("取消", "重置", "退出", "返回", "关闭")
                    and any(k in t for k in FOX_PUZZLE_ACTION_KEYWORDS)
                ),
                None,
            ) or next(
                (
                    (x + w // 2, y + h // 2, t)
                    for t, (x, y, w, h) in items
                    if 100 <= y <= 1180
                    and t in ("使用", "破解", "跳过", "确定", "确认")
                ),
                None,
            )
            if solve_btn:
                _tap(sess, solve_btn[0], solve_btn[1])
                stats.popups_dismissed += 1
                no_progress_steps = 0
                missing_coords_streak = 0
                print(
                    f"[Step {stats.steps}] Fox-puzzle auto-solve confirmed via {solve_btn[2]!r} (beetle item, 0-diamond)",
                    flush=True,
                )
                stats.steps += 1
                time.sleep(1.6)
                continue

        if coords is None and any(k in joined for k in ("解谜成功", "破解成功", "谜题已解开")):
            done_btn = next(
                (
                    (x + w // 2, y + h // 2)
                    for t, (x, y, w, h) in items
                    if t in ("退出", "领取", "确定", "点击空白处关闭") or "空白" in t
                ),
                (360, 1180),
            )
            _tap(sess, *done_btn)
            no_progress_steps = 0
            fox_puzzle_attempts = 0
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Closed fox-puzzle completion overlay", flush=True)
            stats.steps += 1
            time.sleep(1.2)
            continue

        if (
            coords is None
            and not _is_on_home_screen(sess, frame)
            and any(k in joined for k in FOX_PUZZLE_SCREEN_KEYWORDS)
            and not ("星域" in joined and "探索度" in joined)
            and not ("星海巡游" in joined or "巡游馈赠" in joined)
            and not ("探索度达到100%" in joined or "绝无遗漏地探索" in joined)
        ):
            fox_btn = next(
                (
                    (x + w // 2, y + h // 2, t)
                    for t, (x, y, w, h) in items
                    if y >= 70
                    and t not in ("重置", "退出", "菲涅克的谜题")
                    and (
                        any(k in t for k in FOX_PUZZLE_ACTION_KEYWORDS)
                        or any(k in t for k in ("自动", "跳过", "破解", "小狐狸", "提示"))
                    )
                ),
                None,
            )
            if fox_btn and fox_puzzle_attempts < 3:
                _tap(sess, fox_btn[0], fox_btn[1])
                fox_puzzle_attempts += 1
                missing_coords_streak = 0
                print(f"[Step {stats.steps}] Tapped fox-puzzle button {fox_btn[2]!r} (attempt {fox_puzzle_attempts}/3)", flush=True)
                stats.steps += 1
                time.sleep(1.4)
                continue
            if fox_puzzle_attempts < 2:
                fx, fy = (645, 115) if fox_puzzle_attempts == 0 else (650, 175)
                _tap(sess, fx, fy)
                fox_puzzle_attempts += 1
                missing_coords_streak = 0
                print(f"[Step {stats.steps}] Tapped top-right fox icon candidate ({fx},{fy}) (attempt {fox_puzzle_attempts}/2)", flush=True)
                stats.steps += 1
                time.sleep(1.4)
                continue
            leave_hit = _template_match(
                sess,
                frame,
                [f"button/leave_button{i}.png" for i in range(1, 6)],
                roi=[10, 1170, 130, 100],
                threshold=0.68,
            )
            exit_pt = (
                (leave_hit[0] + leave_hit[2] // 2, leave_hit[1] + leave_hit[3] // 2)
                if leave_hit
                else next(
                    ((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if t in ("退出", "返回", "离开")),
                    (76, 1218),
                )
            )
            if last_tap_point is not None:
                lx, ly = last_tap_point
                cooldown_pts.append((lx, ly, now + 300.0))
                portal_blacklist_coords.append((last_coords, lx, ly, now + 300.0))
                last_tap_point = None
            _tap(sess, *exit_pt)
            fox_puzzle_attempts = 0
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Exited unsolved fox puzzle via {exit_pt} (blacklisted 300s)", flush=True)
            stats.steps += 1
            time.sleep(1.2)
            continue

        # 5. Combat defeat check
        if any(k in joined for k in ("战斗失败", "挑战失败", "战败")):
            stats.defeats += 1
            stats.consecutive_defeats += 1
            stats.popups_dismissed += 1
            _tap(sess, 360, 1180)
            time.sleep(0.5)
            _tap(sess, 35, 180)
            print(f"[Step {stats.steps}] Combat defeat ({stats.consecutive_defeats}/{max_defeats})", flush=True)
            stats.steps += 1
            if stats.consecutive_defeats >= max_defeats:
                stats.stop_reason = f"combat_power_wall ({max_defeats} defeats)"
                break
            time.sleep(0.8)
            continue

        # 6. Victory / reward / upgrade / click-blank overlay
        if any(k in joined for k in ("获得奖励", "点击空白处关闭", "战斗胜利", "恭喜获得", "升级成功")):
            if "战斗胜利" in joined:
                stats.wins += 1
                stats.consecutive_defeats = 0
                no_progress_steps = 0
            stats.popups_dismissed += 1
            blank = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "空白" in t), (360, 1180))
            _tap(sess, *blank)
            print(f"[Step {stats.steps}] Dismissed victory/reward overlay", flush=True)
            stats.steps += 1
            time.sleep(0.6)
            continue

        # 6b. Equipment comparison / character profile / team party / chat drawer / unexpected subpanel overlay
        avatar_toks = _detect_hud_avatar_name(items)
        has_live_world_signs = bool(
            quest_title is not None
            or "推荐：" in joined
            or any(by < 120 and ("级" in t or (avatar_toks and any(tok in t for tok in avatar_toks))) for t, (_, by, _, _) in items)
        )
        channel_tab_hits = sum(
            1
            for t, (_, by, _, _) in items
            if by < 420 and t in ("界域", "队伍", "世界", "公会", "私聊", "跨服")
        )
        is_chat_drawer = (
            "请输入聊天内容" in joined
            or "点击输入" in joined
            or "频道" in joined
            or ("发送" in joined and any(k in joined for k in ("界域", "队伍", "世界", "公会")))
            or (channel_tab_hits >= 3 and not has_live_world_signs and coords is None)
        )
        is_attr_modal = any(
            k in joined for k in ("角色属性", "主要属性", "其它属性", "其他属性")
        ) or ("攻击" in joined and "会心率" in joined and "格挡率" in joined)
        is_team_modal = "世界召集" in joined or "队伍目标" in joined or "允许队友邀请" in joined
        is_guild_card = "公会编号" in joined or "招募宣言" in joined or "总战力" in joined
        is_relic_modal = "古遗物" in joined or "套装属性" in joined or "国度扭蛋" in joined or "元素扭蛋" in joined
        if coords is None and (
            "更换装备" in joined
            or "宝石镶嵌" in joined
            or "详情" in joined
            or "玩家编号" in joined
            or "职业等级" in joined
            or is_attr_modal
            or is_team_modal
            or is_guild_card
            or is_relic_modal
            or is_chat_drawer
        ):
            if is_chat_drawer:
                _tap(sess, 45, 1228, jitter=2)
                close_used = (45, 1228)
            elif is_team_modal:
                _tap(sess, 72, 1218, jitter=2)
                close_used = (72, 1218)
            elif is_guild_card or is_relic_modal:
                _tap(sess, 35, 180, jitter=2)
                close_used = (35, 180)
            elif is_attr_modal:
                close_used = next(
                    (
                        (x + w // 2, y + h // 2)
                        for t, (x, y, w, h) in items
                        if x > 550 and 80 <= y <= 380 and len(t) <= 2 and t in ("×", "X", "x", "口", "L")
                    ),
                    (648, 118),
                )
                _tap(sess, *close_used, jitter=2)
                time.sleep(0.35)
                _tap(sess, 35, 180, jitter=2)
            elif "玩家编号" in joined or "职业等级" in joined:
                _tap(sess, 360, 1220, jitter=2)
                close_used = (360, 1220)
                time.sleep(0.5)
                _tap(sess, 35, 180, jitter=2)
            else:
                close_used = next(
                    (
                        (x + w // 2, y + h // 2)
                        for t, (x, y, w, h) in items
                        if (t in ("关闭", "返回") and y >= 155)
                        or (x > 550 and 80 <= y <= 380 and len(t) <= 2 and t in ("×", "X", "x", "口", "L"))
                    ),
                    (645, 190),
                )
                _tap(sess, *close_used, jitter=2)
                time.sleep(0.5)
                _tap(sess, 35, 180, jitter=2)
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Closed equipment/subpanel overlay via {close_used}", flush=True)
            stats.steps += 1
            time.sleep(1.0 if is_chat_drawer else 0.6)
            continue

        # 8. Combat & story-dungeon entry BEFORE dialogue check so dungeon lobbies never misread bottom chat
        fight_words = ("开始战斗", "进入战斗", "挑战") + (
            ("进入副本",) if (("副本" in joined or "组队" in joined) and not _has_spend_risk(joined)) else ()
        )
        fight_btn = next(
            (
                (x + w // 2, y + h // 2, t)
                for t, (x, y, w, h) in items
                if t in fight_words and 100 <= x <= 580 and 400 <= y <= 1150
            ),
            None,
        )
        if fight_btn:
            stats.combats_entered += 1
            _tap(sess, fight_btn[0], fight_btn[1])
            print(f"[Step {stats.steps}] Entered combat via {fight_btn[2]!r}", flush=True)
            stats.steps += 1
            no_progress_steps = 0
            for _ in range(12):
                time.sleep(1.3)
                b_frame = sess.controller.post_screencap().wait().get()
                if b_frame is None:
                    continue
                b_items = _ocr(sess, b_frame)
                b_joined = " ".join(t for t, _ in b_items)
                if any(k in b_joined for k in ("战斗胜利", "战斗失败", "挑战失败", "获得奖励", "点击空白处关闭", "更换装备", "通关", "离开副本", "开始战斗")):
                    break
                b_skip = next(((x + w // 2, y + h // 2) for t, (x, y, w, h) in b_items if "跳过" in t and y > 900), None)
                if b_skip:
                    _tap(sess, *b_skip)
            continue

        # 7. Dialogue / story cutscenes (choice pills take precedence over next_chat; cycle alternates if frame repeats)
        chat_box = _template_match(sess, frame, ["button/next_chat.png"], roi=[280, 1180, 160, 100])
        is_home_now = (coords is None and _is_on_home_screen(sess, frame))
        story_fp = tuple(t for t, (_, by, _, _) in items if 150 <= by <= 1150 and not t.startswith("[") and len(t) >= 2)[:14]
        probe_act = _detect_story_action(items, joined, center_joined, chat_box=chat_box, coords=coords, is_home=is_home_now)
        if probe_act:
            overlap = (
                len(set(story_fp) & set(prev_story_fp)) / max(1, len(set(story_fp) | set(prev_story_fp)))
                if prev_story_fp
                else 0.0
            )
            if prev_story_fp is not None and overlap >= 0.65:
                same_story_repeats += 1
            else:
                same_story_repeats = 0
            prev_story_fp = story_fp
            story_act = (
                _detect_story_action(
                    items,
                    joined,
                    center_joined,
                    chat_box=chat_box,
                    coords=coords,
                    is_home=is_home_now,
                    attempt=same_story_repeats,
                )
                or probe_act
            )
            dialogue_streak += 1
            if same_story_repeats >= 6 and same_story_repeats % 4 == 2 and _try_vlm_rescue("stagnant_dialogue"):
                stats.dialogues += 1
                time.sleep(0.8)
                continue
            if same_story_repeats >= 30 or dialogue_streak >= 90:
                stats.stop_reason = f"stagnant_dialogue (repeats={same_story_repeats}, streak={dialogue_streak})"
                break
            stats.dialogues += 1
            missing_coords_streak = 0
            if same_story_repeats == 0 and dialogue_streak <= 12:
                no_progress_steps = max(0.0, no_progress_steps - 1.0)
            if story_act[2] == "storybook_scroll_down":
                sess.controller.post_swipe(360, 920, 360, 460, 380).wait()
            else:
                _tap(sess, story_act[0], story_act[1])
            print(f"[Step {stats.steps}] Story action ({story_act[2]}) -> ({story_act[0]},{story_act[1]})", flush=True)
            stats.steps += 1
            time.sleep(0.75)
            continue
        dialogue_streak = 0
        prev_story_fp = None
        same_story_repeats = 0

        # 9. Non-spend confirmation / world-object / dungeon progression modal
        is_dungeon_modal = (
            "通关" in joined or "评级" in joined or "副本" in joined or "掉落奖励" in joined
        )
        safe_interact_words = MODAL_CONFIRM_WORDS + (
            "激活", "解锁", "开启", "交互", "调查", "启动", "祈祷", "参拜", "迎战", "打开", "拾取", "拔出", "使用",
            "拉动", "转动", "拨动", "旋转", "按下", "推开", "放入", "安装", "修复",
        ) + (("传送",) if any(k in joined for k in ("失落传送阵", "古老的传送法阵", "通往地下", "封闭区域", "通往地上", "可返回")) else ()) + (
            ("下一层", "继续挑战", "离开副本", "退出副本", "返回", "领取奖励")
            if is_dungeon_modal
            else ()
        )
        max_confirm_y = 1250 if is_dungeon_modal else 1050
        max_center_items = 18 if is_dungeon_modal else 14
        confirm_btn = max(
            (
                (x + w // 2, y + h // 2, t)
                for t, (x, y, w, h) in items
                if 70 <= x <= 580 and 450 <= y <= max_confirm_y and t in safe_interact_words
            ),
            key=lambda c: c[1],
            default=None,
        )
        if confirm_btn and len(center_items) <= max_center_items and not _has_spend_risk(joined):
            if confirm_btn[2] == "传送" and ("通往地上" in joined or "可返回" in joined):
                surfaced_from_pipe_at = now
            _tap(sess, confirm_btn[0], confirm_btn[1])
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Confirmed non-spend prompt {confirm_btn[2]!r}", flush=True)
            stats.steps += 1
            time.sleep(1.4)
            continue

        # 11. Active combat animation detection (bounded wait so panels never spin silently)
        if coords is None and any(k in joined for k in COMBAT_ACTIVE_KEYWORDS) and not any(
            k in joined for k in ("角色属性", "主要属性", "其它属性", "其他属性", "细分")
        ):
            combat_wait_streak += 1
            c_skip = next(
                ((x + w // 2, y + h // 2) for t, (x, y, w, h) in items if "跳过" in t and len(t) <= 6),
                None,
            )
            if c_skip:
                _tap(sess, *c_skip)
                print(f"[Step {stats.steps}] Skipped active combat animation", flush=True)
                stats.steps += 1
                time.sleep(0.8)
            else:
                if combat_wait_streak >= 16:
                    no_progress_steps += 1
                    print(f"[Step {stats.steps}] Waiting combat animation x{combat_wait_streak} (no_prog={int(no_progress_steps)}/{max_no_progress})", flush=True)
                    stats.steps += 1
                    if combat_wait_streak >= 22:
                        _tap(sess, 35, 180, jitter=2)
                if no_progress_steps >= max_no_progress:
                    stats.stop_reason = f"stagnant_no_progress ({int(no_progress_steps)}/{max_no_progress})"
                    break
                time.sleep(1.3)
            continue
        combat_wait_streak = 0

        # 12. Kicked back to HomePage / 63 羽之国 -> re-enter world via 家园 + quest yellow arrow '>'
        if coords is None and _is_on_home_screen(sess, frame):
            qb_row = next(((x, y, w, h) for t, (x, y, w, h) in items if y > 950 and ("深空" in t or "探索" in t or "前往" in t)), None)
            if "羽之国" in joined or (qb_row is None and home_subtab_taps == 0):
                home_subtab_taps += 1
                _tap(sess, 350, 1245)
                print(f"[Step {stats.steps}] Switched to 家园 tab before world re-entry", flush=True)
                stats.steps += 1
                time.sleep(1.5)
                continue
            home_subtab_taps = 0
            if qb_row:
                _tap(sess, max(252, qb_row[0] + qb_row[2] + 35), qb_row[1] + qb_row[3] // 2)
            else:
                _tap(sess, 252, 999)
            print(f"[Step {stats.steps}] Re-entered world from HomePage via quest arrow", flush=True)
            stats.steps += 1
            time.sleep(2.5)
            continue
        home_subtab_taps = 0

        # Fallback when white sky/snow washes out "(x,y)" digits under minimap while full live-world HUD is visible
        live_world_hud = (
            coords is not None
            or (
                quest_title is not None
                and any(k in joined for k in ("界域挑战赛", "虚空裂隙", "推荐："))
                and not _is_on_home_screen(sess, frame)
                and not ("星域" in joined and "探索度" in joined)
                and not ("星海巡游" in joined or "巡游馈赠" in joined)
            )
        )

        # 13. Still missing coords: wait 5 polls (~6.0s) for silent cutscenes, and detect tutorial spotlight red '!'
        if not live_world_hud:
            last_tap_was_object = False
            missing_coords_streak += 1
            if missing_coords_streak >= 5:
                no_progress_steps += 1
            if no_progress_steps >= max_no_progress:
                stats.stop_reason = f"stagnant_no_progress ({int(no_progress_steps)}/{max_no_progress})"
                break
            if missing_coords_streak == 4 and len(items) <= 6:
                sp_roi = frame[320:820, 180:560]
                if sp_roi.size > 0:
                    sp_hsv = cv2.cvtColor(sp_roi, cv2.COLOR_BGR2HSV)
                    sp_red = ((sp_hsv[:, :, 0] <= 10) | (sp_hsv[:, :, 0] >= 170)) & (sp_hsv[:, :, 1] >= 150) & (sp_hsv[:, :, 2] >= 150)
                    if int(sp_red.sum()) >= 40:
                        ry, rx = np.where(sp_red)
                        sx_p, sy_p = int(np.mean(rx)) + 180, min(840, int(np.mean(ry)) + 320 + 35)
                        _tap(sess, sx_p, sy_p)
                        stats.popups_dismissed += 1
                        print(f"[Step {stats.steps}] Tapped spotlight tutorial red-'!' node at ({sx_p},{sy_p})", flush=True)
                        stats.steps += 1
                        time.sleep(1.3)
                        continue
            if missing_coords_streak < 5:
                time.sleep(1.2)
                continue
            if _try_vlm_rescue("unknown_popup"):
                stats.popups_dismissed += 1
                time.sleep(1.1)
                continue
            _tap(sess, 35, 180)
            time.sleep(0.6)
            frame_after = sess.controller.post_screencap().wait().get()
            if frame_after is not None and _parse_coords(_ocr(sess, frame_after)) is None and not _is_on_home_screen(sess, frame_after):
                _tap(sess, 79, 1218)
            stats.popups_dismissed += 1
            print(f"[Step {stats.steps}] Coords hidden x{missing_coords_streak} -> tried blank/back close (ocr={joined[:80]!r})", flush=True)
            stats.steps += 1
            time.sleep(0.9)
            continue
        missing_coords_streak = 0

        # Stamina floor check with 3-frame debounce + tight-ROI multi-frame/HomePage anti-truncation verification
        if stam is not None and stam < min_stamina:
            if suspect_stamina_drop and now < stamina_clip_cooldown_until:
                low_stamina_streak = 0
            else:
                low_stamina_streak += 1
                if low_stamina_streak >= 3:
                    is_low, verified_stam, went_home = _verify_stamina_before_stop(
                        sess,
                        min_stamina=min_stamina,
                        last_trusted_stamina=last_trusted_stamina,
                        observed_stam=stam,
                    )
                    if is_low:
                        stats.end_stamina = verified_stam if verified_stam is not None else stam
                        stats.stop_reason = f"min_stamina_reached ({stats.end_stamina} < {min_stamina})"
                        break
                    low_stamina_streak = 0
                    if verified_stam is not None:
                        last_trusted_stamina = verified_stam
                        stats.end_stamina = verified_stam
                    if suspect_stamina_drop or went_home:
                        stamina_clip_cooldown_until = time.monotonic() + min(
                            180.0,
                            max(90.0, max(0, (last_trusted_stamina or 0) - min_stamina) * 1.2),
                        )
                    print(
                        f"[Step {stats.steps}] Stamina clip recovered -> {last_trusted_stamina}/600 "
                        f"(went_home={went_home}, cooldown={int(max(0.0, stamina_clip_cooldown_until - time.monotonic()))}s)",
                        flush=True,
                    )
                    if went_home:
                        time.sleep(0.8)
                        continue
        else:
            low_stamina_streak = 0

        # Check if we are currently in a prior map while quest targets a different map
        cross_map_mismatch = bool(
            quest_title and coords and coords[0] and coords[0] not in quest_title.replace("（", "").replace("）", "")
        )

        # Movement & stagnation tracking
        avatar_pos, avatar_visible = _find_avatar_center(items)
        coords_changed = bool(coords is not None and last_coords is not None and coords != last_coords)
        avatar_shifted = bool(
            avatar_visible
            and last_avatar_pos is not None
            and math.hypot(avatar_pos[0] - last_avatar_pos[0], avatar_pos[1] - last_avatar_pos[1]) >= 18
        )
        cur_small = frame[150:900:4, 50:560:4]
        visual_oscillating = False
        if coords is None and not detour_queue:
            if len(recent_none_frames) >= 2:
                hist_diffs = [
                    float(np.abs(cur_small.astype(np.int16) - prev_s.astype(np.int16)).mean())
                    for prev_s in list(recent_none_frames)[:-1]
                ]
                if min(hist_diffs) < 9.5:
                    visual_oscillating = True
            recent_none_frames.append(cur_small)
            coords_none_streak += 1
            if last_sector_used is not None:
                recent_none_sectors.append(last_sector_used)
                if len(recent_none_sectors) > 8:
                    recent_none_sectors.pop(0)

        moved = False
        if coords_changed or (avatar_shifted and not visual_oscillating):
            moved = True
        elif (
            last_frame is not None
            and not visual_oscillating
            and not (last_tap_was_object and last_coords is not None and not progress_improved)
        ):
            diff = float(np.abs(frame[150:900, 50:560].astype(np.int16) - last_frame[150:900, 50:560].astype(np.int16)).mean())
            diff_thresh = 12.0 if (coords is None or coords == last_coords) else 4.0
            if diff >= diff_thresh:
                moved = True

        if last_tap_was_object and last_tap_point is not None and not coords_changed and not progress_improved and stats.steps > 0:
            object_blacklist_pts.append((coords, last_tap_point[0], last_tap_point[1], now + 65.0))
        last_tap_was_object = False

        if moved:
            stuck_moves = 0
            if last_sector_used is not None:
                angle_penalties[last_sector_used] = max(0.0, angle_penalties.get(last_sector_used, 0.0) * 0.5)
        elif stats.steps > 0:
            stuck_moves += 1
            if last_sector_used is not None:
                angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 2.5

        if progress_improved or moved:
            if progress_improved:
                no_progress_steps = 0
            elif not moved:
                no_progress_steps += 1
        elif stats.steps > 0:
            no_progress_steps += 1

        # Also increment no_progress_steps gently if coords keep looping without progress change
        if not progress_improved and stats.steps > 0 and moved:
            no_progress_steps += 0.5  # allow ~2x walking steps when actively exploring new coords

        prev_zone = last_coords[0] if (last_coords and len(last_coords[0]) >= 3) else None
        last_coords = coords
        last_avatar_pos = avatar_pos if avatar_visible else None
        offscreen_streak = 0 if avatar_visible else (offscreen_streak + 1)
        last_frame = frame

        if no_progress_steps >= max_no_progress:
            stats.stop_reason = f"stagnant_no_progress ({int(no_progress_steps)}/{max_no_progress})"
            break

        if (
            coords
            and len(coords[0]) >= 3
            and prev_zone
            and coords[0] != prev_zone
            and coords[0] not in prev_zone
            and prev_zone not in coords[0]
            and not avatar_visible
        ):
            _tap(sess, 616, 176)
            time.sleep(0.85)
            f_snap = sess.controller.post_screencap().wait().get()
            snap_joined = " ".join(t for t, _ in _ocr(sess, f_snap)) if f_snap is not None else ""
            if any(k in snap_joined for k in ("传送门", "失落神像", "探索度", "山之国", "羽之国")):
                _tap(sess, 74, 1218)
                print(f"[Step {stats.steps}] Zone changed ({prev_zone} -> {coords[0]}) with offscreen avatar -> snapped camera", flush=True)
            else:
                print(f"[Step {stats.steps}] Zone changed ({prev_zone} -> {coords[0]}) -> overview did not open, skipped back tap", flush=True)
            stats.steps += 1
            time.sleep(1.0)
            continue

        # 14. Re-center camera if avatar left viewport: prefer safe Overview snap before edge-bubble taps
        if not avatar_visible and offscreen_streak >= 2 and offscreen_streak % 3 == 2:
            _tap(sess, 616, 176)
            time.sleep(0.9)
            f_snap = sess.controller.post_screencap().wait().get()
            snap_joined = " ".join(t for t, _ in _ocr(sess, f_snap)) if f_snap is not None else ""
            if any(k in snap_joined for k in ("传送门", "失落神像", "探索度", "山之国", "羽之国")):
                _tap(sess, 74, 1218)
                print(f"[Step {stats.steps}] Offscreen streak={offscreen_streak} -> Overview camera snap", flush=True)
            else:
                print(f"[Step {stats.steps}] Offscreen streak={offscreen_streak} -> Overview snap skipped", flush=True)
            stats.steps += 1
            time.sleep(1.0)
            continue
        indicator = _detect_offscreen_avatar_or_compass(frame, avatar_visible=avatar_visible)
        horiz_ok = (not avatar_visible) or (
            indicator is not None
            and indicator[0] >= (160 if (coords and last_map_name_seen and quest_title and last_map_name_seen not in quest_title) else 80)
        )
        left_safe_ok = indicator is not None and not (indicator[0] < 110 and indicator[1] < 260)
        if (
            indicator
            and horiz_ok
            and left_safe_ok
            and not any(math.hypot(indicator[0] - px, indicator[1] - py) < 48 and now < exp for px, py, exp in cooldown_pts)
        ):
            if (not avatar_visible and offscreen_streak >= 3) or stuck_moves >= 2:
                cooldown_pts.append((indicator[0], indicator[1], now + (30.0 if not avatar_visible else 24.0)))
                _tap(sess, *indicator)
                print(f"[Step {stats.steps}] Re-centered offscreen camera via indicator at {indicator} (avatar_visible={avatar_visible})", flush=True)
                last_sector_used = None
                stats.steps += 1
                time.sleep(1.3)
                continue

        # 15. Smart stuck recovery (periodically ping quest crosshair when >=75% stalled)
        if (
            prog is not None
            and prog[0] >= 75
            and prog[0] < prog[1]
            and no_progress_steps >= 12
            and (now - last_locator_tap_at >= 60.0)
        ):
            lx_c, ly_c = _quest_crosshair_xy(items)
            _tap(sess, lx_c, ly_c)
            last_locator_tap_at = now
            print(
                f"[Step {stats.steps}] Stalled at {prog[0]}/{prog[1]} (no_prog={no_progress_steps}) -> tapped quest locator ({lx_c}, {ly_c})",
                flush=True,
            )
            last_sector_used = None
            stats.steps += 1
            time.sleep(1.6)
            continue

        if no_progress_steps >= 15 and _try_vlm_rescue("no_progress"):
            last_sector_used = None
            time.sleep(1.2)
            continue

        if stuck_moves >= 3:
            if stuck_moves == 3:
                lx_c, ly_c = _quest_crosshair_xy(items)
                _tap(sess, lx_c, ly_c)
                last_locator_tap_at = now
                print(f"[Step {stats.steps}] Stuck x3 -> tapped quest compass ({lx_c}, {ly_c})", flush=True)
                last_sector_used = None
                stats.steps += 1
                time.sleep(1.4)
                continue
            if _try_vlm_rescue("stuck_moves"):
                last_sector_used = None
                time.sleep(1.2)
                continue
            dirs = [(0, 240), (-220, 0), (0, -240), (220, 0)]
            dx, dy = dirs[spiral_idx % len(dirs)]
            spiral_idx += 1
            sess.controller.post_swipe(320, 520, 320 + dx, 520 + dy, 380).wait()
            print(f"[Step {stats.steps}] Panned camera ({dx},{dy}) after stuck={stuck_moves}", flush=True)
            last_sector_used = None
            stats.steps += 1
            time.sleep(1.1)
            continue

        # If avatar drifted away from clean center band, pan the map so targets avoid HUD edges & OCR drops
        if avatar_visible and (avatar_pos[0] > 475 or avatar_pos[0] < 145 or avatar_pos[1] < 300 or avatar_pos[1] > 820) and not detour_queue:
            dx = max(-220, min(220, 320 - avatar_pos[0]))
            dy = max(-220, min(220, 560 - avatar_pos[1]))
            if abs(dx) >= 80 or abs(dy) >= 80:
                sx, sy = 320, 520
                sess.controller.post_swipe(sx, sy, sx + dx, sy + dy, 380).wait()
                print(f"[Step {stats.steps}] Re-centered drifted avatar {avatar_pos} via map pan ({dx},{dy})", flush=True)
                stats.steps += 1
                time.sleep(1.0)
                continue

        # Anti-oscillation loop breaker: detect bouncing within <=3 coordinate tiles over 6+ moves
        if coords is not None:
            recent_coords_window.append(coords)
            if len(recent_coords_window) > 8:
                recent_coords_window.pop(0)
            if len(recent_coords_window) >= 6 and len(set(recent_coords_window)) <= 3 and not detour_queue:
                if last_sector_used is not None:
                    angle_penalties[last_sector_used] = angle_penalties.get(last_sector_used, 0.0) + 5.0
                detour_patterns = [
                    [(-210, 0, "Detour-W"), (-80, -230, "Detour-NW"), (0, -240, "Detour-N")],
                    [(210, 0, "Detour-E"), (80, -230, "Detour-NE"), (0, -240, "Detour-N")],
                    [(-180, 180, "Detour-SW"), (0, 220, "Detour-S"), (-210, 0, "Detour-W")],
                    [(180, 180, "Detour-SE"), (0, 220, "Detour-S"), (210, 0, "Detour-E")],
                ]
                detour_queue.extend(detour_patterns[detour_cycle % len(detour_patterns)])
                detour_cycle += 1
                recent_coords_window.clear()
                print(f"[Step {stats.steps}] Loop detected around {coords} -> queued relative obstacle detour (cycle={detour_cycle})!", flush=True)
        elif not detour_queue:
            none_sector_loop = (
                len(recent_none_sectors) >= 5 and len(set(recent_none_sectors[-6:])) <= 3
            )
            if none_sector_loop or coords_none_streak >= 6:
                if _try_vlm_rescue("coords_none"):
                    coords_none_streak = 0
                    recent_none_sectors.clear()
                    recent_none_frames.clear()
                    last_sector_used = None
                    time.sleep(1.2)
                    continue
                loop_secs = set(recent_none_sectors[-6:])
                for sec in loop_secs:
                    angle_penalties[sec] = angle_penalties.get(sec, 0.0) + 6.0
                    for nbr in ((sec - 1) % 12, (sec + 1) % 12):
                        angle_penalties[nbr] = angle_penalties.get(nbr, 0.0) + 3.0
                poi_suppress_until = max(poi_suppress_until, now + 90.0)
                if coords_none_escape_cycle % 2 == 1 and (now - last_locator_tap_at >= 20.0):
                    lx_c, ly_c = _quest_crosshair_xy(items)
                    _tap(sess, lx_c, ly_c)
                    last_locator_tap_at = now
                    coords_none_escape_cycle += 1
                    coords_none_streak = 0
                    recent_none_sectors.clear()
                    recent_none_frames.clear()
                    last_sector_used = None
                    print(
                        f"[Step {stats.steps}] Coords-None stagnation/oscillation ({sorted(loop_secs)}) -> tapped quest locator ({lx_c},{ly_c})",
                        flush=True,
                    )
                    stats.steps += 1
                    time.sleep(1.5)
                    continue
                detour_queue.extend(
                    _build_coords_none_escape_detours(loop_secs, coords_none_escape_cycle // 2)
                )
                coords_none_escape_cycle += 1
                coords_none_streak = 0
                recent_none_sectors.clear()
                recent_none_frames.clear()
                last_sector_used = None
                print(
                    f"[Step {stats.steps}] Coords-None stagnation/oscillation detected (secs={sorted(loop_secs)}, cycle={coords_none_escape_cycle}) -> queued escape detour!",
                    flush=True,
                )

        if detour_queue:
            dx_off, dy_off, dlabel = detour_queue.pop(0)
            dtx = avatar_pos[0] + dx_off
            dty = avatar_pos[1] + dy_off
            if _inside_hud(dtx, dty) or dtx < SAFE_MAP_RECT[0] or dtx > SAFE_MAP_RECT[2] or dty < SAFE_MAP_RECT[1] or dty > SAFE_MAP_RECT[3]:
                # Clamp to nearest safe canvas point using current avatar position
                dtx = max(SAFE_MAP_RECT[0] + 15, min(440 if dty < 320 else SAFE_MAP_RECT[2] - 15, dtx))
                dty = max(SAFE_MAP_RECT[1] + 15, min(SAFE_MAP_RECT[3] - 15, dty))
            if avatar_visible and math.hypot(dtx - avatar_pos[0], dty - avatar_pos[1]) < 95:
                pdx = max(-220, min(220, 320 - avatar_pos[0]))
                pdy = max(-220, min(220, 560 - avatar_pos[1]))
                if abs(pdx) < 60 and abs(pdy) < 60:
                    pdx, pdy = max(-220, min(220, -dx_off)), max(-220, min(220, -dy_off))
                sess.controller.post_swipe(320, 520, 320 + pdx, 520 + pdy, 380).wait()
                print(f"[Step {stats.steps}] Panned camera ({pdx},{pdy}) before clamped {dlabel} to avoid self-tap", flush=True)
                stats.steps += 1
                time.sleep(0.9)
                continue
            last_tap_point = (dtx, dty)
            last_sector_used = None
            _tap(sess, dtx, dty)
            stats.moves += 1
            print(f"[Step {stats.steps}] {dlabel} offset=({dx_off},{dy_off}) -> ({dtx},{dty}) | avatar={avatar_pos} coords={coords} prog={prog}", flush=True)
            stats.steps += 1
            time.sleep(2.0)
            continue

        # 16. Visual CV exploration: colorful targets first (unless blacklisted portal or crossing out of prior map)
        portal_blacklist_coords = [b for b in portal_blacklist_coords if b[3] > now]
        nearby_portal_hits = (
            sum(
                1
                for b in portal_blacklist_coords
                if b[0] is not None
                and b[0][0] == coords[0]
                and abs(coords[1] - b[0][1]) <= 6
                and abs(coords[2] - b[0][2]) <= 6
            )
            if coords
            else 0
        )
        targets = [] if nearby_portal_hits >= 2 else _detect_playfield_targets(frame, cooldown_pts, now, avatar_pos=avatar_pos)
        filtered_targets = []
        for tx, ty, label in targets:
            m_area = re.search(r"area=(\d+)", label)
            t_area = int(m_area.group(1)) if m_area else 0
            if coords and any(
                b[0] is not None
                and b[0][0] == coords[0]
                and abs(coords[1] - b[0][1]) <= 4
                and abs(coords[2] - b[0][2]) <= 4
                and (math.hypot(tx - b[1], ty - b[2]) < 130 or t_area >= 1400)
                for b in portal_blacklist_coords
            ):
                continue
            if coords and any(
                b[0] == coords and math.hypot(tx - b[1], ty - b[2]) < 95 and b[3] > now
                for b in object_blacklist_pts
            ):
                continue
            filtered_targets.append((tx, ty, label))

        active_quest = quest_title or last_region_name or ""
        effective_map = coords[0] if coords and len(coords[0]) >= 3 else (last_map_name_seen or "")
        effective_mismatch = bool(
            (coords and len(coords[0]) >= 3 and active_quest and coords[0] not in active_quest.replace("（", "").replace("）", ""))
            or (active_quest and effective_map and effective_map not in active_quest.replace("（", "").replace("）", ""))
        )
        prior_mismatch = bool(
            effective_mismatch
            and not ("哈帕迪四" in effective_map and "哈帕迪五" in active_quest and wall_gate_hits > 0)
            and any(q in active_quest for q in ("奇巧钟楼", "哈帕迪二", "哈帕迪三", "哈帕迪四", "哈帕迪五"))
            and any(
                k in effective_map
                for k in (
                    "二十一", "哈帕迪一", "哈帕迪—", "哈帕迪二", "哈帕迪三", "哈帕迪四",
                    "发条流水线", "宝藏工厂", "欢梦旷野", "玩偶森林", "童话山谷",
                    "奇巧钟楼", "童梦宝库", "玩乐走廊", "怪诞浅滩", "闲趣之地",
                    "乐园海盗船", "怪奇石像一",
                )
            )
        )
        # Never walk west back out of 奇巧钟楼 entrance foyer (x<=74) or tap southern edge drops (y<=137, ty>=660)
        clock_unfinished = bool(
            coords and "奇巧钟楼" in coords[0] and (prog[0] if prog else 0) < 100 and "奇巧钟楼" in active_quest
        )
        near_clock_west_exit = bool(clock_unfinished and coords[1] <= 74 and coords[2] <= 141)
        if near_clock_west_exit:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if tx >= 240]
        if clock_unfinished and coords[2] <= 137:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if ty < 660]
        near_hp3_west_exit = bool(
            coords
            and "哈帕迪三" in coords[0]
            and coords[1] <= 51
            and coords[2] >= 95
            and (prog[0] if prog else 0) < 100
            and "哈帕迪三" in active_quest
        )
        if near_hp3_west_exit:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if tx >= 240]
        near_hp3_north_exit = bool(
            coords
            and "哈帕迪三" in coords[0]
            and coords[2] >= 100
            and (prog[0] if prog else 0) < 100
            and "哈帕迪三" in active_quest
        )
        if near_hp3_north_exit:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if ty >= 420]
        near_hp4_south_exit = bool(
            coords
            and "哈帕迪四" in coords[0]
            and 60 <= coords[1] <= 66
            and coords[2] <= 56
            and "哈帕迪四" in active_quest
            and (prog[0] if prog else 0) < 100
        )
        if near_hp4_south_exit:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if ty < 560]
        near_hp4_east_lock = bool(
            coords
            and "哈帕迪四" in coords[0]
            and coords[1] >= 65
            and not ("哈帕迪五" in active_quest and wall_gate_hits == 0)
        )
        if near_hp4_east_lock:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if tx < 385]
        near_hp5_west_exit = bool(
            coords
            and "哈帕迪五" in coords[0]
            and coords[1] <= 75
            and (prog[0] if prog else 0) < 100
            and "哈帕迪五" in active_quest
        )
        if near_hp5_west_exit:
            filtered_targets = [(tx, ty, lb) for tx, ty, lb in filtered_targets if tx >= 260]
        if filtered_targets and stuck_moves == 0 and not prior_mismatch:
            tx, ty, label = filtered_targets[0]
            cooldown_pts.append((tx, ty, now + 22.0))
            last_tap_point = (tx, ty)
            last_tap_was_object = True
            _tap(sess, tx, ty)
            last_sector_used = None
            stats.moves += 1
            print(f"[Step {stats.steps}] Tap {label} at ({tx},{ty}) | coords={coords} prog={prog} stam={stam}", flush=True)
            stats.steps += 1
            time.sleep(1.4)
            continue

        # Deterministic waypoint vector routing when returning from prior map
        if cross_map_mismatch and coords and "二十一" in coords[0]:
            cx_m, cy_m = coords[1], coords[2]
            if cx_m >= 27:
                ux, uy, ang_idx = -1.0, 0.0, 6  # W (180 deg) back from east dead-end (27..33,17..18)
            elif cy_m < 14:
                ux, uy, ang_idx = 0.0, -1.0, 9  # N (270 deg) climb past forest (y=8->15)
            elif cx_m < 24:
                ux, uy, ang_idx = 0.94, -0.34, 11  # ENE (340 deg) across north hall toward x=26
            else:
                ux, uy, ang_idx = 0.0, -1.0, 9  # N (270 deg) through gate at (26,20)->(26,21)
        elif prior_mismatch and coords and "奇巧钟楼" in active_quest and stuck_moves < 3:
            cx_m, cy_m = coords[1], coords[2]
            in_south_pocket = ("哈帕迪" in effective_map and 52 <= cx_m <= 63 and cy_m <= 128)
            if ("宝藏工厂" in effective_map or "发条流水线" in effective_map or in_south_pocket) and not any(
                math.hypot(213 - px, 611 - py) < 35 and now < exp for px, py, exp in cooldown_pts
            ):
                cooldown_pts.append((213, 611, now + 45.0))
                _tap(sess, 616, 176)
                time.sleep(1.0)
                _tap(sess, 213, 611)
                time.sleep(0.9)
                f_ov = sess.controller.post_screencap().wait().get()
                ov_items = _ocr(sess, f_ov) if f_ov is not None else []
                tp_btn = next(
                    ((bx + bw // 2, by + bh // 2) for t, (bx, by, bw, bh) in ov_items if t in ("传送", "前往") and by >= 350),
                    None,
                )
                if tp_btn:
                    _tap(sess, *tp_btn)
                    print(f"[Step {stats.steps}] Fast-traveled via Overview (213,611) from {effective_map} -> 哈帕迪一(48,138)", flush=True)
                    stats.steps += 1
                    time.sleep(2.3)
                    continue
                _tap(sess, 74, 1218)
                time.sleep(0.8)
            if "宝藏工厂" in effective_map:
                ux, uy, ang_idx = -0.94, 0.34, 5  # WSW back into 发条流水线
            elif "发条流水线" in effective_map:
                if cx_m < 75:
                    ux, uy, ang_idx = 0.25, -0.97, 10
                elif cx_m > 75:
                    ux, uy, ang_idx = -0.34, -0.94, 8
                else:
                    ux, uy, ang_idx = 0.0, -1.0, 9
            else:  # 哈帕迪一 -> stay below (360,540) gate until x>=50, sidestep NE/SE if blocked, cross bridge at y=134..138
                if stuck_moves == 1:
                    ux, uy, ang_idx = 0.71, -0.71, 10  # NE sidestep
                elif stuck_moves == 2:
                    ux, uy, ang_idx = 0.71, 0.71, 1  # SE sidestep
                elif cx_m < 50:
                    ux, uy, ang_idx = 0.99, 0.12, 0
                elif cy_m <= 133:
                    ux, uy, ang_idx = 0.0, -1.0, 9
                elif cy_m >= 139:
                    ux, uy, ang_idx = 0.94, 0.34, 1
                else:
                    ux, uy, ang_idx = 1.0, 0.0, 0
        elif near_clock_west_exit and coords[1] <= 69 and stuck_moves < 2:
            ux, uy, ang_idx = 1.0, 0.0, 0  # Walk East away from 哈帕迪一 west doorway toward Boss Hall corridor
        elif (
            clock_unfinished
            and stuck_moves < 2
            and ((67 <= coords[1] <= 78 and coords[2] <= 141) or (coords[1] >= 79 and coords[2] <= 143))
        ):
            cx_m, cy_m = coords[1], coords[2]
            if 67 <= cx_m <= 78 and cy_m <= 141:
                ux, uy, ang_idx = (1.0, 0.0, 0) if stuck_moves == 0 else (0.71, -0.71, 10)  # Walk East around shipping containers to x>=79 corridor
            else:  # cx_m >= 79 and cy_m <= 143
                ux, uy, ang_idx = 0.0, -1.0, 9  # North up eastern hallway into Boss Hall (y>=145)
        elif near_hp3_west_exit and stuck_moves < 2:
            ux, uy, ang_idx = (0.87, 0.50, 1) if stuck_moves == 0 else (1.0, 0.0, 0)  # Walk ESE/E into 哈帕迪三 interior instead of west edge 玩乐走廊
        elif near_hp3_north_exit and stuck_moves < 2:
            ux, uy, ang_idx = (0.0, 1.0, 3) if stuck_moves == 0 else (0.71, 0.71, 1)  # Step S/SE back into 哈帕迪三 interior away from 哈帕迪二 border
        elif near_hp4_south_exit and stuck_moves < 2:
            ux, uy, ang_idx = (0.50, -0.87, 10) if stuck_moves == 0 else (0.0, -1.0, 9)  # Step NNE/N away from 怪诞浅滩 shallow bay into 哈帕迪四 east fog
        elif near_hp5_west_exit and coords[1] <= 72 and stuck_moves < 2:
            ux, uy, ang_idx = (1.0, 0.0, 0) if stuck_moves == 0 else (0.87, -0.50, 11)  # Walk E/ENE deep into 哈帕迪五 interior away from 哈帕迪四 border
        elif (
            cross_map_mismatch
            and coords
            and any(q in active_quest for q in ("哈帕迪二", "哈帕迪三", "哈帕迪四", "哈帕迪五"))
            and stuck_moves < 2
            and any(
                k in coords[0]
                for k in (
                    "奇巧钟楼", "欢梦旷野", "哈帕迪一", "玩偶森林", "童话山谷",
                    "哈帕迪二", "玩乐走廊", "发条旷野", "怪诞浅滩",
                    "哈帕迪三", "闲趣之地", "哈帕迪四", "乐园海盗船", "怪奇石像一",
                )
            )
        ):
            cx_m, cy_m = coords[1], coords[2]
            if "奇巧钟楼" in coords[0]:
                ux, uy, ang_idx = -0.87, 0.50, 5  # WSW back out to 哈帕迪一
            elif "欢梦旷野" in coords[0]:
                ux, uy, ang_idx = (0.34, 0.94, 2) if cx_m < 42 else (0.0, 1.0, 3)  # S/SSE back to 哈帕迪二
            elif "玩偶森林" in coords[0]:
                ux, uy, ang_idx = (0.50, -0.87, 10) if cx_m < 33 else (0.87, -0.50, 11)  # NNE/ENE around (32,110) fence -> 欢梦旷野/哈帕迪二
            elif "童话山谷" in coords[0]:
                if cy_m < 131:
                    ux, uy, ang_idx = (0.0, -1.0, 9) if cx_m >= 31 else (0.50, -0.87, 10)  # Climb N/NNE to open corridor at y>=131
                else:
                    ux, uy, ang_idx = 1.0, 0.0, 0  # E via (29..32,131) -> 欢梦旷野/哈帕迪一 -> 哈帕迪二
            elif "玩乐走廊" in coords[0]:
                if cx_m >= 44 and cy_m <= 97:
                    ux, uy, ang_idx = 0.71, -0.71, 10  # NE around (46,96) barrier up to (48,99) corridor
                elif cy_m >= 100:
                    ux, uy, ang_idx = 0.94, 0.34, 1  # ESE into 哈帕迪三
                else:
                    ux, uy, ang_idx = 1.0, 0.0, 0  # E from 玩乐走廊 directly into 哈帕迪三
            elif "发条旷野" in coords[0]:
                ux, uy, ang_idx = (-0.87, 0.50, 5) if cy_m >= 95 else (-1.0, 0.0, 6)  # W/WSW back from 发条旷野 into 哈帕迪三
            elif "怪诞浅滩" in coords[0]:
                ux, uy, ang_idx = (0.0, -1.0, 9) if cx_m <= 64 else (-0.71, -0.71, 8)  # N/NW shallow corridor back out into 哈帕迪四
            elif "哈帕迪四" in coords[0]:
                if "哈帕迪五" in active_quest and wall_gate_hits == 0:
                    if cy_m < 56:
                        ux, uy, ang_idx = 0.50, -0.87, 10  # NNE away from (65,53..54) barrier & ore toward open y=56..58 corridor
                    elif cy_m > 62:
                        ux, uy, ang_idx = 0.87, 0.50, 1  # ESE toward y≈56..60 east gate
                    else:
                        ux, uy, ang_idx = 1.0, 0.0, 0  # East across 哈帕迪四 (68, 56..58) into 哈帕迪五
                else:
                    ux, uy, ang_idx = 0.0, -1.0, 9  # North back toward 哈帕迪三
            elif "乐园海盗船" in coords[0]:
                ux, uy, ang_idx = (0.87, -0.50, 11) if cy_m < 53 else (1.0, 0.0, 0)  # E/ENE from (40,55) toward 哈帕迪四 -> 哈帕迪五
            elif "怪奇石像一" in coords[0]:
                ux, uy, ang_idx = (0.87, -0.50, 11) if cy_m < 54 else (1.0, 0.0, 0)  # ENE/E from (55,51) back into 哈帕迪四 -> 哈帕迪五
            elif "哈帕迪三" in coords[0] or "闲趣之地" in coords[0]:
                if any(q in active_quest for q in ("哈帕迪四", "哈帕迪五")):
                    ux, uy, ang_idx = (0.34, 0.94, 2) if cx_m < 60 else (0.0, 1.0, 3)  # SSE/S down into 哈帕迪四
                else:
                    ux, uy, ang_idx = -1.0, 0.0, 6  # W back from 闲趣之地 into 哈帕迪三
            elif "哈帕迪二" in coords[0]:
                ux, uy, ang_idx = (0.71, 0.71, 1) if cx_m < 68 else (0.0, 1.0, 3)  # SE/S along 哈帕迪二 bottom-east corridor into 哈帕迪三
            else:  # 哈帕迪一
                if cx_m > 53:
                    ux, uy, ang_idx = -0.71, 0.71, 4  # SW toward (51,121)
                elif cx_m < 49:
                    ux, uy, ang_idx = 0.50, 0.87, 2  # SSE toward (51,121)
                else:
                    ux, uy, ang_idx = 0.0, 1.0, 3  # S through (51,121) gate into 哈帕迪二
        else:
            use_ne_bias = bool(cross_map_mismatch and coords and "二十一" in coords[0])
            sectors = _detect_minimap_frontier_v2(
                frame,
                angle_penalties,
                prefer_north_east=use_ne_bias,
                ignore_poi=(now < poi_suppress_until or stuck_moves >= 1),
            )
            if coords and tile_visits:
                cmap_key = coords[0] if len(coords[0]) >= 3 else (last_map_name_seen or "")
                rescored = []
                for idx_s, cand in enumerate(sectors):
                    c_ux, c_uy, _ = cand
                    ray_hits = sum(
                        tile_visits.get((cmap_key, coords[1] + int(round(c_ux * k)), coords[2] - int(round(c_uy * k))), 0)
                        for k in (1, 2, 3)
                    )
                    eff = (1.0 / (1.0 + 0.25 * idx_s)) / (1.0 + 0.75 * ray_hits)
                    rescored.append((eff, -idx_s, cand))
                rescored.sort(reverse=True)
                sectors = [item[2] for item in rescored]
            chosen = sectors[0]
            if near_clock_west_exit and chosen[0] < -0.25:
                chosen = next((s for s in sectors if s[0] >= -0.25), (0.87, -0.50, 11.0))
            elif near_hp4_east_lock and chosen[0] > 0.25:
                chosen = next((s for s in sectors if s[0] <= 0.25), (-0.87, 0.50, 5.0))
            elif near_hp5_west_exit and chosen[0] < -0.20:
                chosen = next((s for s in sectors if s[0] >= -0.20), (1.0, 0.0, 0.0))
            ux, uy, ang_idx = chosen[0], chosen[1], int(chosen[2])

        step_dist = random.randint(190, 240) if cross_map_mismatch else random.randint(170, 230)
        tx = int(avatar_pos[0] + ux * step_dist)
        ty = int(avatar_pos[1] + uy * step_dist)
        # If projected point lands under top-right minimap / right HUD, first try shorter steps;
        # if still inside HUD, pan map cleanly and continue so next frame uses updated avatar_pos.
        if _inside_hud(tx, ty):
            placed = False
            for shrunk in (145, 110):
                sx_t = int(avatar_pos[0] + ux * shrunk)
                sy_t = int(avatar_pos[1] + uy * shrunk)
                if not _inside_hud(sx_t, sy_t):
                    tx, ty = sx_t, sy_t
                    placed = True
                    break
            if not placed:
                pan_dx = int(-ux * 220)
                pan_dy = int(-uy * 220)
                sess.controller.post_swipe(320, 520, max(60, min(560, 320 + pan_dx)), max(200, min(840, 520 + pan_dy)), 380).wait()
                print(f"[Step {stats.steps}] Panned camera ({pan_dx},{pan_dy}) to clear HUD along sector={ang_idx*30}deg", flush=True)
                stats.steps += 1
                time.sleep(0.8)
                continue
        cooldown_pts.append((tx, ty, now + 12.0))
        last_tap_point = (tx, ty)
        _tap(sess, tx, ty)
        last_sector_used = ang_idx
        stats.moves += 1
        tag = "CrossMap" if cross_map_mismatch else "Frontier"
        print(f"[Step {stats.steps}] {tag} sector={ang_idx*30}deg -> ({tx},{ty}) | avatar={avatar_pos} coords={coords} prog={prog} stam={stam}", flush=True)
        stats.steps += 1
        time.sleep(1.8)

    if not stats.stop_reason:
        stats.stop_reason = (
            f"max_steps_reached ({stats.steps}/{max_steps})"
            if stats.steps >= max_steps
            else f"max_minutes_reached ({max_minutes}m)"
        )
    print(f"[WorldExplorer v2] Stopped: {stats.stop_reason}", flush=True)
    return stats
