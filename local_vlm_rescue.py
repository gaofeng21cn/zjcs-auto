#!/usr/bin/env python3
"""Local zero-token GUI VLM rescue helper & deterministic safety gate for zjcs-auto."""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

# Shared spend/safety constants (single source of truth imported by world_explorer.py)
SPEND_KEYWORDS = (
    "钻石",
    "晨星",
    "充值",
    "购买",
    "礼包",
    "命运果实",
    "商城",
    "首充",
    "月卡",
)

STRICT_FORBIDDEN_SPEND_KEYWORDS = (
    "钻石",
    "星钻",
    "晨星",
    "充值",
    "礼包",
    "命运果实",
    "商城",
    "首充",
    "月卡",
)

RMB_FORBIDDEN_KEYWORDS = (
    "充值",
    "去充值",
    "前往充值",
    "首充",
    "月卡",
    "礼包",
    "命运果实",
    "商城",
    "微信",
    "支付宝",
)

FOX_PUZZLE_ITEM_KEYWORDS = ("圣金甲虫", "黄金甲虫", "金甲虫", "甲虫")
FOX_PUZZLE_ACTION_KEYWORDS = (
    "自动解谜",
    "直接解谜",
    "直接破解",
    "破解谜题",
    "跳过解谜",
    "一键解谜",
    "一键破解",
    "自动完成",
    "购买答案",
    "查看答案",
    "帮我解谜",
)
FOX_PUZZLE_SCREEN_KEYWORDS = (
    "菲涅克",
    "能量回路",
    "炮台谜题",
    "石碑解谜",
    "谜题",
    "解谜",
    "狐狸石像",
    "小狐狸",
    "重置谜题",
)

VLM_BLOCKED_SPEND_TOKENS = STRICT_FORBIDDEN_SPEND_KEYWORDS + (
    "时间结晶",
    "分解",
    "橙色",
    "传说",
    "购买",
    "花费",
    "消耗",
    "立即购买",
    "刷新",
)
SAFE_CLOSE_LABELS = ("取消", "关闭", "返回", "离开", "稍后再说", "暂不", "放弃")
WALK_TRIGGERS = ("stuck_moves", "coords_none", "no_progress")
VALID_ACTIONS = ("tap", "swipe", "back", "dismiss", "wait", "none")

DEFAULT_BASE_URL = "http://192.168.1.191:8095/v1"
DEFAULT_MODEL = "GUI-Owl-1.5-8B-Instruct"
DEFAULT_COORD_MODE = "norm1000"
DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent / "config" / "profile.json"


def has_spend_risk(joined: str) -> bool:
    """Return True if text indicates currency spending or RMB top-up."""
    if any(kw in joined for kw in SPEND_KEYWORDS):
        return True
    return bool(re.search(r"[¥￥]\s*\d+", joined))


def is_safe_fox_puzzle_solve(joined: str) -> bool:
    """Allow fox-puzzle auto-solve & buying 甲虫 with daily in-game currency; strictly forbid RMB."""
    if any(kw in joined for kw in RMB_FORBIDDEN_KEYWORDS):
        return False
    if re.search(r"[¥￥]\s*\d+", joined):
        return False
    if any(
        bad in joined
        for bad in (
            "星钻不足",
            "晨星不足",
            "钻石不足",
            "金币不足",
            "余额不足",
            "去获取",
            "前往获取",
            "获取途径",
        )
    ):
        return False
    return any(kw in joined for kw in FOX_PUZZLE_ITEM_KEYWORDS) or any(
        kw in joined for kw in FOX_PUZZLE_ACTION_KEYWORDS
    )


@dataclass
class VlmRescueConfig:
    enabled: bool = False
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    api_key: str = "local"
    coord_mode: str = DEFAULT_COORD_MODE  # "norm1000" | "pixel" | "auto"
    timeout_sec: float = 20.0
    cooldown_sec: float = 10.0
    max_calls_per_wave: int = 45
    wake_cmd: str = ""
    wake_timeout_sec: float = 90.0
    wake_cooldown_sec: float = 120.0


@dataclass
class RescueDecision:
    action: str = "none"
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    reason: str = ""
    spend_risk: bool = False
    latency_ms: float = 0.0
    raw_reply: str = ""


def _apply_vlm_profile_section(cfg: VlmRescueConfig, sec: Any) -> None:
    if not isinstance(sec, dict):
        return
    if sec.get("base_url"):
        cfg.base_url = str(sec["base_url"]).strip()
    if sec.get("model"):
        cfg.model = str(sec["model"]).strip()
    if sec.get("api_key"):
        cfg.api_key = str(sec["api_key"]).strip()
    if sec.get("coord_mode") in ("norm1000", "pixel", "auto"):
        cfg.coord_mode = str(sec["coord_mode"])
    if sec.get("timeout_sec") is not None:
        cfg.timeout_sec = float(sec["timeout_sec"])
    if sec.get("cooldown_sec") is not None:
        cfg.cooldown_sec = float(sec["cooldown_sec"])
    if sec.get("max_calls_per_wave") is not None:
        cfg.max_calls_per_wave = int(sec["max_calls_per_wave"])
    if sec.get("wake_cmd"):
        cfg.wake_cmd = str(sec["wake_cmd"]).strip()
    if sec.get("wake_timeout_sec") is not None:
        cfg.wake_timeout_sec = float(sec["wake_timeout_sec"])
    if sec.get("wake_cooldown_sec") is not None:
        cfg.wake_cooldown_sec = float(sec["wake_cooldown_sec"])


def load_vlm_rescue_config(
    profile_path: Path | None = None,
    *,
    enabled: bool = False,
    base_url: str | None = None,
    model: str | None = None,
    coord_mode: str | None = None,
    wake_cmd: str | None = None,
) -> VlmRescueConfig:
    """Load VLM rescue settings from profile.json -> profile.local.json -> env vars -> CLI overrides."""
    cfg = VlmRescueConfig(enabled=enabled)
    p = profile_path or DEFAULT_PROFILE_PATH
    for cfg_path in (p, p.with_name("profile.local.json")):
        if cfg_path.exists():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                _apply_vlm_profile_section(cfg, data.get("vlm_rescue"))
            except Exception:
                pass

    env_url = os.environ.get("ZJCS_VLM_URL", "").strip()
    env_model = os.environ.get("ZJCS_VLM_MODEL", "").strip()
    env_mode = os.environ.get("ZJCS_VLM_COORD_MODE", "").strip()
    env_wake = os.environ.get("ZJCS_VLM_WAKE_CMD", "").strip()
    env_wake_timeout = os.environ.get("ZJCS_VLM_WAKE_TIMEOUT_SEC", "").strip()
    if env_url:
        cfg.base_url = env_url
    if env_model:
        cfg.model = env_model
    if env_mode in ("norm1000", "pixel", "auto"):
        cfg.coord_mode = env_mode
    if env_wake:
        cfg.wake_cmd = env_wake
    if env_wake_timeout:
        try:
            cfg.wake_timeout_sec = float(env_wake_timeout)
        except ValueError:
            pass

    if base_url:
        cfg.base_url = base_url.strip()
    if model:
        cfg.model = model.strip()
    if coord_mode in ("norm1000", "pixel", "auto"):
        cfg.coord_mode = coord_mode
    if wake_cmd:
        cfg.wake_cmd = wake_cmd.strip()
    return cfg


def _normalize_v1_url(base_url: str) -> str:
    u = base_url.strip().rstrip("/")
    if not u.endswith("/v1"):
        u = f"{u}/v1"
    return u


def check_vlm_health(cfg: VlmRescueConfig, timeout_sec: float = 3.0) -> tuple[bool, str]:
    """Probe the OpenAI-compatible /v1/models endpoint; fail-open on errors."""
    url = f"{_normalize_v1_url(cfg.base_url)}/models"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {cfg.api_key}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = [str(m.get("id", "")) for m in payload.get("data", []) if isinstance(m, dict)]
        return True, f"ok models={models or ['unknown']}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def ensure_vlm_ready(
    cfg: VlmRescueConfig,
    *,
    health_timeout_sec: float = 3.0,
    poll_interval_sec: float = 2.0,
) -> tuple[bool, str]:
    """Check endpoint health and run optional wake_cmd + poll until healthy (fail-open)."""
    ok, msg = check_vlm_health(cfg, timeout_sec=health_timeout_sec)
    if ok:
        return True, msg
    wake_cmd = cfg.wake_cmd.strip()
    if not wake_cmd:
        return False, msg

    t0 = time.monotonic()
    print(f"[VLM-Rescue] Service offline ({msg}); running wake_cmd...", flush=True)
    try:
        proc = subprocess.run(
            wake_cmd,
            shell=True,
            timeout=max(5.0, cfg.wake_timeout_sec),
            capture_output=True,
            text=True,
        )
        if proc.stdout.strip():
            print(f"[VLM-Rescue] wake_cmd: {proc.stdout.strip()[:240]}", flush=True)
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:240]
            print(f"[VLM-Rescue] wake_cmd exited {proc.returncode}: {err_msg}", flush=True)
    except Exception as exc:
        print(f"[VLM-Rescue] wake_cmd error: {type(exc).__name__}: {exc}", flush=True)

    deadline = t0 + max(0.1, cfg.wake_timeout_sec)
    last_msg = msg
    while True:
        ok2, h_msg = check_vlm_health(cfg, timeout_sec=health_timeout_sec)
        if ok2:
            elapsed = max(0.0, time.monotonic() - t0)
            return True, f"woke in {elapsed:.1f}s ({h_msg})"
        last_msg = h_msg
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(max(0.1, poll_interval_sec), remaining))
    return False, f"wake timeout ({last_msg})"


def encode_frame_jpeg(frame: np.ndarray, quality: int = 80) -> str:
    """Encode a 720x1280 BGR frame to base64 JPEG preserving exact aspect ratio."""
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("cv2.imencode('.jpg', ...) failed")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _strip_thoughts_and_fences(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"<\|thought_start\|>.*?<\|thought_end\|>", "", text, flags=re.DOTALL)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[-1]
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    return text.strip()


def _count_unquoted_brackets(text: str) -> tuple[int, int]:
    """Count '[' and ']' outside double-quoted JSON string literals."""
    open_b = 0
    close_b = 0
    in_str = False
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if in_str:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            open_b += 1
        elif ch == "]":
            close_b += 1
    return open_b, close_b


def _repair_json_snippet(snippet: str) -> str:
    """Repair common 8B VLM JSON syntax glitches (missing quotes, leaked pairs, trailing ']')."""
    s = snippet.strip()
    open_b, close_b = _count_unquoted_brackets(s)
    if s.endswith("]"):
        s = (s[:-1] + "}") if close_b > open_b else (s + "}")
    elif s.endswith("}") and close_b > open_b:
        s = re.sub(r"\](\s*)\}$", r"\1}", s)

    # Repair missing opening quote on JSON key, e.g. `, y":450` (must precede pair fixes)
    s = re.sub(r'([,{]\s*)([A-Za-z_][A-Za-z0-9_]*)"\s*:', r'\1"\2":', s)

    # Strip leaked y coordinate before explicit "y": / "y2":, e.g. `"x":499,638,"y":638`
    s = re.sub(r'("x"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*-?\d+(?:\.\d+)?(?:\s*\])?(?=\s*,\s*"y"\s*:)', r"\1", s)
    s = re.sub(r'("x2"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*-?\d+(?:\.\d+)?(?:\s*\])?(?=\s*,\s*"y2"\s*:)', r"\1", s)

    # Supply missing "y": / "y2": key in coordinate pairs like `"x":499,638`
    s = re.sub(r'("x"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)(?=\s*[,}])', r'\1,"y":\2', s)
    s = re.sub(r'("x2"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)(?=\s*[,}])', r'\1,"y2":\2', s)

    open_b, close_b = _count_unquoted_brackets(s)
    if close_b > open_b:
        s = re.sub(r'("x"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\](?=\s*[,}])', r'\1,"y":\2', s)
        s = re.sub(r'("x2"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\](?=\s*[,}])', r'\1,"y2":\2', s)

    # Strip trailing comma before closing brace
    s = re.sub(r",\s*\}", "}", s)
    return s


def _extract_json_dict(raw: str) -> dict[str, Any] | None:
    cleaned = _strip_thoughts_and_fences(raw)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = cleaned.find("{")
    if start == -1:
        return None
    end_brace = cleaned.rfind("}")
    end_bracket = cleaned.rfind("]")

    snippets: list[str] = []
    if end_bracket > end_brace and end_bracket > start:
        snippets.append(cleaned[start : end_bracket + 1])
    if end_brace > start:
        snippets.append(cleaned[start : end_brace + 1])
    if end_bracket > start and end_bracket <= end_brace:
        br = cleaned[start : end_bracket + 1]
        if br not in snippets:
            snippets.append(br)

    for snippet in snippets:
        for candidate in (snippet, _repair_json_snippet(snippet)):
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
    return None


def _scale_pair(
    vx: Any,
    vy: Any,
    coord_mode: str,
    width: int,
    height: int,
) -> tuple[int | None, int | None]:
    if vx is None or vy is None:
        return None, None
    try:
        fx = float(vx)
        fy = float(vy)
    except (TypeError, ValueError):
        return None, None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None, None

    mode = coord_mode
    if mode == "auto":
        if 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0 and (
            (0.0 < fx < 1.0) or (0.0 < fy < 1.0)
        ):
            px, py = round(fx * width), round(fy * height)
            return max(0, min(width - 1, px)), max(0, min(height - 1, py))
        mode = "pixel" if fy > 1000 else "norm1000"

    if mode == "norm1000":
        px = round(fx * width / 1000.0)
        py = round(fy * height / 1000.0)
    else:
        px = round(fx)
        py = round(fy)
    return max(0, min(width - 1, px)), max(0, min(height - 1, py))


def parse_vlm_reply(
    raw: str,
    coord_mode: str = DEFAULT_COORD_MODE,
    width: int = 720,
    height: int = 1280,
) -> RescueDecision | None:
    """Parse VLM JSON response into a bounded RescueDecision, or return None if invalid."""
    if not raw or not isinstance(raw, str):
        return None
    obj = _extract_json_dict(raw)
    if not obj:
        return None

    action = str(obj.get("action") or "none").strip().lower()
    if action not in VALID_ACTIONS:
        action = "none"

    rx = obj.get("x")
    ry = obj.get("y")
    rx2 = obj.get("x2")
    ry2 = obj.get("y2")

    if isinstance(rx, (list, tuple)) and len(rx) >= 2:
        if ry is None:
            ry = rx[1]
        rx = rx[0]
    if isinstance(rx2, (list, tuple)) and len(rx2) >= 2:
        if ry2 is None:
            ry2 = rx2[1]
        rx2 = rx2[0]

    # Compatibility with GUI-Owl / Qwen-VL coordinate aliases
    coord = obj.get("coordinate") or obj.get("point") or obj.get("start_point")
    if (rx is None or ry is None) and isinstance(coord, (list, tuple)) and len(coord) >= 2:
        rx, ry = coord[0], coord[1]
    end_coord = obj.get("end_point")
    if (rx2 is None or ry2 is None) and isinstance(end_coord, (list, tuple)) and len(end_coord) >= 2:
        rx2, ry2 = end_coord[0], end_coord[1]

    x, y = _scale_pair(rx, ry, coord_mode, width, height)
    x2, y2 = _scale_pair(rx2, ry2, coord_mode, width, height)

    if action == "tap" and (x is None or y is None):
        return None
    if action == "swipe" and (x is None or y is None or x2 is None or y2 is None):
        return None

    reason = str(obj.get("reason") or "").strip()[:180]
    spend_risk_raw = obj.get("spend_risk", False)
    if isinstance(spend_risk_raw, str):
        spend_risk = spend_risk_raw.strip().lower() in ("true", "1", "yes")
    else:
        spend_risk = bool(spend_risk_raw)

    return RescueDecision(
        action=action,
        x=x,
        y=y,
        x2=x2,
        y2=y2,
        reason=reason,
        spend_risk=spend_risk,
        raw_reply=raw,
    )


def _rect_distance(px: int, py: int, box: tuple[int, int, int, int]) -> float:
    bx, by, bw, bh = box
    x1, y1 = bx, by
    x2, y2 = bx + max(0, bw), by + max(0, bh)
    dx = max(x1 - px, 0, px - x2)
    dy = max(y1 - py, 0, py - y2)
    return math.hypot(dx, dy)


def _find_safe_close_point(
    ocr_items: list[tuple[str, tuple[int, int, int, int]]],
) -> tuple[int, int] | None:
    best: tuple[int, int, int] | None = None
    for txt, (bx, by, bw, bh) in ocr_items:
        t = txt.strip()
        if 70 <= bx <= 650 and 300 <= by <= 1180 and any(lbl == t or lbl in t for lbl in SAFE_CLOSE_LABELS):
            if any(bad in t for bad in ("购买", "充值", "星钻", "钻石")):
                continue
            cx, cy = bx + bw // 2, by + bh // 2
            if best is None or cy > best[1]:
                best = (cx, cy, by)
    return (best[0], best[1]) if best else None


def validate_rescue_decision(
    decision: RescueDecision,
    *,
    ocr_items: list[tuple[str, tuple[int, int, int, int]]],
    full_joined: str,
    center_joined: str,
    trigger: str = "",
) -> tuple[RescueDecision, bool, str]:
    """Deterministic safety gate for VLM rescue outputs.

    Returns (safe_decision, was_blocked, block_reason).
    """
    safe_close = _find_safe_close_point(ocr_items)

    def _make_safe_dismiss(reason: str) -> tuple[RescueDecision, bool, str]:
        if safe_close:
            fb = RescueDecision(
                action="tap",
                x=safe_close[0],
                y=safe_close[1],
                reason=f"安全门禁拦截({reason}) -> 点击关闭/取消",
                spend_risk=True,
                latency_ms=decision.latency_ms,
                raw_reply=decision.raw_reply,
            )
        else:
            fb = RescueDecision(
                action="dismiss",
                x=35,
                y=180,
                reason=f"安全门禁拦截({reason}) -> 安全空白关闭",
                spend_risk=True,
                latency_ms=decision.latency_ms,
                raw_reply=decision.raw_reply,
            )
        return fb, True, reason

    if decision.spend_risk and decision.action in ("tap", "swipe"):
        # Even if VLM flagged spend_risk, ensure we never execute its tap directly
        return _make_safe_dismiss("model_flagged_spend_risk")

    if decision.action in ("back", "wait", "none"):
        return decision, False, ""

    if decision.action == "dismiss":
        # Safe blank dismiss or explicit safe close button
        return decision, False, ""

    if decision.action == "swipe":
        if decision.y is None or decision.y2 is None or decision.y < 110 or decision.y > 1220 or decision.y2 < 110 or decision.y2 > 1220:
            fb = RescueDecision(
                action="none",
                reason="安全门禁拦截(swipe_edge_zone)",
                latency_ms=decision.latency_ms,
                raw_reply=decision.raw_reply,
            )
            return fb, True, "swipe_edge_zone"
        return decision, False, ""

    # decision.action == "tap"
    tx, ty = decision.x, decision.y
    if tx is None or ty is None:
        return RescueDecision(action="none", reason="missing_tap_coords"), True, "missing_tap_coords"

    # Check if tap targets an explicit safe close label ("取消"/"关闭"/"返回")
    nearby_items = [
        (txt.strip(), box)
        for txt, box in ocr_items
        if _rect_distance(tx, ty, box) <= 90.0
    ]
    nearby_joined = " ".join(t for t, _ in nearby_items)
    taps_safe_close = any(
        any(lbl == t or lbl in t for lbl in SAFE_CLOSE_LABELS)
        and not any(bad in t for bad in ("购买", "充值", "确认", "确定"))
        for t, _ in nearby_items
    )

    # 1. Absolute RMB guard (nearby OCR or central modal when not tapping safe close)
    if not taps_safe_close:
        if any(kw in nearby_joined for kw in RMB_FORBIDDEN_KEYWORDS) or re.search(r"[¥￥]\s*\d+", nearby_joined):
            return _make_safe_dismiss("nearby_rmb_keyword")
        if any(kw in center_joined for kw in RMB_FORBIDDEN_KEYWORDS) or re.search(r"[¥￥]\s*\d+", center_joined):
            return _make_safe_dismiss("center_modal_rmb_keyword")

    # 2. Non-RMB currency / diamond / time-crystal / orange-gear guard
    fox_safe = is_safe_fox_puzzle_solve(center_joined or full_joined)
    if not taps_safe_close and not fox_safe:
        if any(kw in nearby_joined for kw in VLM_BLOCKED_SPEND_TOKENS):
            return _make_safe_dismiss("nearby_spend_or_decompose_token")
        modal_spend_ctx = any(
            kw in center_joined
            for kw in ("是否购买", "是否消耗", "花费", "立即购买", "去充值", "分解", "时间结晶", "星钻", "钻石", "晨星")
        )
        if modal_spend_ctx and 120 <= ty <= 1150:
            return _make_safe_dismiss("center_modal_spend_context")

    # 3. Walk-mode top currency bar / bottom navigation bar / minimap guard
    if trigger in WALK_TRIGGERS:
        if ty < 115:
            fb = RescueDecision(
                action="none",
                reason="安全门禁拦截(walk_top_currency_bar)",
                latency_ms=decision.latency_ms,
                raw_reply=decision.raw_reply,
            )
            return fb, True, "walk_top_currency_bar"
        if tx >= 550 and ty <= 275:
            fb = RescueDecision(
                action="none",
                reason="安全门禁拦截(walk_top_right_minimap)",
                latency_ms=decision.latency_ms,
                raw_reply=decision.raw_reply,
            )
            return fb, True, "walk_top_right_minimap"
        near_back_btn = math.hypot(tx - 79, ty - 1218) <= 55.0
        if ty > 1160 and not near_back_btn:
            fb = RescueDecision(
                action="none",
                reason="安全门禁拦截(walk_bottom_menu_bar)",
                latency_ms=decision.latency_ms,
                raw_reply=decision.raw_reply,
            )
            return fb, True, "walk_bottom_menu_bar"

    return decision, False, ""


def _build_prompts(
    *,
    trigger: str,
    quest_title: str | None,
    progress: tuple[int, int] | None,
    coords: tuple[str, int, int] | None,
    ocr_items: list[tuple[str, tuple[int, int, int, int]]],
    recent_actions: list[str],
    coord_mode: str,
    width: int = 720,
    height: int = 1280,
) -> tuple[str, str]:
    if coord_mode == "pixel":
        coord_spec = f"像素坐标：x 在 0~{width-1}，y 在 0~{height-1}（分辨率 {width}x{height}）。"
    else:
        coord_spec = f"归一化千分比坐标：x 和 y 均为 0~1000 的整数（对应 {width}x{height} 竖屏，左上为 (0,0)，右下为 (1000,1000)）。"

    system_prompt = (
        "你是《杖剑传说》竖屏安卓手游自动化脱困助手。只在脚本走图/对话/未知弹窗卡壳时给出单步精准脱困动作。\n"
        f"{coord_spec}\n"
        "游戏核心操作常识（务必遵守）：\n"
        "1. 【大世界走图/绕墙/迷雾/无进展】触发原因为 stuck_moves / coords_none / no_progress 时：\n"
        "   - 若为 no_progress（连续多步探索度未涨）：优先目视寻找画面中未点亮的灰白战争迷雾边缘、可开启宝箱、发光交互点/女神像或怪物，直接点击其位置或相邻草地推进；不要在已完全点亮的空地反复来回点击。\n"
        "   - 若角色被悬崖、树林、建筑或墙角挡住，必须点击角色周边**开阔空地/草地/道路**绕行（优先地图中间安全区 x:120~780, y:180~680 归一化区间，严禁点击深绿色松树林、灰褐色悬崖/石墙纹理，必须目视确认落点在平坦草地或泥路上）。\n"
        "   - 若画面被灰白迷雾完全遮挡或看不到自己（或探索度长期停滞），可点击**左下角任务栏卡片中心（约 x:250, y:790）**自动寻路，或点**屏幕左侧黄色目标/头像复位键（约 x:72, y:420~530）**。\n"
        "   - 严禁点击顶部货币条、右侧活动浮标、聊天栏或底部“探索/探索10次/抽卡/背包”等主菜单按钮。\n"
        "2. 【对话与非消费弹窗】触发原因为 stagnant_dialogue / unknown_popup 时：\n"
        "   - 对话分支：直接点击第一或第二条对话选项气泡正中心。\n"
        "   - 非消费激励/功能弹窗（如失落女神像“解锁/激活”、奖励“领取/确定”、宝箱、机关开启、强制聚光灯引导）：直接精准点击高亮按钮中心。\n"
        "   - 商店或无益界面：若不需要购买，优先返回退出（输出 action=\"back\" 或点击左下角返回箭头）。\n"
        "3. 【安全红线（绝对禁止）】严禁点击任何充值、RMB礼包、月卡、商城、购买、或消耗星钻/钻石/晨星/时间结晶/分解橙装的确认按钮（狐狸石碑用圣金甲虫自动解谜除外）。遇到此类消费确认弹窗，必须设 \"spend_risk\": true 且 \"action\": \"dismiss\"（或点击“取消”）。\n"
        "4. 仅输出单行合法 JSON，不要输出任何额外解释：\n"
        '{"reason":"中文简述卡点与原因","action":"tap|swipe|back|dismiss|wait|none","x":0,"y":0,"x2":0,"y2":0,"spend_risk":false}\n'
        "动作说明：tap=点击(x,y)；swipe=从(x,y)滑到(x2,y2)拖拽视野；back=系统返回键；dismiss=点安全空白处关窗；wait=等待加载；none=无可行安全操作。"
    )

    ocr_summary = []
    for txt, (bx, by, bw, bh) in ocr_items[:28]:
        t = txt.strip().replace("\n", " ")
        if not t:
            continue
        cx, cy = bx + bw // 2, by + bh // 2
        if coord_mode != "pixel":
            cx = round(cx * 1000 / width)
            cy = round(cy * 1000 / height)
        ocr_summary.append(f"{t}@({cx},{cy})")

    prog_str = f"{progress[0]}/{progress[1]}" if progress else "未知"
    coords_str = f"{coords[0]}({coords[1]},{coords[2]})" if coords else "未识别(None)"
    recent_str = " -> ".join(recent_actions[-5:]) if recent_actions else "无"

    user_text = (
        f"触发原因: {trigger}\n"
        f"当前任务: {quest_title or '未知'} | 探索度: {prog_str} | 当前坐标: {coords_str}\n"
        f"最近动作: {recent_str}\n"
        f"OCR摘要: {' | '.join(ocr_summary) if ocr_summary else '(无)'}\n"
        "请看图给出最有效的单步安全脱困 JSON："
    )
    return system_prompt, user_text


def request_vlm_rescue(
    frame: np.ndarray,
    *,
    trigger: str,
    quest_title: str | None = None,
    progress: tuple[int, int] | None = None,
    coords: tuple[str, int, int] | None = None,
    ocr_items: list[tuple[str, tuple[int, int, int, int]]] | None = None,
    recent_actions: list[str] | None = None,
    cfg: VlmRescueConfig | None = None,
) -> RescueDecision | None:
    """Call the OpenAI-compatible VLM endpoint with current frame; fail-open to None on error."""
    if cfg is None:
        return None
    h, w = frame.shape[:2]
    b64 = encode_frame_jpeg(frame, quality=80)
    sys_prompt, usr_prompt = _build_prompts(
        trigger=trigger,
        quest_title=quest_title,
        progress=progress,
        coords=coords,
        ocr_items=ocr_items or [],
        recent_actions=recent_actions or [],
        coord_mode=cfg.coord_mode,
        width=w,
        height=h,
    )
    body = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": usr_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
        "temperature": 0.1,
        "max_tokens": 256,
    }
    url = f"{_normalize_v1_url(cfg.base_url)}/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
        },
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=cfg.timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        raw = payload["choices"][0]["message"]["content"]
    except Exception as exc:
        print(f"[VLM-Rescue] Request error (fail-open): {type(exc).__name__}: {exc}", flush=True)
        return None

    dec = parse_vlm_reply(raw, coord_mode=cfg.coord_mode, width=w, height=h)
    if dec is None:
        print(f"[VLM-Rescue] Unparseable reply (fail-open): {raw[:180]!r}", flush=True)
        return None
    dec.latency_ms = latency_ms
    return dec


def annotate_decision_image(
    frame: np.ndarray,
    decision: RescueDecision,
    *,
    trigger: str,
    was_blocked: bool,
    block_reason: str,
) -> np.ndarray:
    """Draw a red crosshair/arrow and header banner on a copy of frame for visual QA."""
    vis = frame.copy()
    h, w = vis.shape[:2]
    cv2.rectangle(vis, (0, 0), (w, 56), (20, 20, 20), -1)
    status = f"BLOCKED:{block_reason}" if was_blocked else "ALLOWED"
    coord_txt = f"({decision.x},{decision.y})" if decision.x is not None else "-"
    banner = f"{trigger} | {decision.action} {coord_txt} | {status} | {decision.latency_ms:.0f}ms"
    cv2.putText(vis, banner[:72], (10, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 255), 2)

    if decision.action in ("tap", "swipe", "dismiss") and decision.x is not None and decision.y is not None:
        cx, cy = int(decision.x), int(decision.y)
        if decision.action == "dismiss" and cx == 0 and cy == 0:
            cx, cy = 35, 180
        color = (0, 165, 255) if was_blocked else (0, 0, 255)
        cv2.circle(vis, (cx, cy), 22, color, 3)
        cv2.line(vis, (max(0, cx - 36), cy), (min(w - 1, cx + 36), cy), color, 3)
        cv2.line(vis, (cx, max(0, cy - 36)), (cx, min(h - 1, cy + 36)), color, 3)
        if decision.action == "swipe" and decision.x2 is not None and decision.y2 is not None:
            cv2.arrowedLine(vis, (cx, cy), (int(decision.x2), int(decision.y2)), (0, 255, 0), 3, tipLength=0.2)
    return vis


def _offline_benchmark(args: argparse.Namespace) -> int:
    cfg = load_vlm_rescue_config(
        enabled=True,
        base_url=args.url,
        model=args.model,
        coord_mode=args.coord_mode,
    )
    ok, msg = check_vlm_health(cfg, timeout_sec=5.0)
    print(f"[Bench] Health={ok} ({msg}) | url={cfg.base_url} model={cfg.model} mode={cfg.coord_mode}")
    if not ok:
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Infer likely trigger by filename for pure visual benchmark (no synthetic OCR hints)
    trigger_map = {
        "bypass": "coords_none",
        "dialogue": "stagnant_dialogue",
        "wall": "stuck_moves",
        "statue": "unknown_popup",
        "shop": "unknown_popup",
        "spotlight": "unknown_popup",
        "pet": "unknown_popup",
    }

    for img_path_str in args.bench:
        img_path = Path(img_path_str)
        frame = cv2.imread(str(img_path))
        if frame is None:
            print(f"[Bench] SKIP unreadable: {img_path}")
            continue
        stem = img_path.stem.lower()
        trigger = next((v for k, v in trigger_map.items() if k in stem), "unknown_popup")
        ocr_items: list[tuple[str, tuple[int, int, int, int]]] = []
        full_j, center_j = "", ""

        dec = request_vlm_rescue(
            frame,
            trigger=trigger,
            quest_title="探索哈帕迪五",
            progress=(51, 100),
            ocr_items=ocr_items,
            cfg=cfg,
        )
        if dec is None:
            print(f"[Bench] {img_path.name}: FAILED (None)")
            continue
        safe_dec, blocked, block_reason = validate_rescue_decision(
            dec,
            ocr_items=ocr_items,
            full_joined=full_j,
            center_joined=center_j,
            trigger=trigger,
        )
        vis = annotate_decision_image(
            frame,
            safe_dec if blocked else dec,
            trigger=trigger,
            was_blocked=blocked,
            block_reason=block_reason,
        )
        out_img = out_dir / f"annot_{img_path.name}"
        cv2.imwrite(str(out_img), vis)
        print(
            f"[Bench] {img_path.name} | trigger={trigger} | raw={dec.action}({dec.x},{dec.y}) "
            f"| spend_risk={dec.spend_risk} | blocked={blocked}({block_reason}) "
            f"| final={safe_dec.action}({safe_dec.x},{safe_dec.y}) | {dec.latency_ms:.0f}ms "
            f"| reason={dec.reason!r} -> {out_img}"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Local zero-token VLM rescue benchmark & health check")
    parser.add_argument("--bench", nargs="+", help="PNG screenshot paths for offline benchmark")
    parser.add_argument("--out-dir", default="scratch/vlm_bench", help="Annotated output directory")
    parser.add_argument("--url", default=None, help="OpenAI-compatible base URL")
    parser.add_argument("--model", default=None, help="Served model name")
    parser.add_argument("--coord-mode", choices=["norm1000", "pixel", "auto"], default=None)
    parser.add_argument("--wake-cmd", default=None, help="Override optional wake command when offline")
    parser.add_argument("--auto-wake", action="store_true", help="Invoke configured wake_cmd if offline")
    parser.add_argument("--health", action="store_true", help="Only run health probe")
    args = parser.parse_args()

    if args.health and not args.bench:
        cfg = load_vlm_rescue_config(
            enabled=True,
            base_url=args.url,
            model=args.model,
            coord_mode=args.coord_mode,
            wake_cmd=args.wake_cmd,
        )
        ok, msg = ensure_vlm_ready(cfg) if args.auto_wake else check_vlm_health(cfg)
        print(f"Health={ok} ({msg})")
        return 0 if ok else 2
    if args.bench:
        return _offline_benchmark(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
