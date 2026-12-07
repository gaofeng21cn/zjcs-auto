import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from avd_lifecycle import (
    AvdConfig,
    ensure_avd_ready,
    load_avd_config,
    resolve_avd_auto_stop,
    stop_avd_graceful,
)


class TestAvdLifecycle(unittest.TestCase):
    def test_load_avd_config_merges_profile_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "profile.json").write_text(
                json.dumps(
                    {
                        "device": {"serial": "emulator-5554", "avd_name": "zjcs-720p-api35"},
                        "avd": {"auto_start": True, "auto_stop_after_batch": True, "shutdown_timeout_sec": 25},
                    }
                ),
                encoding="utf-8",
            )
            (root / "profile.local.json").write_text(
                json.dumps({"avd": {"auto_stop_after_batch": False, "shutdown_timeout_sec": 45}}),
                encoding="utf-8",
            )
            cfg = load_avd_config(root / "profile.json", serial="emulator-5556")
            self.assertEqual(cfg.serial, "emulator-5556")
            self.assertEqual(cfg.avd_name, "zjcs-720p-api35")
            self.assertTrue(cfg.auto_start)
            self.assertFalse(cfg.auto_stop_after_batch)
            self.assertEqual(cfg.shutdown_timeout_sec, 45)

    def test_ensure_avd_ready_reuses_online_avd(self) -> None:
        cfg = AvdConfig()
        with (
            mock.patch("avd_lifecycle.is_avd_online", return_value=True),
            mock.patch("avd_lifecycle.subprocess.run") as m_run,
        ):
            ready, started, msg = ensure_avd_ready(cfg)
        self.assertTrue(ready)
        self.assertFalse(started)
        self.assertIn("already online", msg)
        m_run.assert_not_called()

    def test_ensure_avd_ready_boots_offline_avd_when_enabled(self) -> None:
        cfg = AvdConfig(auto_start=True)
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "start_avd.sh"
            script.write_text("#!/usr/bin/env zsh\n", encoding="utf-8")
            with (
                mock.patch("avd_lifecycle.is_avd_online", side_effect=[False, True]),
                mock.patch("avd_lifecycle.subprocess.run") as m_run,
            ):
                m_run.return_value = mock.Mock(returncode=0, stdout="booted", stderr="")
                ready, started, msg = ensure_avd_ready(cfg, start_script=script)
        self.assertTrue(ready)
        self.assertTrue(started)
        self.assertIn("ready in", msg)
        m_run.assert_called_once()

    def test_ensure_avd_ready_respects_disabled_auto_start(self) -> None:
        cfg = AvdConfig(auto_start=True)
        with (
            mock.patch("avd_lifecycle.is_avd_online", return_value=False),
            mock.patch("avd_lifecycle.subprocess.run") as m_run,
        ):
            ready, started, msg = ensure_avd_ready(cfg, auto_start=False)
        self.assertFalse(ready)
        self.assertFalse(started)
        self.assertIn("disabled", msg)
        m_run.assert_not_called()

    def test_stop_avd_graceful_invokes_stop_script_and_handles_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "stop_avd.sh"
            script.write_text("#!/usr/bin/env zsh\n", encoding="utf-8")
            with mock.patch("avd_lifecycle.subprocess.run") as m_run:
                m_run.return_value = mock.Mock(returncode=0, stdout="emulator-5554 stopped cleanly.", stderr="")
                ok, msg = stop_avd_graceful("emulator-5554", timeout_sec=20, stop_script=script)
            self.assertTrue(ok)
            self.assertIn("stopped cleanly", msg)

            with mock.patch("avd_lifecycle.subprocess.run") as m_run:
                m_run.return_value = mock.Mock(returncode=1, stdout="", stderr="timeout")
                ok2, msg2 = stop_avd_graceful("emulator-5554", timeout_sec=20, stop_script=script)
            self.assertFalse(ok2)
            self.assertIn("failed", msg2)

    def test_resolve_avd_auto_stop_matrix(self) -> None:
        cfg = AvdConfig(auto_stop_after_batch=True)
        self.assertTrue(resolve_avd_auto_stop(is_batch=True, keep_avd=False, stop_avd=False, cfg=cfg))
        self.assertFalse(resolve_avd_auto_stop(is_batch=False, keep_avd=False, stop_avd=False, cfg=cfg))
        self.assertFalse(resolve_avd_auto_stop(is_batch=True, keep_avd=True, stop_avd=True, cfg=cfg))
        self.assertTrue(resolve_avd_auto_stop(is_batch=False, keep_avd=False, stop_avd=True, cfg=cfg))

        cfg_no_auto = AvdConfig(auto_stop_after_batch=False)
        self.assertFalse(resolve_avd_auto_stop(is_batch=True, keep_avd=False, stop_avd=False, cfg=cfg_no_auto))
        self.assertTrue(resolve_avd_auto_stop(is_batch=True, keep_avd=False, stop_avd=True, cfg=cfg_no_auto))


if __name__ == "__main__":
    unittest.main()
