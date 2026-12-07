#!/usr/bin/env python3
"""macOS-native MaaFramework zero-token runner for 《杖剑传说》 (AVD/ADB)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PROFILE_PATH = ROOT / "config" / "profile.json"
RUNS_LOG_PATH = ROOT / "logs" / "runs.jsonl"
MAAZJCS_DIR = ROOT / "maazjcs"
INTERFACE_PATH = MAAZJCS_DIR / "interface.json"
RESOURCE_BASE = MAAZJCS_DIR / "resource" / "base"
AGENT_MAIN = MAAZJCS_DIR / "agent" / "main.py"

DEFAULT_SERIAL = "emulator-5554"
APP_PACKAGE = "com.leiting.zjcs"
SHORT_SIDE = 720

# Safe zero-spend dailies
SAFE_DAILY_PRESET = [
    "StartUp",
    "Mail",
    "Bed",
    "Cart",
    "RewardRecovery",
    "Adventure",
    "Guild",
    "Arena",
    "FantasyStairs",
    "BeastTrial",
    "CommissionTask",
    "Prize",
]

# Tasks that spend in-game currency, gacha tickets, or decompose equipment:
# blocked from blind scripts; allowed only via --allow-spend after AI/user evaluation.
SPENDING_TASKS = {"Store", "Tree", "Wish", "CountryGacha", "Material", "Equipment", "Fruit"}

# Forced pipeline override protecting Orange (传说) and higher gear during Equipment decomposition
SAFE_EQUIPMENT_ORANGE_GUARD = {
    "ChoosePurpleEquipment": {
        "next": ["StopResolveEquipment", "ResolveEquipment"],
    }
}


def deep_merge(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge pipeline_override dictionaries."""
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


def load_interface() -> dict[str, Any]:
    return json.loads(INTERFACE_PATH.read_text(encoding="utf-8"))


def load_profile() -> dict[str, Any]:
    if PROFILE_PATH.exists():
        try:
            return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def append_run_log(record: dict[str, Any]) -> None:
    """Append a structured JSON line to logs/runs.jsonl."""
    RUNS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {"timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), **record}
    with RUNS_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def run_adb(serial: str, *args: str, timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["adb", "-s", serial, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def find_target_adb_device(serial: str):
    from maa.toolkit import Toolkit

    devices = Toolkit.find_adb_devices()
    for dev in devices:
        if str(dev.address) == serial:
            return dev
    return None


def resolve_task(interface: dict[str, Any], name_or_entry: str) -> dict[str, Any]:
    for task in interface.get("task", []):
        if task.get("entry") == name_or_entry or task.get("name") == name_or_entry:
            return task
    raise ValueError(f"Unknown task '{name_or_entry}'. Run --list-tasks to inspect valid names/entries.")


def _substitute_input_placeholders(obj: Any, values: dict[str, tuple[str, str]]) -> Any:
    """Recursively replace `{name}` placeholders cleanly without JSON string escaping bugs."""
    if isinstance(obj, dict):
        return {k: _substitute_input_placeholders(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_input_placeholders(v, values) for v in obj]
    if isinstance(obj, str):
        for name, (val, ptype) in values.items():
            ph = "{" + name + "}"
            if obj == ph and ptype == "int":
                return int(val)
            if ph in obj:
                obj = obj.replace(ph, val)
        return obj
    return obj


def build_default_override(
    interface: dict[str, Any],
    task: dict[str, Any],
    user_opts: dict[str, str],
    allow_decompose_orange: bool = False,
) -> dict[str, Any]:
    """Assemble pipeline_override from interface.json task defaults + profile + user --opt overrides."""
    override: dict[str, Any] = {}
    if isinstance(task.get("pipeline_override"), dict):
        deep_merge(override, json.loads(json.dumps(task["pipeline_override"])))

    all_options = interface.get("option", {})
    for opt_name in task.get("option", []):
        opt_def = all_options.get(opt_name)
        if not opt_def:
            continue
        opt_type = opt_def.get("type", "select")
        if opt_type in ("select", "switch"):
            chosen = user_opts.get(opt_name) or opt_def.get("default_case")
            cases = opt_def.get("cases", [])
            match = next((c for c in cases if c.get("name") == chosen or c.get("label") == chosen), None)
            if match is None and cases:
                match = cases[0]
            if match and isinstance(match.get("pipeline_override"), dict):
                deep_merge(override, json.loads(json.dumps(match["pipeline_override"])))
        elif opt_type == "checkbox":
            selected = (
                [s.strip() for s in user_opts[opt_name].split(",") if s.strip()]
                if opt_name in user_opts
                else opt_def.get("default_cases", [])
            )
            for c in opt_def.get("cases", []):
                if c.get("name") in selected or c.get("label") in selected:
                    if isinstance(c.get("pipeline_override"), dict):
                        deep_merge(override, json.loads(json.dumps(c["pipeline_override"])))
        elif opt_type == "input":
            if isinstance(opt_def.get("pipeline_override"), dict):
                values: dict[str, tuple[str, str]] = {}
                for inp in opt_def.get("inputs", []):
                    val = user_opts.get(f"{opt_name}.{inp['name']}") or user_opts.get(opt_name) or str(inp.get("default", ""))
                    values[inp["name"]] = (val, inp.get("pipeline_type", "string"))
                substituted = _substitute_input_placeholders(opt_def["pipeline_override"], values)
                deep_merge(override, substituted)

    if task.get("entry") == "Equipment" and not allow_decompose_orange:
        deep_merge(override, json.loads(json.dumps(SAFE_EQUIPMENT_ORANGE_GUARD)))
    return override


def ensure_safe_default_instance_config(enabled_entries: list[str] | None = None) -> None:
    """Sync MaaZjcs's config/instances/default.json so _enabled_task_entries() works cleanly."""
    cfg = MAAZJCS_DIR / "config" / "instances" / "default.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    items = [{"entry": e, "default_check": True, "option": []} for e in (enabled_entries or [])]
    cfg.write_text(json.dumps({"TaskItems": items}, ensure_ascii=False, indent=2), encoding="utf-8")


def print_recent_logs(logs_dir: Path, lines: int = 12) -> None:
    agent_log = logs_dir / "agent.log"
    if agent_log.exists():
        tail = agent_log.read_text(encoding="utf-8", errors="ignore").splitlines()[-lines:]
        if tail:
            print("  [agent.log tail]")
            for l in tail:
                print(f"    {l}")


def _ocr_results(sess: "MaaSession", frame, roi: list[int] | None = None) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Run local MaaFramework OCR and return list of (text, (x, y, w, h))."""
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


def _is_on_home_screen(sess: "MaaSession", frame) -> bool:
    """Detect whether we are cleanly on the main Home/World HUD without modal overlays."""
    items = _ocr_results(sess, frame)
    joined = " ".join(t for t, _ in items)
    blockers = (
        "点击空白处关闭",
        "推送通知",
        "开启推送",
        "赛季限定",
        "巡礼之证",
        "巡礼目标",
        "委托任务",
        "每日目标",
        "每周目标",
        "更换装备",
        "宝石镶嵌",
    )
    if any(b in joined for b in blockers):
        return False
    prof = load_profile()
    avatar_hint = str(
        os.environ.get("ZJCS_AVATAR_NAME")
        or prof.get("device", {}).get("avatar_name")
        or prof.get("avatar_name")
        or ""
    ).strip()
    has_top_hud = any(
        y < 140 and (any(k in t for k in ("级", "万", "亿")) or (avatar_hint and avatar_hint in t))
        for t, (_, y, _, _) in items
    )
    has_bottom_hud = any(
        y > 1140 and any(k in t for k in ("家园", "世界", "角色", "公会", "冒险"))
        for t, (_, y, _, _) in items
    )
    return has_top_hud and has_bottom_hud


def recover_to_home(sess: "MaaSession", timeout_sec: float = 18.0) -> bool:
    """Best-effort bounded return to Home/Main HUD between tasks if a task stopped on a subpage."""
    import numpy as np

    deadline = time.monotonic() + timeout_sec
    fallback_idx = 0
    for step in range(8):
        if time.monotonic() > deadline:
            break
        try:
            frame = sess.controller.post_screencap().wait().get()
            if frame is None:
                break
            if _is_on_home_screen(sess, frame):
                return True

            items = _ocr_results(sess, frame)
            joined = " ".join(t for t, _ in items)

            if "推送通知" in joined or "开启推送" in joined:
                sess.controller.post_click(622, 360).wait()
            elif "点击空白处关闭" in joined:
                sess.controller.post_click(360, 1200).wait()
            elif "赛季限定" in joined:
                sess.controller.post_click(35, 180).wait()
            elif "更换装备" in joined or "宝石镶嵌" in joined:
                sess.controller.post_click(645, 190).wait()
            else:
                actions = [
                    ("click(87,1219)", lambda: sess.controller.post_click(87, 1219).wait()),
                    ("click(50,1218)", lambda: sess.controller.post_click(50, 1218).wait()),
                    ("click(35,180)", lambda: sess.controller.post_click(35, 180).wait()),
                    ("key_back(4)", lambda: sess.controller.post_click_key(4).wait()),
                ]
                _, fn = actions[fallback_idx % len(actions)]
                fn()
                time.sleep(1.1)
                after = sess.controller.post_screencap().wait().get()
                if after is not None:
                    diff = float(np.abs(frame.astype(np.int16) - after.astype(np.int16)).mean())
                    fallback_idx = (fallback_idx + 1) if diff < 3.0 else 0
                continue
            time.sleep(1.0)
        except Exception as exc:
            print(f"[recover_to_home] step {step} warn: {exc}", flush=True)
            time.sleep(0.8)
    return False


def read_game_stats(sess: "MaaSession", go_home_first: bool = False) -> dict[str, Any]:
    """Read character stats cleanly via local OCR without spending LLM tokens."""
    if go_home_first:
        recover_to_home(sess, timeout_sec=12.0)
    frame = sess.controller.post_screencap().wait().get()
    if frame is None:
        return {}
    items = _ocr_results(sess, frame)
    stats: dict[str, Any] = {}

    for t, (x, y, _, _) in items:
        if y < 130:
            m_lvl = re.search(r"(\d{2,3})\s*级", t)
            if m_lvl and "level" not in stats:
                stats["level"] = int(m_lvl.group(1))
            if x < 280 and y > 45 and any(u in t for u in ("万", "亿")):
                cleaned = re.sub(r"^[^\d]+", "", t).strip()
                if cleaned:
                    stats["power"] = cleaned
            if x > 280 and y < 85:
                if "✨" in t or len(re.findall(r"[\d.]+[万亿]", t)) >= 2:
                    nums = re.findall(r"[\d.]+[万亿]?", t)
                    if len(nums) >= 2:
                        stats["coins"] = nums[0]
                        stats["diamonds"] = nums[1]
        if 240 <= y <= 310 and x >= 450:
            clean = t.replace("，", ",").replace("（", "(").replace("）", ")").replace(".", ",")
            m_coord = re.search(r"([^\d(]+)?\((\d+)\s*,\s*(\d+)\)", clean)
            if m_coord:
                stats["map_coords"] = f"{(m_coord.group(1) or '').strip()}({m_coord.group(2)},{m_coord.group(3)})"
        if 940 <= y <= 1070 and x < 340:
            if "探索" in t or "深空" in t or re.search(r"\d+\s*/\s*\d+", t):
                stats.setdefault("quest_lines", []).append(t)

    from world_explorer import STAMINA_TIGHT_ROI, _parse_stamina

    tight_stam = _parse_stamina(
        _ocr_results(sess, frame, roi=STAMINA_TIGHT_ROI),
        require_roi_bounds=False,
    )
    if tight_stam is None:
        tight_stam = _parse_stamina(items, require_roi_bounds=True)
    if tight_stam is not None:
        stats["stamina"] = f"{tight_stam}/600"
        stats["stamina_val"] = tight_stam

    if "quest_lines" in stats:
        stats["quest"] = " | ".join(stats.pop("quest_lines"))
    return stats


def cmd_list_tasks() -> int:
    ij = load_interface()
    print(f"MaaZjcs interface v{ij.get('version', '?')} ({len(ij.get('task', []))} tasks):")
    for t in ij.get("task", []):
        entry = t.get("entry", "")
        mark = " [SPEND/RISK]" if entry in SPENDING_TASKS else ""
        opts = ", ".join(t.get("option", []))
        print(f"  {entry:18s} | {t.get('name', '')}{mark}" + (f" | opts: {opts}" if opts else ""))
    print(f"\nPreset 'safe-daily': {', '.join(SAFE_DAILY_PRESET)}")
    print("Preset 'ai-upgrade' (requires --allow-spend): Store, Equipment(safe orange-guard), Material(0-diamond), Tree, Wish, CountryGacha")
    return 0


def cmd_status(serial: str) -> int:
    devices_out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=5).stdout
    online = any(line.startswith(f"{serial}\tdevice") for line in devices_out.splitlines())
    print(f"AVD serial:   {serial} ({'ONLINE' if online else 'OFFLINE'})")
    if not online:
        return 1
    wm = run_adb(serial, "shell", "wm", "size").stdout.strip()
    pid = run_adb(serial, "shell", "pidof", APP_PACKAGE).stdout.strip()
    pkg = run_adb(serial, "shell", "pm", "list", "packages", APP_PACKAGE).stdout.strip()
    top = run_adb(serial, "shell", "dumpsys", "window", "displays").stdout
    focus_line = next((l.strip() for l in top.splitlines() if "mCurrentFocus" in l or "mFocusedApp" in l), "unknown")
    print(f"Display:      {wm}")
    print(f"Installed:    {pkg or 'NO'}")
    print(f"Game PID:     {pid or 'NOT RUNNING'}")
    print(f"Window focus: {focus_line[:120]}")
    return 0


def cmd_screenshot(serial: str, out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(["adb", "-s", serial, "exec-out", "screencap", "-p"], capture_output=True, timeout=15)
    if res.returncode != 0 or not res.stdout.startswith(b"\x89PNG"):
        print("Failed to capture PNG screenshot via adb.", file=sys.stderr)
        return 1
    out_path.write_bytes(res.stdout)
    print(f"Saved screenshot ({len(res.stdout)} bytes) -> {out_path}")
    return 0


class MaaSession:
    """Context manager wiring AdbController, Resource, Agent subprocess, and Tasker."""

    def __init__(self, serial: str, headless_logs: Path | None = None, enabled_entries: list[str] | None = None):
        self.serial = serial
        self.logs_dir = headless_logs or (ROOT / "logs")
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.enabled_entries = enabled_entries or []
        self.agent_proc: subprocess.Popen[str] | None = None
        self.client = None
        self.resource = None
        self.controller = None
        self.tasker = None

    def __enter__(self) -> "MaaSession":
        from maa.agent_client import AgentClient
        from maa.controller import AdbController
        from maa.resource import Resource
        from maa.tasker import Tasker
        from maa.toolkit import Toolkit

        ensure_safe_default_instance_config(self.enabled_entries)
        Toolkit.init_option(MAAZJCS_DIR)
        Tasker.set_log_dir(self.logs_dir)

        dev = find_target_adb_device(self.serial)
        if dev is None:
            raise RuntimeError(f"ADB device '{self.serial}' not found by MaaFramework Toolkit.")

        self.controller = AdbController(
            adb_path=dev.adb_path,
            address=dev.address,
            screencap_methods=dev.screencap_methods,
            input_methods=dev.input_methods,
            config=dev.config,
        )
        self.controller.set_screenshot_target_short_side(SHORT_SIDE)
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError(f"Failed to connect AdbController to {self.serial}")

        self.resource = Resource()
        if not self.resource.post_bundle(RESOURCE_BASE).wait().succeeded:
            raise RuntimeError(f"Failed to load MaaZjcs resource bundle from {RESOURCE_BASE}")

        sock_id = f"zjcs-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.client = AgentClient(sock_id)
        self.client.bind(self.resource)
        self.client.set_timeout(30000)

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        agent_log = (self.logs_dir / "agent.log").open("a", encoding="utf-8")
        self.agent_proc = subprocess.Popen(
            [sys.executable, str(AGENT_MAIN), sock_id],
            cwd=str(MAAZJCS_DIR),
            env=env,
            stdout=agent_log,
            stderr=subprocess.STDOUT,
            text=True,
        )

        if not self.client.connect():
            raise RuntimeError("AgentClient failed to connect to agent/main.py subprocess")

        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller):
            raise RuntimeError("Failed to bind Tasker to Resource + AdbController")
        if not self.tasker.inited:
            raise RuntimeError("Tasker failed initialization")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self.client is not None:
                self.client.disconnect()
        except Exception:
            pass
        if self.agent_proc is not None and self.agent_proc.poll() is None:
            self.agent_proc.terminate()
            try:
                self.agent_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.agent_proc.kill()


def cmd_check_maa(serial: str) -> int:
    with MaaSession(serial) as sess:
        frame = sess.controller.post_screencap().wait().get()
        if frame is None:
            raise RuntimeError("AdbController screencap returned None")
        print(f"AdbController OK: device={serial}, frame_shape={frame.shape}, dtype={frame.dtype}")
        print(f"Resource OK:      loaded {RESOURCE_BASE}")
        print(f"AgentClient OK:   connected={sess.client.connected}, agent_pid={sess.agent_proc.pid}")
        print(f"Tasker OK:        inited={sess.tasker.inited}")
    return 0


def cmd_read_stats(serial: str, go_home: bool) -> int:
    with MaaSession(serial) as sess:
        stats = read_game_stats(sess, go_home_first=go_home)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def _merge_profile_defaults(entry: str, user_opts: dict[str, str], profile: dict[str, Any]) -> dict[str, str]:
    merged = dict(profile.get("task_defaults", {}).get(entry, {}))
    merged.update(user_opts)
    return merged


def cmd_run_tasks(
    serial: str,
    task_names: list[str],
    opt_pairs: list[str],
    allow_spend: bool,
    allow_decompose_orange: bool = False,
    continue_on_error: bool = False,
    task_timeout: int = 300,
) -> tuple[int, list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    ij = load_interface()
    profile = load_profile()
    user_opts: dict[str, str] = {}
    for pair in opt_pairs:
        if "=" not in pair:
            raise ValueError(f"Invalid --opt '{pair}', expected key=value")
        k, v = pair.split("=", 1)
        user_opts[k.strip()] = v.strip()

    resolved = [resolve_task(ij, t) for t in task_names]
    risky = [t["entry"] for t in resolved if t["entry"] in SPENDING_TASKS]
    if risky and not allow_spend:
        raise RuntimeError(
            f"Refusing spending/gacha/decomposition task(s) {risky} without --allow-spend."
        )

    entries = [t["entry"] for t in resolved]
    all_ok = True
    results: list[dict[str, Any]] = []
    with MaaSession(serial, enabled_entries=entries) as sess:
        before_stats = read_game_stats(sess, go_home_first=False)
        for task in resolved:
            entry = task["entry"]
            if entry != "StartUp":
                recover_to_home(sess)
            effective_opts = _merge_profile_defaults(entry, user_opts, profile)
            override = build_default_override(ij, task, effective_opts, allow_decompose_orange=allow_decompose_orange)
            if entry == "Equipment" and not allow_decompose_orange:
                print("==> [Guard] Protecting Orange (传说) and higher gear during Equipment", flush=True)
            print(f"==> Running task: {task['name']} ({entry}) ...", flush=True)
            t0 = time.monotonic()
            job = sess.tasker.post_task(entry, override)
            if getattr(job, "job_id", 1) == 0:
                print(f"<== Failed to post {entry} (invalid pipeline_override or node)", flush=True)
                all_ok = False
                results.append({"entry": entry, "ok": False, "sec": 0.0, "reason": "post_task_failed"})
                if not continue_on_error:
                    return 2, results, before_stats, read_game_stats(sess, go_home_first=False)
                continue
            deadline = t0 + task_timeout
            while not job.done:
                if time.monotonic() > deadline:
                    sess.tasker.post_stop().wait()
                    break
                time.sleep(0.5)
            detail = job.wait().get()
            dt = time.monotonic() - t0
            ok = bool(detail and detail.status.succeeded) if detail else bool(job.succeeded)
            print(f"<== Finished {entry} in {dt:.1f}s: succeeded={ok}", flush=True)
            results.append({"entry": entry, "ok": ok, "sec": round(dt, 1)})
            if not ok:
                all_ok = False
                print_recent_logs(sess.logs_dir)
                recover_to_home(sess)
                if not continue_on_error:
                    return 2, results, before_stats, read_game_stats(sess, go_home_first=False)
        after_stats = read_game_stats(sess, go_home_first=True)
    return (0 if all_ok else 2), results, before_stats, after_stats


def _run_single_world_wave(
    serial: str,
    world_steps: int,
    world_minutes: float,
    min_stamina: int,
    max_defeats: int,
    max_no_progress: int,
    vlm_cfg: Any = None,
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """Run one zero-token world exploration wave and log telemetry to runs.jsonl."""
    from world_explorer import run_world_explorer

    t_w = time.monotonic()
    with MaaSession(serial) as sess:
        before_w = read_game_stats(sess, go_home_first=False)
        wstats = run_world_explorer(
            sess,
            max_steps=world_steps,
            max_minutes=world_minutes,
            min_stamina=min_stamina,
            max_defeats=max_defeats,
            max_no_progress=max_no_progress,
            initial_stamina=before_w.get("stamina_val"),
            vlm_cfg=vlm_cfg,
        )
        after_w = read_game_stats(sess, go_home_first=False)
    elapsed_w = max(time.monotonic() - t_w, 0.1)
    spm = round(wstats.steps * 60.0 / elapsed_w, 1)
    print(
        f"\n[WorldSummary] reason={wstats.stop_reason} | elapsed={elapsed_w:.1f}s ({spm} steps/min) | "
        f"steps={wstats.steps} moves={wstats.moves} maps_completed={wstats.maps_completed} "
        f"combats={wstats.combats_entered} wins={wstats.wins} defeats={wstats.defeats} "
        f"dialogues={wstats.dialogues} popups={wstats.popups_dismissed} spend_guards={wstats.spend_guards_triggered} "
        f"vlm_rescue={wstats.vlm_rescue_calls}/{wstats.vlm_rescue_executed}/{wstats.vlm_rescue_blocked}",
        flush=True,
    )
    print(
        f"[WorldTelemetry] stamina={wstats.start_stamina}->{wstats.end_stamina} "
        f"progress={wstats.start_progress}->{wstats.end_progress} "
        f"coords_visited={len(wstats.coords_visited)} sample={wstats.coords_visited[:12]}",
        flush=True,
    )
    append_run_log({
        "mode": "world",
        "duration_sec": round(elapsed_w, 1),
        "steps_per_min": spm,
        "before_stats": before_w,
        "after_stats": after_w,
        "world_summary": {
            "stop_reason": wstats.stop_reason,
            "steps": wstats.steps,
            "moves": wstats.moves,
            "maps_completed": wstats.maps_completed,
            "combats": wstats.combats_entered,
            "wins": wstats.wins,
            "defeats": wstats.defeats,
            "dialogues": wstats.dialogues,
            "popups": wstats.popups_dismissed,
            "spend_guards": wstats.spend_guards_triggered,
            "vlm_rescue_calls": wstats.vlm_rescue_calls,
            "vlm_rescue_executed": wstats.vlm_rescue_executed,
            "vlm_rescue_blocked": wstats.vlm_rescue_blocked,
            "start_progress": wstats.start_progress,
            "end_progress": wstats.end_progress,
            "coords_visited_count": len(wstats.coords_visited),
        },
    })
    return wstats, before_w, after_w


def _run_auto_upgrade(serial: str, targets: list[str] | None = None) -> tuple[Any, dict[str, Any]]:
    """Run zero-diamond auto-upgrade across equipment/gems/skills/pets/relics/costumes/gifts."""
    from auto_upgrade import run_auto_upgrade

    t_u = time.monotonic()
    with MaaSession(serial) as sess:
        ustats = run_auto_upgrade(sess, targets=targets)
    elapsed_u = max(time.monotonic() - t_u, 0.1)
    summary = {
        "actions": ustats.actions,
        "spend_guards": ustats.spend_guards_triggered,
        "notes": ustats.notes,
        "before_power": ustats.before_stats.get("power"),
        "after_power": ustats.after_stats.get("power"),
        "before_diamonds": ustats.before_stats.get("diamonds"),
        "after_diamonds": ustats.after_stats.get("diamonds"),
    }
    print(f"[UpgradeSummary] elapsed={elapsed_u:.1f}s | {json.dumps(summary, ensure_ascii=False)}", flush=True)
    append_run_log({
        "mode": "auto_upgrade",
        "duration_sec": round(elapsed_u, 1),
        "before_stats": ustats.before_stats,
        "after_stats": ustats.after_stats,
        "upgrade_summary": summary,
    })
    return ustats, summary


def _run_auto_draw(serial: str, targets: list[str] | None = None) -> tuple[Any, dict[str, Any]]:
    """Drain all zero-diamond gacha, wish, and tree pools and log to runs.jsonl."""
    from auto_draw import run_auto_draw

    t_d = time.monotonic()
    with MaaSession(serial) as sess:
        dstats = run_auto_draw(sess, targets=targets)
    elapsed_d = max(time.monotonic() - t_d, 0.1)
    summary = {
        "gacha": dstats.gacha_draws,
        "wish": dstats.wish_draws,
        "tree": dstats.tree_draws,
        "milestones": dstats.milestone_claims,
        "gifts": dstats.gift_claims,
        "spend_guards": dstats.spend_guards_triggered,
        "diamond_abort": dstats.diamond_abort,
        "notes": dstats.notes,
        "before_power": dstats.before_stats.get("power"),
        "after_power": dstats.after_stats.get("power"),
        "before_diamonds": dstats.before_stats.get("diamonds"),
        "after_diamonds": dstats.after_stats.get("diamonds"),
    }
    print(f"[DrawSummary] elapsed={elapsed_d:.1f}s | {json.dumps(summary, ensure_ascii=False)}", flush=True)
    append_run_log({
        "mode": "auto_draw",
        "duration_sec": round(elapsed_d, 1),
        "before_stats": dstats.before_stats,
        "after_stats": dstats.after_stats,
        "draw_summary": summary,
    })
    return dstats, summary


def _run_zero_diamond_prep(
    serial: str,
    opt_pairs: list[str],
    task_timeout: int,
) -> tuple[int, list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Run zero-diamond Store (gold only), Material (owned only), and orange-guarded Equipment."""
    safe_opts = [
        "杂货刷新次数=0",
        "铁矿额外购买次数=0",
        "金矿额外购买次数=0",
        "精华额外购买次数=0",
        "砂矿额外购买次数=0",
        *opt_pairs,
    ]
    t_p = time.monotonic()
    p_rc, p_res, b_p, a_p = cmd_run_tasks(
        serial,
        ["Store", "Material", "Equipment"],
        safe_opts,
        allow_spend=True,
        allow_decompose_orange=False,
        continue_on_error=True,
        task_timeout=min(task_timeout, 180),
    )
    append_run_log({
        "mode": "campaign_prep",
        "tasks": p_res,
        "before_stats": b_p,
        "after_stats": a_p,
        "duration_sec": round(time.monotonic() - t_p, 1),
    })
    return p_rc, p_res, b_p, a_p


def main() -> int:
    parser = argparse.ArgumentParser(description="macOS Zero-Token Runner for 《杖剑传说》")
    parser.add_argument("--serial", default=DEFAULT_SERIAL, help="Target ADB serial (default: emulator-5554)")
    parser.add_argument("--list-tasks", action="store_true", help="List all 25 tasks from MaaZjcs interface.json")
    parser.add_argument("--status", action="store_true", help="Check AVD and game process status")
    parser.add_argument("--check-maa", action="store_true", help="Verify AdbController + Resource + AgentClient handshake")
    parser.add_argument("--read-stats", action="store_true", help="Read current character stats via local OCR")
    parser.add_argument("--go-home", action="store_true", help="Return to Home HUD before --read-stats")
    parser.add_argument("--screenshot", type=Path, help="Capture a screenshot via adb to the given path")
    parser.add_argument("--task", action="append", default=[], help="Task entry or Chinese name (can repeat)")
    parser.add_argument("--preset", choices=["safe-daily", "all-safe", "ai-upgrade"], help="Run a preset sequence")
    parser.add_argument("--opt", action="append", default=[], help="Override task option as key=value")
    parser.add_argument("--allow-spend", action="store_true", help="Allow currency/gacha/decomposition tasks (never real money)")
    parser.add_argument("--allow-decompose-orange", action="store_true", help="Allow decomposing orange/传说 gear (DANGEROUS, off by default)")
    parser.add_argument("--continue-on-error", action="store_true", help="Continue remaining tasks if one fails")
    parser.add_argument("--timeout", type=int, default=300, help="Per-task timeout seconds (default: 300)")
    parser.add_argument("--world", action="store_true", help="Run zero-token world map exploration loop")
    parser.add_argument("--auto-draw", action="store_true", help="Drain all zero-diamond gacha, wish, and tree draw pools")
    parser.add_argument("--draw-targets", default="all", help="Comma-separated draw targets: gacha,wish,tree (default: all)")
    parser.add_argument("--auto-upgrade", action="store_true", help="Run zero-diamond auto-upgrade for equipment/gems/skills/pets/relics/costumes/gifts")
    parser.add_argument("--upgrade-targets", default="all", help="Comma-separated upgrade targets: equipment,gems,skills,pets,relics,costumes,gifts (default: all)")
    parser.add_argument("--campaign", action="store_true", help="Zero-token campaign mode: daily + auto-draw + prep + auto-upgrade + world exploration")
    parser.add_argument("--campaign-waves", type=int, default=4, help="Max world waves in --campaign mode (default: 4)")
    parser.add_argument("--campaign-skip-daily", action="store_true", help="Skip safe-daily at start of --campaign")
    parser.add_argument("--campaign-skip-draw", action="store_true", help="Skip auto-draw in --campaign")
    parser.add_argument("--campaign-skip-prep", action="store_true", help="Skip zero-diamond Store/Material/Equipment prep in --campaign")
    parser.add_argument("--campaign-skip-upgrade", action="store_true", help="Skip auto-upgrade at start of --campaign")
    parser.add_argument("--start-avd", action="store_true", help="Boot target AVD via Quick Boot and exit")
    parser.add_argument("--stop-avd", action="store_true", help="Gracefully stop target AVD (saving Quick Boot snapshot)")
    parser.add_argument("--keep-avd", action="store_true", help="Keep AVD running after batch tasks finish")
    parser.add_argument("--no-auto-start-avd", action="store_true", help="Do not auto-start AVD when offline")
    parser.add_argument("--star-cruise", action="store_true", help="Auto-clear eligible 星海巡游 quick-clear sectors, story logs, gifts & 100/100 quests")
    parser.add_argument("--world-steps", type=int, default=None, help="Max world explorer steps (default: 80, or 300 in --campaign)")
    parser.add_argument("--world-minutes", type=float, default=None, help="Max world explorer minutes (default: 10, or 20 in --campaign)")
    parser.add_argument("--min-stamina", type=int, default=None, help="Minimum stamina floor before stopping (default: 50, or 20 in --campaign)")
    parser.add_argument("--max-defeats", type=int, default=None, help="Stop after N consecutive combat defeats (default: 3)")
    parser.add_argument("--max-no-progress", type=int, default=None, help="Stop after N consecutive stagnant steps (default: 18, or 45 in --campaign)")
    parser.add_argument("--local-vlm-rescue", action="store_true", help="Enable local/LAN VLM rescue on stuck/unknown-popup branches")
    parser.add_argument("--local-vlm-url", default=None, help="Override local VLM OpenAI-compatible base URL")
    parser.add_argument("--local-vlm-model", default=None, help="Override local VLM model name")
    parser.add_argument("--local-vlm-coord-mode", choices=["norm1000", "pixel", "auto"], default=None, help="Override VLM coordinate scaling mode")
    parser.add_argument("--local-vlm-wake-cmd", default=None, help="Override optional wake command when VLM endpoint is offline")
    args = parser.parse_args()

    world_steps = args.world_steps if args.world_steps is not None else (300 if args.campaign else 80)
    world_minutes = args.world_minutes if args.world_minutes is not None else (20.0 if args.campaign else 10.0)
    min_stamina = args.min_stamina if args.min_stamina is not None else (20 if args.campaign else 50)
    max_defeats = args.max_defeats if args.max_defeats is not None else 3
    max_no_progress = args.max_no_progress if args.max_no_progress is not None else (45 if args.campaign else 18)

    from avd_lifecycle import (
        ensure_avd_ready,
        is_game_running,
        load_avd_config,
        resolve_avd_auto_stop,
        stop_avd_graceful,
    )

    if args.list_tasks:
        return cmd_list_tasks()
    if args.status:
        return cmd_status(args.serial)

    avd_cfg = load_avd_config(serial=args.serial)
    if args.start_avd:
        ok, _, msg = ensure_avd_ready(avd_cfg, auto_start=True)
        print(f"[AVD] {msg}", flush=True)
        return 0 if ok else 1

    profile = load_profile()
    tasks = list(args.task)
    run_world = args.world
    if args.preset == "safe-daily":
        tasks.extend(profile.get("presets", {}).get("safe_daily", SAFE_DAILY_PRESET))
    elif args.preset == "all-safe":
        tasks.extend(profile.get("presets", {}).get("safe_daily", SAFE_DAILY_PRESET))
        run_world = True
    elif args.preset == "ai-upgrade":
        tasks.extend(profile.get("presets", {}).get("ai_upgrade", []))

    has_device_action = any([
        args.screenshot,
        args.check_maa,
        args.read_stats,
        tasks,
        run_world,
        args.star_cruise,
        args.campaign,
        args.auto_draw,
        args.auto_upgrade,
    ])
    if not has_device_action:
        if args.stop_avd:
            ok, msg = stop_avd_graceful(args.serial, timeout_sec=avd_cfg.shutdown_timeout_sec)
            print(f"[AVD] {msg}", flush=True)
            return 0 if ok else 1
        parser.print_help()
        return 0

    is_batch = bool(
        args.campaign
        or args.preset
        or tasks
        or args.auto_draw
        or args.auto_upgrade
        or args.star_cruise
        or run_world
    )
    should_stop_avd = resolve_avd_auto_stop(
        is_batch=is_batch,
        keep_avd=bool(args.keep_avd),
        stop_avd=bool(args.stop_avd),
        cfg=avd_cfg,
    )

    ready, _, avd_msg = ensure_avd_ready(avd_cfg, auto_start=not args.no_auto_start_avd)
    print(f"[AVD] {avd_msg}", flush=True)
    if not ready:
        return 1

    rc = 0
    try:
        needs_game = any([
            args.read_stats,
            tasks,
            run_world,
            args.star_cruise,
            args.campaign,
            args.auto_draw,
            args.auto_upgrade,
        ])
        if needs_game and not is_game_running(args.serial):
            first_is_startup = bool(tasks and tasks[0] in ("StartUp", "启动游戏")) or (args.campaign and not args.campaign_skip_daily)
            if not first_is_startup:
                print("[AVD] Game not running -> running StartUp first...", flush=True)
                cmd_run_tasks(args.serial, ["StartUp"], [], allow_spend=False, continue_on_error=True, task_timeout=150)

        if args.screenshot:
            return cmd_screenshot(args.serial, args.screenshot)
        if args.check_maa:
            return cmd_check_maa(args.serial)
        if args.read_stats:
            return cmd_read_stats(args.serial, args.go_home)

        draw_targets = [t.strip() for t in args.draw_targets.split(",") if t.strip()]
        upgrade_targets = [t.strip() for t in args.upgrade_targets.split(",") if t.strip()]

        if not args.campaign:
            if args.auto_draw:
                _run_auto_draw(args.serial, targets=draw_targets)
            if args.auto_upgrade:
                _run_auto_upgrade(args.serial, targets=upgrade_targets)
            if not tasks and not run_world and not args.star_cruise:
                return 0

        from local_vlm_rescue import load_vlm_rescue_config

        vlm_cfg = load_vlm_rescue_config(
            enabled=bool(args.local_vlm_rescue),
            base_url=args.local_vlm_url,
            model=args.local_vlm_model,
            coord_mode=args.local_vlm_coord_mode,
            wake_cmd=args.local_vlm_wake_cmd,
        )

        t_all = time.monotonic()
        if args.campaign:
            camp_before: dict[str, Any] = {}
            camp_after: dict[str, Any] = {}
            total_maps_completed = 0
            waves_run = 0
            stagnant_waves = 0
            seen_campaign_coords: set[tuple[str, int, int]] = set()
            final_stop_reason = "completed"
            if not args.campaign_skip_daily:
                daily_entries = profile.get("presets", {}).get("safe_daily", SAFE_DAILY_PRESET)
                d_rc, d_res, b_s, a_s = cmd_run_tasks(
                    args.serial,
                    daily_entries,
                    args.opt,
                    args.allow_spend,
                    allow_decompose_orange=args.allow_decompose_orange,
                    continue_on_error=True,
                    task_timeout=args.timeout,
                )
                camp_before = b_s or camp_before
                camp_after = a_s or camp_after
                append_run_log({
                    "mode": "campaign_daily",
                    "tasks": d_res,
                    "before_stats": b_s,
                    "after_stats": a_s,
                    "duration_sec": round(time.monotonic() - t_all, 1),
                })
                if d_rc != 0:
                    print(f"[Campaign] safe-daily finished with non-zero rc={d_rc}; continuing pipeline", flush=True)

            if not args.campaign_skip_draw:
                dstats, _ = _run_auto_draw(args.serial, targets=draw_targets)
                camp_before = camp_before or dstats.before_stats
                camp_after = dstats.after_stats or camp_after
                if dstats.diamond_abort:
                    print("[Campaign] Aborted remaining campaign steps due to auto-draw diamond guard", flush=True)
                    return 2

            if not args.campaign_skip_prep:
                _, _, b_p, a_p = _run_zero_diamond_prep(args.serial, args.opt, args.timeout)
                camp_before = camp_before or b_p
                camp_after = a_p or camp_after

            if not args.campaign_skip_upgrade:
                ustats, _ = _run_auto_upgrade(args.serial, targets=upgrade_targets)
                camp_before = camp_before or ustats.before_stats
                camp_after = ustats.after_stats or camp_after

            known_stam = camp_after.get("stamina_val") if isinstance(camp_after, dict) else None
            if known_stam is not None and known_stam < min_stamina:
                final_stop_reason = f"stamina_below_floor_skip_world ({known_stam} < {min_stamina})"
                print(f"[Campaign] Skipping world waves: {final_stop_reason}", flush=True)
            else:
                wall_tags = ("combat_power_wall", "unlock_gate_wall", "min_stamina_reached")
                max_waves = max(1, args.campaign_waves)
                for wave_idx in range(1, max_waves + 1):
                    print(f"\n=== [Campaign] Wave {wave_idx}/{max_waves} ===", flush=True)
                    wstats, before_w, after_w = _run_single_world_wave(
                        args.serial,
                        world_steps=world_steps,
                        world_minutes=world_minutes,
                        min_stamina=min_stamina,
                        max_defeats=max_defeats,
                        max_no_progress=max_no_progress,
                        vlm_cfg=vlm_cfg,
                    )
                    waves_run += 1
                    if not camp_before:
                        camp_before = before_w
                    camp_after = after_w or camp_after
                    total_maps_completed += wstats.maps_completed
                    reason = wstats.stop_reason or ""
                    final_stop_reason = reason

                    if any(tag in reason for tag in wall_tags):
                        break

                    new_coords = set(wstats.coords_visited) - seen_campaign_coords
                    seen_campaign_coords.update(wstats.coords_visited)
                    prog_gained = bool(
                        wstats.end_progress
                        and wstats.start_progress
                        and wstats.end_progress[0] > wstats.start_progress[0]
                    )
                    is_stagnant = (
                        wstats.maps_completed == 0
                        and not prog_gained
                        and ("stagnant_no_progress" in reason or not new_coords)
                    )
                    stagnant_waves = stagnant_waves + 1 if is_stagnant else 0
                    if stagnant_waves >= 2:
                        final_stop_reason = f"stagnant_waves_x2 ({reason})"
                        break

            print(
                f"\n[CampaignSummary] waves={waves_run} total_maps_completed={total_maps_completed} "
                f"before={camp_before} after={camp_after} final_stop_reason={final_stop_reason}",
                flush=True,
            )
            return 0

        if tasks:
            rc, task_results, b_stats, a_stats = cmd_run_tasks(
                args.serial,
                tasks,
                args.opt,
                args.allow_spend,
                allow_decompose_orange=args.allow_decompose_orange,
                continue_on_error=args.continue_on_error,
                task_timeout=args.timeout,
            )
            append_run_log({
                "mode": args.preset or "tasks",
                "tasks": task_results,
                "before_stats": b_stats,
                "after_stats": a_stats,
                "duration_sec": round(time.monotonic() - t_all, 1),
            })
            if rc != 0 and not args.continue_on_error:
                return rc

        if args.star_cruise:
            from world_explorer import run_star_cruise

            t_sc = time.monotonic()
            with MaaSession(args.serial) as sess:
                before_sc = read_game_stats(sess, go_home_first=False)
                cstats = run_star_cruise(sess, enter_world_on_pause=run_world)
                after_sc = read_game_stats(sess, go_home_first=False)
            append_run_log({
                "mode": "star_cruise",
                "duration_sec": round(time.monotonic() - t_sc, 1),
                "before_stats": before_sc,
                "after_stats": after_sc,
                "star_cruise_summary": {
                    "stop_reason": cstats.stop_reason,
                    "clears": cstats.clears,
                    "story_logs_resolved": cstats.story_logs_resolved,
                    "gifts_claimed": cstats.gifts_claimed,
                    "quests_claimed": cstats.quests_claimed,
                    "milestones_seen": cstats.milestones_seen,
                    "entered_world": cstats.entered_world,
                },
            })

        if run_world:
            _run_single_world_wave(
                args.serial,
                world_steps=world_steps,
                world_minutes=world_minutes,
                min_stamina=min_stamina,
                max_defeats=max_defeats,
                max_no_progress=max_no_progress,
                vlm_cfg=vlm_cfg,
            )
        return rc
    finally:
        if should_stop_avd:
            ok_stop, stop_msg = stop_avd_graceful(args.serial, timeout_sec=avd_cfg.shutdown_timeout_sec)
            print(f"[AVD] {stop_msg}", flush=True)
            if not ok_stop:
                print(f"[AVD] Warning: {stop_msg}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
