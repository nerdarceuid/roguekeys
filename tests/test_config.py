"""Validation and unit tests for keys, profiles, grabbing, remapper, and autoclicker."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from evdev import ecodes

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
for path in (str(PROJECT_ROOT), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import config  # noqa: E402
from macro_daemon.autoclicker import Autoclicker, LoggingNotifier  # noqa: E402
from macro_daemon.desktop import (  # noqa: E402
    discover_config_presets,
    install_desktop_entry,
    resolve_config_path,
)
from macro_daemon.gui import run_gui  # noqa: E402
from macro_daemon.main import DaemonController, load_config_from_path  # noqa: E402
from macro_daemon.devices import (  # noqa: E402
    build_virtual_capabilities,
    grab_devices,
    release_all_keys,
)
from macro_daemon.keys import (  # noqa: E402
    VALID_EV_KEYS,
    KeyChord,
    is_valid_ev_key,
    resolve_chord,
    resolve_key,
)
from macro_daemon.macros import (  # noqa: E402
    DEFAULT_MACROS,
    MacroRunner,
    ResolvedMacroSequence,
    click,
    hold,
    rand_sleep,
    repeat,
    resolve_macro_sequence,
    sleep,
    tap,
)
from macro_daemon.profiles import (  # noqa: E402
    AutoclickerRule,
    OverlayConfig,
    ProfileConfig,
    WindowMatcher,
    compute_overlay_position,
    resolve_profile,
    validate_and_resolve_profiles,
    validate_overlay_config,
)
from macro_daemon.remapper import Remapper  # noqa: E402
from macro_daemon.window import WindowWatcher  # noqa: E402


def _ev(code: int, value: int, event_type: int = ecodes.EV_KEY) -> MagicMock:
    return MagicMock(type=event_type, code=code, value=value)


class TestKeyResolution(unittest.TestCase):
    """Validate ergonomic key parsing and rejection of bad keys."""

    def test_aliases_and_ecodes(self) -> None:
        self.assertEqual(resolve_key("capslock"), ecodes.KEY_CAPSLOCK)
        self.assertEqual(resolve_key("ESC"), ecodes.KEY_ESC)
        self.assertEqual(resolve_key("xbutton2"), ecodes.BTN_EXTRA)
        self.assertEqual(resolve_key("mbutton"), ecodes.BTN_MIDDLE)
        self.assertEqual(resolve_key("lbutton"), ecodes.BTN_LEFT)
        self.assertEqual(resolve_key("KEY_F3"), ecodes.KEY_F3)
        self.assertEqual(resolve_key(ecodes.KEY_A), ecodes.KEY_A)

    def test_invalid_keys_rejected(self) -> None:
        for bad in ("", "not_a_real_key", True, False, 0, ecodes.KEY_MAX, -1):
            with self.assertRaises(ValueError):
                resolve_key(bad)  # type: ignore[arg-type]

    def test_valid_ev_keys_excludes_sentinels(self) -> None:
        self.assertFalse(is_valid_ev_key(ecodes.KEY_RESERVED))
        self.assertFalse(is_valid_ev_key(ecodes.KEY_MAX))
        self.assertIn(ecodes.KEY_A, VALID_EV_KEYS)
        self.assertIn(ecodes.BTN_LEFT, VALID_EV_KEYS)

    def test_resolve_chord_valid_and_invalid(self) -> None:
        c1 = resolve_chord("ctrl+alt+k")
        self.assertEqual(c1.modifiers, frozenset({"ctrl", "alt"}))
        self.assertEqual(c1.key, ecodes.KEY_K)

        c2 = resolve_chord("Shift+Super+Space")
        self.assertEqual(c2.modifiers, frozenset({"shift", "super"}))
        self.assertEqual(c2.key, ecodes.KEY_SPACE)

        c3 = resolve_chord("lctrl+c")
        self.assertEqual(c3.modifiers, frozenset({"lctrl"}))
        self.assertEqual(c3.key, ecodes.KEY_C)

        c4 = resolve_chord("f3")
        self.assertEqual(c4, KeyChord(frozenset(), ecodes.KEY_F3))

        for bad in ("ctrl+", "+k", "ctrl++k", "ctrl+lctrl+k", "unknown+k", "ctrl+shift"):
            with self.assertRaises(ValueError):
                resolve_chord(bad)


class TestConfigAndProfiles(unittest.TestCase):
    """Validate config.py schema and profile validation rules."""

    def test_default_config_validates(self) -> None:
        self.assertGreater(config.WINDOW_POLL_INTERVAL_SEC, 0.0)
        resolve_key(config.SUSPEND_KEY)
        global_profile, window_profiles = validate_and_resolve_profiles(
            config.GLOBAL_PROFILE,
            config.WINDOW_PROFILES,
        )
        self.assertTrue(global_profile.is_global)
        self.assertGreaterEqual(len(window_profiles), 1)
        for profile in (global_profile, *window_profiles):
            for macro_binding in profile.macro_bindings.values():
                if isinstance(macro_binding, str):
                    self.assertIn(macro_binding, DEFAULT_MACROS)
                else:
                    self.assertIsInstance(macro_binding, ResolvedMacroSequence)

    def test_window_profile_requires_matcher(self) -> None:
        with self.assertRaises(ValueError):
            resolve_profile(ProfileConfig(name="empty-matcher"), is_global=False)

    def test_invalid_regex_rejected(self) -> None:
        bad = ProfileConfig(
            name="bad-regex",
            matcher=WindowMatcher(title_regex="[unclosed"),
        )
        with self.assertRaises(ValueError):
            resolve_profile(bad, is_global=False)

    def test_invalid_cps_rejected(self) -> None:
        bad = ProfileConfig(
            name="bad-cps",
            autoclicker=AutoclickerRule(enabled=True, cps=0),
        )
        with self.assertRaises(ValueError):
            resolve_profile(bad, is_global=True)

    def test_duplicate_profile_names_rejected(self) -> None:
        global_p = ProfileConfig(name="shared")
        win_p = ProfileConfig(name="shared", matcher=WindowMatcher(title_substrings=("firefox",)))
        with self.assertRaises(ValueError):
            validate_and_resolve_profiles(global_p, (win_p,))


class TestWindowAndRemapper(unittest.TestCase):
    """Verify profile switching, grab pass-through, and stuck-key prevention."""

    def _make_profiles(self):
        global_p = resolve_profile(
            ProfileConfig(name="global", key_remaps={"capslock": "esc"}),
            is_global=True,
        )
        editor_p = resolve_profile(
            ProfileConfig(
                name="editor",
                matcher=WindowMatcher(title_regex=r"neovim|vscode", class_substrings=("code",)),
                key_remaps={"t": "y"},
                suppressed_keys=("f9",),
                macro_bindings={"r": "macro_r"},
                pause_open_keys=("slash", "enter"),
                pause_close_keys=("enter", "esc"),
            ),
            is_global=False,
        )
        return global_p, editor_p

    def test_window_watcher_profile_switching(self) -> None:
        global_p, editor_p = self._make_profiles()
        changes: list[str] = []
        watcher = WindowWatcher(
            global_profile=global_p,
            window_profiles=(editor_p,),
            on_profile_change=lambda p: changes.append(p.name),
        )
        self.assertEqual(watcher.active_profile.name, "global")

        watcher.update_window_state("main.py - VSCode", "Code")
        self.assertEqual(watcher.active_profile.name, "editor")
        self.assertTrue(watcher.has_window_match)

        watcher.update_window_state("Mozilla Firefox", "firefox")
        self.assertEqual(watcher.active_profile.name, "global")
        self.assertEqual(changes, ["editor", "global"])

    def test_remap_repeat_and_release_across_suspend(self) -> None:
        global_p, editor_p = self._make_profiles()
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=editor_p,
            macro_runner=runner,
            pressed_keys=pressed,
            suspend_chord=KeyChord(frozenset(), ecodes.KEY_F3),
            grab_enabled=True,
        )

        # Press T -> emits Y down
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_T, 1)))
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_Y, 1)
        self.assertIn(ecodes.KEY_Y, pressed)

        # Repeat T -> emits Y repeat
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_T, 2)))
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_Y, 2)

        # Suspend with F3 and switch profile while T is still held!
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F3, 1)))
        self.assertTrue(remapper.suspended)
        remapper.set_profile(global_p)

        # Releasing T MUST still release Y (no stuck key)!
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_T, 0)))
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_Y, 0)
        self.assertNotIn(ecodes.KEY_Y, pressed)

    def test_pause_keys_pass_through_when_grabbing(self) -> None:
        _, editor_p = self._make_profiles()
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=editor_p,
            macro_runner=runner,
            pressed_keys=pressed,
            grab_enabled=True,
        )

        # Open chat with '/' — must pause AND forward '/' to the app
        consumed = remapper.handle_event(_ev(ecodes.KEY_SLASH, 1))
        self.assertFalse(consumed)
        self.assertTrue(remapper.in_pause)
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_SLASH, 1)

        # While paused, T passes through un-remapped
        remapper.handle_event(_ev(ecodes.KEY_T, 1))
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_T, 1)

        # Close chat with Esc — must resume AND forward Esc
        consumed = remapper.handle_event(_ev(ecodes.KEY_ESC, 1))
        self.assertFalse(consumed)
        self.assertFalse(remapper.in_pause)
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_ESC, 1)

    def test_no_grab_does_not_duplicate_unmapped_keys(self) -> None:
        _, editor_p = self._make_profiles()
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=editor_p,
            macro_runner=runner,
            pressed_keys=pressed,
            grab_enabled=False,
        )

        self.assertFalse(remapper.handle_event(_ev(ecodes.KEY_A, 1)))
        uinput.write.assert_not_called()

    def test_suppressed_key_swallows_press_and_release(self) -> None:
        _, editor_p = self._make_profiles()
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=editor_p,
            macro_runner=runner,
            pressed_keys=pressed,
            grab_enabled=True,
        )

        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F9, 1)))
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F9, 2)))
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F9, 0)))
        uinput.write.assert_not_called()


class TestRemapperChords(unittest.TestCase):
    """Verify modifier tracking, chord remaps, specificity, and clean restore."""

    def test_chord_to_single_key_masks_and_restores_held_modifier(self) -> None:
        profile = resolve_profile(
            ProfileConfig(name="nav", key_remaps={"ctrl+h": "left"}),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=profile,
            macro_runner=runner,
            pressed_keys=pressed,
            grab_enabled=True,
        )

        # Hold LeftCtrl -> passes through
        self.assertFalse(remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 1)))
        self.assertIn(ecodes.KEY_LEFTCTRL, pressed)

        # Press H -> masks LeftCtrl (0) and emits KEY_LEFT (1)
        uinput.write.reset_mock()
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_H, 1)))
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 0), calls)
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFT, 1), calls)
        self.assertNotIn(ecodes.KEY_LEFTCTRL, pressed)
        self.assertIn(ecodes.KEY_LEFT, pressed)

        # Release H while LeftCtrl is STILL physically held -> restores LeftCtrl (1)
        uinput.write.reset_mock()
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_H, 0)))
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFT, 0), calls)
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 1), calls)
        self.assertIn(ecodes.KEY_LEFTCTRL, pressed)
        self.assertNotIn(ecodes.KEY_LEFT, pressed)

    def test_chord_does_not_restore_modifier_already_released(self) -> None:
        profile = resolve_profile(
            ProfileConfig(name="nav", key_remaps={"ctrl+h": "left"}),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=profile,
            macro_runner=runner,
            pressed_keys=pressed,
            grab_enabled=True,
        )

        remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 1))
        remapper.handle_event(_ev(ecodes.KEY_H, 1))

        # User releases Ctrl BEFORE releasing H
        remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 0))
        uinput.write.reset_mock()

        remapper.handle_event(_ev(ecodes.KEY_H, 0))
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFT, 0), calls)
        self.assertNotIn((ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 1), calls)
        self.assertNotIn(ecodes.KEY_LEFTCTRL, pressed)

    def test_single_key_to_chord_and_specificity_precedence(self) -> None:
        profile = resolve_profile(
            ProfileConfig(
                name="combos",
                key_remaps={
                    "f8": "ctrl+c",
                    "ctrl+k": "up",
                    "ctrl+shift+k": "down",
                },
                suppressed_keys=("alt+f4",),
            ),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        remapper = Remapper(
            uinput=uinput,
            profile=profile,
            macro_runner=runner,
            pressed_keys=pressed,
            grab_enabled=True,
        )

        # F8 -> emits Ctrl+C, then releases both
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F8, 1)))
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 1), calls)
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_C, 1), calls)
        uinput.write.reset_mock()
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F8, 0)))
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_C, 0), calls)
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 0), calls)

        # Ctrl+Shift+K matches ctrl+shift+k (down), NOT ctrl+k (up)
        remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 1))
        remapper.handle_event(_ev(ecodes.KEY_LEFTSHIFT, 1))
        uinput.write.reset_mock()
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_K, 1)))
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_DOWN, 1), calls)
        self.assertNotIn((ecodes.EV_KEY, ecodes.KEY_UP, 1), calls)
        remapper.handle_event(_ev(ecodes.KEY_K, 0))
        remapper.handle_event(_ev(ecodes.KEY_LEFTSHIFT, 0))
        remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 0))

        # Alt+F4 is suppressed; plain F4 passes through
        remapper.handle_event(_ev(ecodes.KEY_LEFTALT, 1))
        uinput.write.reset_mock()
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F4, 1)))
        uinput.write.assert_not_called()
        remapper.handle_event(_ev(ecodes.KEY_F4, 0))
        remapper.handle_event(_ev(ecodes.KEY_LEFTALT, 0))

        uinput.write.reset_mock()
        self.assertFalse(remapper.handle_event(_ev(ecodes.KEY_F4, 1)))
        uinput.write.assert_called_with(ecodes.EV_KEY, ecodes.KEY_F4, 1)

    def test_chord_macro_and_chord_suspend_hotkey(self) -> None:
        profile = resolve_profile(
            ProfileConfig(name="macros", macro_bindings={"ctrl+alt+r": "macro_r"}),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MagicMock()
        remapper = Remapper(
            uinput=uinput,
            profile=profile,
            macro_runner=runner,
            pressed_keys=pressed,
            suspend_chord=resolve_chord("ctrl+alt+f3"),
            grab_enabled=True,
        )

        # Ctrl+Alt+R triggers macro_r and releases active modifiers
        remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 1))
        remapper.handle_event(_ev(ecodes.KEY_LEFTALT, 1))
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_R, 1)))
        runner.trigger.assert_called_once_with("macro_r", binding_key="macros:19:['alt', 'ctrl']")
        self.assertNotIn(ecodes.KEY_LEFTCTRL, pressed)
        self.assertNotIn(ecodes.KEY_LEFTALT, pressed)
        remapper.handle_event(_ev(ecodes.KEY_R, 0))

        # Ctrl+Alt+F3 toggles suspend
        self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F3, 1)))
        self.assertTrue(remapper.suspended)
        remapper.handle_event(_ev(ecodes.KEY_F3, 0))
        remapper.handle_event(_ev(ecodes.KEY_LEFTALT, 0))
        remapper.handle_event(_ev(ecodes.KEY_LEFTCTRL, 0))


class TestDevicesSafety(unittest.TestCase):
    """Verify grab rollback, capability sanitization, and safe key release."""

    def test_build_virtual_capabilities_excludes_invalid_codes(self) -> None:
        fake_dev = MagicMock()
        fake_dev.capabilities.return_value = {
            ecodes.EV_KEY: [ecodes.KEY_RESERVED, ecodes.KEY_A, ecodes.KEY_MAX],
            ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y],
        }
        caps = build_virtual_capabilities([fake_dev], extra_key_codes=[ecodes.KEY_ESC, ecodes.KEY_MAX])
        self.assertIn(ecodes.KEY_A, caps[ecodes.EV_KEY])
        self.assertIn(ecodes.KEY_ESC, caps[ecodes.EV_KEY])
        self.assertNotIn(ecodes.KEY_RESERVED, caps[ecodes.EV_KEY])
        self.assertNotIn(ecodes.KEY_MAX, caps[ecodes.EV_KEY])

    def test_grab_devices_rolls_back_on_error(self) -> None:
        dev1 = MagicMock(path="/dev/input/event1", name="kb1")
        dev2 = MagicMock(path="/dev/input/event2", name="kb2")
        dev2.grab.side_effect = OSError("busy")

        with self.assertRaises(OSError):
            grab_devices([dev1, dev2])

        dev1.grab.assert_called_once()
        dev1.ungrab.assert_called_once()

    def test_release_all_keys_handles_oserror(self) -> None:
        uinput = MagicMock()
        uinput.write.side_effect = OSError("device closed")
        pressed = {ecodes.KEY_A, ecodes.KEY_B}

        release_all_keys(uinput, pressed)
        self.assertEqual(len(pressed), 0)


class TestAutoclickerAsync(unittest.IsolatedAsyncioTestCase):
    """Verify autoclicker rapid-click loop, cancellation release, and rule switching."""

    async def test_toggle_click_and_clean_release(self) -> None:
        profile = resolve_profile(
            ProfileConfig(
                name="click",
                autoclicker=AutoclickerRule(
                    enabled=True,
                    toggle_keys=("mbutton",),
                    trigger_key="lbutton",
                    cps=50.0,
                    notify=False,
                    consume_toggle=True,
                ),
            ),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        clicker = Autoclicker(uinput=uinput, rule=profile.autoclicker, pressed_keys=pressed)

        # Toggle ON (consumed because consume_toggle=True)
        self.assertTrue(clicker.handle_event(_ev(ecodes.BTN_MIDDLE, 1)))
        self.assertTrue(clicker.handle_event(_ev(ecodes.BTN_MIDDLE, 0)))
        self.assertTrue(clicker.enabled)

        # Hold left button -> consumed while rapid-clicking
        self.assertTrue(clicker.handle_event(_ev(ecodes.BTN_LEFT, 1)))
        await asyncio.sleep(0.05)

        # Release left button -> cleanly cancels and leaves BTN_LEFT not pressed
        self.assertTrue(clicker.handle_event(_ev(ecodes.BTN_LEFT, 0)))
        await asyncio.sleep(0.01)
        self.assertNotIn(ecodes.BTN_LEFT, pressed)
        self.assertTrue(any(call.args == (ecodes.EV_KEY, ecodes.BTN_LEFT, 1) for call in uinput.write.call_args_list))
        self.assertTrue(any(call.args == (ecodes.EV_KEY, ecodes.BTN_LEFT, 0) for call in uinput.write.call_args_list))

        await clicker.stop()

    async def test_rule_change_does_not_swallow_other_keys(self) -> None:
        profile = resolve_profile(
            ProfileConfig(name="click", autoclicker=AutoclickerRule(enabled=True, cps=20.0, notify=False)),
            is_global=True,
        )
        uinput = MagicMock()
        clicker = Autoclicker(uinput=uinput, rule=profile.autoclicker)
        clicker.handle_event(_ev(ecodes.BTN_MIDDLE, 1))
        self.assertTrue(clicker.handle_event(_ev(ecodes.BTN_LEFT, 1)))

        # Switch to a profile with no autoclicker while BTN_LEFT is still held
        clicker.set_rule(None)
        # Releasing an unrelated key (KEY_A) must NOT be swallowed
        self.assertFalse(clicker.handle_event(_ev(ecodes.KEY_A, 0)))
        # Releasing the originally suppressed BTN_LEFT MUST be swallowed
        self.assertTrue(clicker.handle_event(_ev(ecodes.BTN_LEFT, 0)))

        await clicker.stop()

    async def test_autoclicker_jitter_validation_and_click(self) -> None:
        with self.assertRaises(ValueError):
            resolve_profile(
                ProfileConfig(
                    name="bad-jitter",
                    autoclicker=AutoclickerRule(enabled=True, cps=10.0, cps_jitter=10.0),
                ),
                is_global=True,
            )

        profile = resolve_profile(
            ProfileConfig(
                name="jitter-click",
                autoclicker=AutoclickerRule(
                    enabled=True,
                    toggle_keys=("mbutton",),
                    trigger_key="lbutton",
                    cps=50.0,
                    cps_jitter=10.0,
                    notify=False,
                ),
            ),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        clicker = Autoclicker(uinput=uinput, rule=profile.autoclicker, pressed_keys=pressed)
        clicker.handle_event(_ev(ecodes.BTN_MIDDLE, 1))
        clicker.handle_event(_ev(ecodes.BTN_LEFT, 1))
        await asyncio.sleep(0.05)
        clicker.handle_event(_ev(ecodes.BTN_LEFT, 0))
        await clicker.stop()
        self.assertNotIn(ecodes.BTN_LEFT, pressed)
        self.assertTrue(any(c.args == (ecodes.EV_KEY, ecodes.BTN_LEFT, 1) for c in uinput.write.call_args_list))

    async def test_hold_delay_behaves_like_single_click_when_released_early(self) -> None:
        profile = resolve_profile(
            ProfileConfig(
                name="hold-delay",
                autoclicker=AutoclickerRule(
                    enabled=True,
                    toggle_keys=("xbutton2",),
                    trigger_key="lbutton",
                    cps=40.0,
                    hold_delay_sec=0.2,
                    notify=False,
                ),
            ),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        clicker = Autoclicker(uinput=uinput, rule=profile.autoclicker, pressed_keys=pressed)
        clicker.handle_event(_ev(ecodes.BTN_EXTRA, 1))
        clicker.handle_event(_ev(ecodes.BTN_LEFT, 1))
        await asyncio.sleep(0.02)
        clicker.handle_event(_ev(ecodes.BTN_LEFT, 0))
        await clicker.stop()

        presses = [c.args for c in uinput.write.call_args_list if c.args == (ecodes.EV_KEY, ecodes.BTN_LEFT, 1)]
        releases = [c.args for c in uinput.write.call_args_list if c.args == (ecodes.EV_KEY, ecodes.BTN_LEFT, 0)]
        self.assertEqual(len(presses), 1)
        self.assertEqual(len(releases), 1)
        self.assertNotIn(ecodes.BTN_LEFT, pressed)


class TestMacroDSLAndRunner(unittest.IsolatedAsyncioTestCase):
    """Verify Phase 4 declarative macro DSL validation, execution, and cleanup."""

    def test_macro_dsl_validation(self) -> None:
        seq = resolve_macro_sequence(
            [
                tap("ctrl+c", hold_sec=0.01),
                sleep(0.01),
                click("lbutton", count=2, hold_sec=0.01, gap_sec=0.01),
                rand_sleep(0.01, 0.02),
                hold("w", 0.02),
                repeat(2, tap("space", hold_sec=0.01)),
            ]
        )
        codes = seq.referenced_key_codes()
        self.assertIn(ecodes.KEY_LEFTCTRL, codes)
        self.assertIn(ecodes.KEY_C, codes)
        self.assertIn(ecodes.BTN_LEFT, codes)
        self.assertIn(ecodes.KEY_W, codes)
        self.assertIn(ecodes.KEY_SPACE, codes)

        for bad_seq in (
            [],
            [tap("nonexistent_key")],
            [sleep(-0.1)],
            [rand_sleep(0.5, 0.2)],
            [click("lbutton", count=0)],
            [repeat(0, tap("a"))],
            [repeat(2)],
        ):
            with self.assertRaises(ValueError):
                resolve_macro_sequence(bad_seq)

    async def test_inline_macro_execution_and_overlap_guard(self) -> None:
        profile = resolve_profile(
            ProfileConfig(
                name="macros",
                macro_bindings={
                    "r": [
                        tap("a", hold_sec=0.005),
                        sleep(0.01),
                        click("lbutton", count=2, hold_sec=0.005, gap_sec=0.005),
                        rand_sleep(0.001, 0.005),
                        repeat(2, tap("b", hold_sec=0.005)),
                    ]
                },
            ),
            is_global=True,
        )
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
        seq = next(iter(profile.macro_bindings.values()))

        self.assertTrue(runner.trigger(seq, binding_key="macros:r"))
        # Immediate duplicate trigger is skipped while first is still running
        self.assertFalse(runner.trigger(seq, binding_key="macros:r"))

        await asyncio.sleep(0.08)
        calls = [c.args for c in uinput.write.call_args_list]
        self.assertEqual(calls.count((ecodes.EV_KEY, ecodes.KEY_A, 1)), 1)
        self.assertEqual(calls.count((ecodes.EV_KEY, ecodes.BTN_LEFT, 1)), 2)
        self.assertEqual(calls.count((ecodes.EV_KEY, ecodes.KEY_B, 1)), 2)
        self.assertEqual(len(pressed), 0)
        await runner.stop()

    async def test_macro_cancellation_releases_held_keys(self) -> None:
        seq = resolve_macro_sequence([hold("w", 1.0)])
        uinput = MagicMock()
        pressed: set[int] = set()
        runner = MacroRunner(uinput=uinput, pressed_keys=pressed)

        self.assertTrue(runner.trigger(seq, binding_key="hold-w"))
        await asyncio.sleep(0.01)
        self.assertIn(ecodes.KEY_W, pressed)

        await runner.stop()
        self.assertNotIn(ecodes.KEY_W, pressed)
        self.assertIn((ecodes.EV_KEY, ecodes.KEY_W, 0), [c.args for c in uinput.write.call_args_list])


class TestHotReloadAndController(unittest.TestCase):
    """Verify Phase 5 live config reloading, rollback, file watching, and stuck-key safety."""

    def _write_temp_config(self, path: Path, body: str) -> None:
        header = (
            f"import sys\n"
            f"sys.path.insert(0, {str(SRC_DIR)!r})\n"
            "from macro_daemon.profiles import AutoclickerRule, ProfileConfig, WindowMatcher\n"
            "VIRTUAL_DEVICE_NAME = 'test-uinput'\n"
            "WINDOW_POLL_INTERVAL_SEC = 0.25\n"
            "GRAB_DEVICES = True\n"
            "NOTIFY_SEND = False\n"
            "AUTO_RELOAD = True\n"
            "RELOAD_INTERVAL_SEC = 0.5\n"
        )
        path.write_text(header + body, encoding="utf-8")

    def test_live_reload_updates_modules_and_preserves_held_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.py"
            self._write_temp_config(
                cfg_path,
                "SUSPEND_KEY = 'f3'\n"
                "GLOBAL_PROFILE = ProfileConfig(name='global', key_remaps={'t': 'y'})\n"
                "WINDOW_PROFILES = ()\n",
            )
            initial = load_config_from_path(cfg_path)
            uinput = MagicMock()
            pressed: set[int] = set()
            notifier = LoggingNotifier(use_notify_send=False)
            autoclicker = Autoclicker(uinput=uinput, rule=initial.global_profile.autoclicker, notifier=notifier)
            runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
            remapper = Remapper(
                uinput=uinput,
                profile=initial.global_profile,
                macro_runner=runner,
                pressed_keys=pressed,
                suspend_chord=initial.suspend_chord,
                grab_enabled=True,
            )

            def _on_change(next_p):
                remapper.set_profile(next_p)
                autoclicker.set_rule(next_p.autoclicker)

            watcher = WindowWatcher(
                global_profile=initial.global_profile,
                window_profiles=initial.window_profiles,
                on_profile_change=_on_change,
            )
            controller = DaemonController(
                config_path=cfg_path,
                initial_config=initial,
                window_watcher=watcher,
                remapper=remapper,
                autoclicker=autoclicker,
                notifier=notifier,
            )

            # Hold 't' (currently mapped to 'y') before hot-reload
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_T, 1)))
            self.assertIn(ecodes.KEY_Y, pressed)

            # Edit config on disk: change t -> z, suspend -> f4, and enable autoclicker
            self._write_temp_config(
                cfg_path,
                "SUSPEND_KEY = 'f4'\n"
                "GLOBAL_PROFILE = ProfileConfig(\n"
                "    name='global',\n"
                "    key_remaps={'t': 'z'},\n"
                "    autoclicker=AutoclickerRule(enabled=True, cps=20.0, notify=False),\n"
                ")\n"
                "WINDOW_PROFILES = ()\n",
            )
            self.assertTrue(controller.reload())
            self.assertIsNotNone(autoclicker.active_rule)
            self.assertEqual(autoclicker.active_rule.cps, 20.0)

            # Releasing 't' must still release 'y' (not 'z'!)
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_T, 0)))
            self.assertNotIn(ecodes.KEY_Y, pressed)
            self.assertIn((ecodes.EV_KEY, ecodes.KEY_Y, 0), [c.args for c in uinput.write.call_args_list])

            # New press of 't' now maps to 'z'
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_T, 1)))
            self.assertIn(ecodes.KEY_Z, pressed)
            remapper.handle_event(_ev(ecodes.KEY_T, 0))

            # New suspend key F4 works
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_F4, 1)))
            self.assertTrue(remapper.suspended)

    def test_broken_config_rolls_back_and_file_watch_detects_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.py"
            self._write_temp_config(
                cfg_path,
                "SUSPEND_KEY = 'f3'\n"
                "GLOBAL_PROFILE = ProfileConfig(name='global', key_remaps={'a': 'b'})\n"
                "WINDOW_PROFILES = ()\n",
            )
            initial = load_config_from_path(cfg_path)
            uinput = MagicMock()
            pressed: set[int] = set()
            notifier = LoggingNotifier(use_notify_send=False)
            autoclicker = Autoclicker(uinput=uinput, rule=initial.global_profile.autoclicker, notifier=notifier)
            runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
            remapper = Remapper(
                uinput=uinput,
                profile=initial.global_profile,
                macro_runner=runner,
                pressed_keys=pressed,
                suspend_chord=initial.suspend_chord,
            )
            watcher = WindowWatcher(
                global_profile=initial.global_profile,
                window_profiles=initial.window_profiles,
                on_profile_change=remapper.set_profile,
            )
            controller = DaemonController(
                config_path=cfg_path,
                initial_config=initial,
                window_watcher=watcher,
                remapper=remapper,
                autoclicker=autoclicker,
                notifier=notifier,
            )

            # No file change yet -> False
            self.assertFalse(controller.check_file_changed())

            # Write invalid syntax -> reload fails cleanly and keeps 'a' -> 'b'
            cfg_path.write_text("def broken(:\n", encoding="utf-8")
            self.assertFalse(controller.reload())
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_A, 1)))
            self.assertIn(ecodes.KEY_B, pressed)
            remapper.handle_event(_ev(ecodes.KEY_A, 0))

            # Write invalid key -> reload fails cleanly and keeps 'a' -> 'b'
            self._write_temp_config(
                cfg_path,
                "SUSPEND_KEY = 'f3'\n"
                "GLOBAL_PROFILE = ProfileConfig(name='global', key_remaps={'a': 'bad_key'})\n"
                "WINDOW_PROFILES = ()\n",
            )
            self.assertFalse(controller.reload())

            # Write valid updated file and ensure check_file_changed triggers once
            self._write_temp_config(
                cfg_path,
                "SUSPEND_KEY = 'f3'\n"
                "GLOBAL_PROFILE = ProfileConfig(name='global', key_remaps={'a': 'c'})\n"
                "WINDOW_PROFILES = ()\n",
            )
            # Ensure mtime_ns differs even on fast tmpfs
            old_mtime = controller._last_mtime_ns or 0  # noqa: SLF001
            os.utime(cfg_path, ns=(old_mtime + 1_000_000, old_mtime + 1_000_000))
            self.assertTrue(controller.check_file_changed())
            self.assertFalse(controller.check_file_changed())
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_A, 1)))
            self.assertIn(ecodes.KEY_C, pressed)


class TestOverlayAndDesktopIntegration(unittest.TestCase):
    """Verify Phase 6 overlay config, positioning math, XDG config lookup, and desktop launcher."""

    def test_overlay_config_validation_and_positioning(self) -> None:
        cfg = validate_overlay_config(OverlayConfig(width=100, height=100, anchor="right-center", margin=10))
        # Matches AHK: ScreenWidth - 110, (ScreenHeight // 2) - 50
        self.assertEqual(compute_overlay_position(1920, 1080, cfg), (1810, 490))
        self.assertEqual(
            compute_overlay_position(1920, 1080, OverlayConfig(anchor="top-left", margin=15)),
            (15, 15),
        )
        self.assertEqual(
            compute_overlay_position(1920, 1080, OverlayConfig(width=100, height=100, anchor="bottom-right", margin=10)),
            (1810, 970),
        )
        self.assertEqual(
            compute_overlay_position(1920, 1080, OverlayConfig(anchor=(250, 300))),
            (250, 300),
        )

        for bad in (
            OverlayConfig(width=0),
            OverlayConfig(height=-5),
            OverlayConfig(margin=-1),
            OverlayConfig(anchor="center"),
            OverlayConfig(anchor=(-1, 10)),  # type: ignore[arg-type]
            OverlayConfig(on_color=""),
        ):
            with self.assertRaises(ValueError):
                validate_overlay_config(bad)

    def test_resolve_config_path_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_cfg = tmp_path / "repo_config.py"
            repo_cfg.write_text("# repo\n", encoding="utf-8")
            explicit_cfg = tmp_path / "explicit.py"
            explicit_cfg.write_text("# explicit\n", encoding="utf-8")
            xdg_home = tmp_path / "xdg"
            xdg_cfg = xdg_home / "roguekeys" / "config.py"

            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_home)}):
                # Falls back to repo_cfg when XDG file does not exist
                self.assertEqual(resolve_config_path(None, repo_cfg), repo_cfg)

                # Prefers XDG config once it exists
                xdg_cfg.parent.mkdir(parents=True, exist_ok=True)
                xdg_cfg.write_text("# xdg\n", encoding="utf-8")
                self.assertEqual(resolve_config_path(None, repo_cfg), xdg_cfg)

                # Explicit --config wins over XDG
                self.assertEqual(resolve_config_path(explicit_cfg, repo_cfg), explicit_cfg.resolve())

    def test_install_desktop_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apps_dir = Path(tmp) / "applications"
            desktop_file = install_desktop_entry(
                project_root=PROJECT_ROOT,
                applications_dir=apps_dir,
                python_executable=Path("/usr/bin/python3"),
            )
            self.assertTrue(desktop_file.is_file())
            content = desktop_file.read_text(encoding="utf-8")
            self.assertIn("Name=RogueKeys", content)
            self.assertIn("--gui", content)
            self.assertIn("Terminal=false", content)

    def test_run_gui_fails_gracefully_without_pyqt6(self) -> None:
        with patch("macro_daemon.gui._require_pyqt6", side_effect=RuntimeError("PyQt6 missing")):
            self.assertEqual(run_gui(), 1)

    def test_discover_config_presets_and_live_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xdg_home = tmp_path / "xdg"
            xdg_configs = xdg_home / "roguekeys" / "configs"
            xdg_configs.mkdir(parents=True, exist_ok=True)

            preset_a = tmp_path / "config.py"
            preset_b = xdg_configs / "custom.py"
            broken = xdg_configs / "broken.py"

            header = (
                f"import sys\n"
                f"sys.path.insert(0, {str(SRC_DIR)!r})\n"
                "from macro_daemon.profiles import ProfileConfig\n"
                "VIRTUAL_DEVICE_NAME = 'test-uinput'\n"
                "WINDOW_POLL_INTERVAL_SEC = 0.25\n"
                "SUSPEND_KEY = 'f3'\n"
                "WINDOW_PROFILES = ()\n"
            )
            preset_a.write_text(header + "GLOBAL_PROFILE = ProfileConfig(name='p1', key_remaps={'a': 'b'})\n", encoding="utf-8")
            preset_b.write_text(header + "GLOBAL_PROFILE = ProfileConfig(name='p2', key_remaps={'a': 'd'})\n", encoding="utf-8")
            broken.write_text("invalid syntax (\n", encoding="utf-8")

            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_home)}):
                presets = discover_config_presets(preset_a, preset_a)
                self.assertIn(preset_a.resolve(), presets)
                self.assertIn(preset_b.resolve(), presets)

            initial = load_config_from_path(preset_a)
            uinput = MagicMock()
            pressed: set[int] = set()
            notifier = LoggingNotifier(use_notify_send=False)
            autoclicker = Autoclicker(uinput=uinput, rule=initial.global_profile.autoclicker, notifier=notifier)
            runner = MacroRunner(uinput=uinput, pressed_keys=pressed)
            remapper = Remapper(
                uinput=uinput,
                profile=initial.global_profile,
                macro_runner=runner,
                pressed_keys=pressed,
                suspend_chord=initial.suspend_chord,
            )
            watcher = WindowWatcher(
                global_profile=initial.global_profile,
                window_profiles=initial.window_profiles,
                on_profile_change=remapper.set_profile,
            )
            controller = DaemonController(
                config_path=preset_a,
                initial_config=initial,
                window_watcher=watcher,
                remapper=remapper,
                autoclicker=autoclicker,
                notifier=notifier,
            )

            # Switching to broken preset fails cleanly and keeps preset_a
            self.assertFalse(controller.switch_config(broken))
            self.assertEqual(controller.config_path, preset_a)

            # Switching to preset_b succeeds live
            self.assertTrue(controller.switch_config(preset_b))
            self.assertEqual(controller.config_path, preset_b.resolve())
            self.assertTrue(remapper.handle_event(_ev(ecodes.KEY_A, 1)))
            self.assertIn(ecodes.KEY_D, pressed)


if __name__ == "__main__":
    unittest.main()
