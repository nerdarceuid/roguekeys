"""Validation tests for config schema, key mappings, and core state logic."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from evdev import ecodes

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
for path in (str(PROJECT_ROOT), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import config  # noqa: E402
from macro_daemon.macros import DEFAULT_MACROS, MacroRunner  # noqa: E402
from macro_daemon.remapper import Remapper  # noqa: E402
from macro_daemon.window import WindowWatcher  # noqa: E402


class TestConfigSchema(unittest.TestCase):
    """Validate config.py constants, key codes, and intervals."""

    def test_virtual_device_name_non_empty(self) -> None:
        self.assertIsInstance(config.VIRTUAL_DEVICE_NAME, str)
        self.assertTrue(len(config.VIRTUAL_DEVICE_NAME.strip()) > 0)

    def test_window_keywords_and_poll_interval(self) -> None:
        self.assertGreater(len(config.TARGET_WINDOW_KEYWORDS), 0)
        self.assertIn("sober", config.TARGET_WINDOW_KEYWORDS)
        self.assertIn("roblox", config.TARGET_WINDOW_KEYWORDS)
        self.assertGreater(config.WINDOW_POLL_INTERVAL_SEC, 0.0)

    def test_autoclicker_config_valid(self) -> None:
        self.assertGreater(config.AUTOCLICKER.cps, 0.0)
        self.assertIn(ecodes.BTN_EXTRA, config.AUTOCLICKER.toggle_keys)
        self.assertIn(ecodes.BTN_MIDDLE, config.AUTOCLICKER.toggle_keys)
        self.assertEqual(config.AUTOCLICKER.trigger_key, ecodes.BTN_LEFT)

    def test_remapper_key_codes_valid(self) -> None:
        self.assertEqual(config.REMAPPER.suspend_key, ecodes.KEY_F3)
        expected_placeholders = {
            ecodes.KEY_T,
            ecodes.KEY_E,
            ecodes.KEY_C,
            ecodes.KEY_N,
            ecodes.KEY_Z,
        }
        self.assertTrue(expected_placeholders.issubset(config.REMAPPER.key_remaps.keys()))
        for src, dst in config.REMAPPER.key_remaps.items():
            self.assertIsInstance(src, int)
            self.assertIsInstance(dst, int)
            self.assertIn(src, ecodes.KEY)
            self.assertIn(dst, ecodes.KEY)

    def test_macro_triggers_registered(self) -> None:
        self.assertIn(ecodes.KEY_R, config.REMAPPER.macro_triggers)
        self.assertIn(ecodes.KEY_X, config.REMAPPER.macro_triggers)
        for trigger in config.REMAPPER.macro_triggers:
            self.assertIn(trigger, DEFAULT_MACROS)


class TestWindowAndRemapperLogic(unittest.TestCase):
    """Verify WindowWatcher matching and Remapper suspend/chat state transitions."""

    def test_window_title_matching(self) -> None:
        watcher = WindowWatcher(config.TARGET_WINDOW_KEYWORDS)
        self.assertTrue(watcher.matches_title("Sober"))
        self.assertTrue(watcher.matches_title("Roblox - Sober"))
        self.assertFalse(watcher.matches_title("Mozilla Firefox"))

    def test_f3_suspend_and_chat_pause(self) -> None:
        uinput = MagicMock()
        watcher = WindowWatcher(config.TARGET_WINDOW_KEYWORDS)
        watcher._is_target = True  # noqa: SLF001
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            window_watcher=watcher,
            macro_runner=runner,
            pressed_keys=pressed,
            suspend_key=config.REMAPPER.suspend_key,
            chat_open_keys=config.REMAPPER.chat_open_keys,
            chat_close_keys=config.REMAPPER.chat_close_keys,
            key_remaps={ecodes.KEY_T: ecodes.KEY_Y},
            macro_triggers=config.REMAPPER.macro_triggers,
        )

        # Open chat with '/'
        remapper.handle_event(MagicMock(type=ecodes.EV_KEY, code=ecodes.KEY_SLASH, value=1))
        self.assertTrue(remapper.in_chat)

        # Close chat with Esc
        remapper.handle_event(MagicMock(type=ecodes.EV_KEY, code=ecodes.KEY_ESC, value=1))
        self.assertFalse(remapper.in_chat)

        # Toggle suspend with F3
        remapper.handle_event(MagicMock(type=ecodes.EV_KEY, code=ecodes.KEY_F3, value=1))
        self.assertTrue(remapper.suspended)
        remapper.handle_event(MagicMock(type=ecodes.EV_KEY, code=ecodes.KEY_F3, value=1))
        self.assertFalse(remapper.suspended)


if __name__ == "__main__":
    unittest.main()
