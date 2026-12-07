#!/usr/bin/env python3
"""AVD Quick Boot lifecycle helpers (on-demand start & graceful snapshot shutdown)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_PROFILE_PATH = ROOT / "config" / "profile.json"
DEFAULT_START_SCRIPT = ROOT / "start_avd.sh"
DEFAULT_STOP_SCRIPT = ROOT / "stop_avd.sh"
APP_PACKAGE = "com.leiting.zjcs"


@dataclass
class AvdConfig:
    avd_name: str = "zjcs-720p-api35"
    serial: str = "emulator-5554"
    auto_start: bool = True
    auto_stop_after_batch: bool = True
    shutdown_timeout_sec: int = 30


def _serial_to_port(serial: str) -> str:
    m = re.search(r"emulator-(\d+)", str(serial))
    return m.group(1) if m else "5554"


def load_avd_config(
    profile_path: Path | None = None,
    *,
    serial: str | None = None,
) -> AvdConfig:
    """Load AVD lifecycle settings from profile.json and optional profile.local.json."""
    cfg = AvdConfig()
    p = profile_path or DEFAULT_PROFILE_PATH
    for path in (p, p.with_name("profile.local.json")):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        dev = data.get("device")
        if isinstance(dev, dict):
            if dev.get("avd_name"):
                cfg.avd_name = str(dev["avd_name"]).strip()
            if dev.get("serial"):
                cfg.serial = str(dev["serial"]).strip()
        avd = data.get("avd")
        if isinstance(avd, dict):
            if avd.get("auto_start") is not None:
                cfg.auto_start = bool(avd["auto_start"])
            if avd.get("auto_stop_after_batch") is not None:
                cfg.auto_stop_after_batch = bool(avd["auto_stop_after_batch"])
            if avd.get("shutdown_timeout_sec") is not None:
                cfg.shutdown_timeout_sec = max(5, int(avd["shutdown_timeout_sec"]))
    if serial:
        cfg.serial = serial.strip()
    return cfg


def is_avd_online(serial: str) -> bool:
    """Return True if ADB sees the target emulator serial in device state."""
    res = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=8)
    if res.returncode != 0:
        return False
    return any(line.startswith(f"{serial}\tdevice") for line in res.stdout.splitlines())


def is_game_running(serial: str, package: str = APP_PACKAGE) -> bool:
    """Return True if the game process currently has a PID on the AVD."""
    res = subprocess.run(
        ["adb", "-s", serial, "shell", "pidof", package],
        capture_output=True,
        text=True,
        timeout=8,
    )
    return res.returncode == 0 and bool(res.stdout.strip())


def ensure_avd_ready(
    cfg: AvdConfig,
    *,
    auto_start: bool | None = None,
    start_script: Path | None = None,
) -> tuple[bool, bool, str]:
    """Ensure the AVD is online, booting it via Quick Boot if offline and permitted.

    Returns (ready, started_now, message).
    """
    if is_avd_online(cfg.serial):
        return True, False, f"{cfg.serial} already online"

    allow = cfg.auto_start if auto_start is None else auto_start
    if not allow:
        return False, False, f"{cfg.serial} offline and auto_start disabled"

    script = start_script or DEFAULT_START_SCRIPT
    if not script.exists():
        return False, False, f"start script missing: {script}"

    port = _serial_to_port(cfg.serial)
    t0 = time.monotonic()
    print(f"[AVD] {cfg.serial} offline -> starting {cfg.avd_name} via {script.name}...", flush=True)
    res = subprocess.run(
        ["zsh", str(script), cfg.avd_name, port],
        cwd=str(script.parent),
        capture_output=True,
        text=True,
        timeout=150,
    )
    elapsed = time.monotonic() - t0
    if res.returncode != 0:
        err = (res.stderr or res.stdout or f"rc={res.returncode}").strip()[:240]
        return False, False, f"start_avd failed ({elapsed:.1f}s): {err}"
    if not is_avd_online(cfg.serial):
        return False, False, f"{cfg.serial} still offline after start_avd.sh"
    return True, True, f"{cfg.serial} ready in {elapsed:.1f}s"


def stop_avd_graceful(
    serial: str,
    *,
    timeout_sec: int = 30,
    stop_script: Path | None = None,
) -> tuple[bool, str]:
    """Gracefully stop the AVD via stop_avd.sh (`adb emu kill` + Quick Boot snapshot)."""
    port = _serial_to_port(serial)
    script = stop_script or DEFAULT_STOP_SCRIPT
    t0 = time.monotonic()
    if script.exists():
        res = subprocess.run(
            ["zsh", str(script), port, str(max(5, int(timeout_sec)))],
            cwd=str(script.parent),
            capture_output=True,
            text=True,
            timeout=max(15, int(timeout_sec) + 15),
        )
        elapsed = time.monotonic() - t0
        combined = "\n".join(p.strip() for p in (res.stderr, res.stdout) if p and p.strip())
        msg = combined.splitlines()[-1:] or [""]
        if res.returncode == 0:
            return True, f"stopped in {elapsed:.1f}s ({msg[0]})"
        return False, f"stop_avd.sh failed rc={res.returncode}: {msg[0]}"

    if not is_avd_online(serial):
        return True, f"{serial} already stopped"
    subprocess.run(["adb", "-s", serial, "emu", "kill"], capture_output=True, text=True, timeout=15)
    deadline = time.monotonic() + max(5, int(timeout_sec))
    while time.monotonic() < deadline:
        if not is_avd_online(serial):
            return True, f"stopped via adb emu kill in {time.monotonic() - t0:.1f}s"
        time.sleep(1.0)
    return False, f"timeout waiting for {serial} shutdown"


def resolve_avd_auto_stop(
    *,
    is_batch: bool,
    keep_avd: bool,
    stop_avd: bool,
    cfg: AvdConfig,
) -> bool:
    """Resolve whether AVD should be gracefully stopped after the current command."""
    if keep_avd:
        return False
    if stop_avd:
        return True
    return bool(is_batch and cfg.auto_stop_after_batch)
