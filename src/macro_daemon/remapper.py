"""Profile-aware key remapper with safe grab pass-through, suspend, and pause rules."""

from __future__ import annotations

import logging
from collections.abc import Callable

from evdev import InputEvent, UInput, ecodes

from macro_daemon.devices import forward_event, safe_write_key
from macro_daemon.macros import MacroRunner
from macro_daemon.profiles import ResolvedProfile

LOGGER = logging.getLogger(__name__)


class Remapper:
    """Applies active profile remaps, suppression, macros, suspend, and pause rules."""

    def __init__(
        self,
        uinput: UInput,
        profile: ResolvedProfile,
        macro_runner: MacroRunner,
        pressed_keys: set[int],
        suspend_key: int = ecodes.KEY_F3,
        grab_enabled: bool = True,
        on_suspend_change: Callable[[bool], None] | None = None,
    ) -> None:
        self._uinput = uinput
        self._profile = profile
        self._macro_runner = macro_runner
        self._pressed_keys = pressed_keys
        self._suspend_key = suspend_key
        self._grab_enabled = grab_enabled
        self._on_suspend_change = on_suspend_change

        self._suspended = False
        self._in_pause = False
        # Tracks source_code -> target_code for keys currently held down as remaps,
        # ensuring key-up always releases the exact target even across profile changes or suspend.
        self._active_targets: dict[int, int] = {}
        # Tracks physical keys whose press was swallowed (macros, suppressed keys, suspend key).
        self._suppressed_held: set[int] = set()

    @property
    def profile(self) -> ResolvedProfile:
        """Return the currently active profile."""
        return self._profile

    @property
    def suspended(self) -> bool:
        """Return True when globally suspended via the suspend hotkey."""
        return self._suspended

    @property
    def in_pause(self) -> bool:
        """Return True when paused because a profile pause-open key was pressed (e.g. chat)."""
        return self._in_pause

    def set_profile(self, profile: ResolvedProfile) -> None:
        """Switch the active profile cleanly and reset per-profile pause state."""
        if profile.name != self._profile.name:
            self._profile = profile
            self._in_pause = False

    def _passthrough_key(self, code: int, value: int) -> None:
        """Forward an unmapped key event when device grabbing is active."""
        if not self._grab_enabled:
            return
        if safe_write_key(self._uinput, code, value, syn=True):
            if value == 1:
                self._pressed_keys.add(code)
            elif value == 0:
                self._pressed_keys.discard(code)

    def handle_event(self, event: InputEvent) -> bool:
        """Process a raw input event.

        Returns True if the event was consumed/remapped/suppressed, or False if
        it was passed through (or left untouched when not grabbing).
        """
        if event.type != ecodes.EV_KEY:
            if self._grab_enabled:
                forward_event(self._uinput, event)
            return False

        code = event.code
        value = event.value

        # 1. Always release/repeat active remapped keys using their original target.
        if code in self._active_targets and value in (0, 2):
            target = self._active_targets[code]
            safe_write_key(self._uinput, target, value, syn=True)
            if value == 0:
                self._active_targets.pop(code, None)
                self._pressed_keys.discard(target)
            return True

        # 2. Always swallow release/repeat of keys whose press was suppressed.
        if code in self._suppressed_held and value in (0, 2):
            if value == 0:
                self._suppressed_held.discard(code)
            return True

        # 3. Global suspend/resume hotkey.
        if code == self._suspend_key and value == 1:
            self._suspended = not self._suspended
            self._in_pause = False
            LOGGER.info("Daemon %s", "SUSPENDED" if self._suspended else "ACTIVE")
            if self._on_suspend_change is not None:
                self._on_suspend_change(self._suspended)
            if self._grab_enabled:
                self._suppressed_held.add(code)
            return True

        # 4. When globally suspended, pass everything straight through.
        if self._suspended:
            self._passthrough_key(code, value)
            return False

        profile = self._profile

        # 5. Per-profile pause/resume toggle (e.g. chat open/close).
        # Pause/resume keys themselves are always passed through so the app sees them.
        if value == 1:
            if not self._in_pause and code in profile.pause_open_keys:
                self._in_pause = True
                LOGGER.debug("Profile %r paused (open key=%s)", profile.name, code)
                self._passthrough_key(code, value)
                return False
            if self._in_pause and code in profile.pause_close_keys:
                self._in_pause = False
                LOGGER.debug("Profile %r resumed (close key=%s)", profile.name, code)
                self._passthrough_key(code, value)
                return False

        if self._in_pause:
            self._passthrough_key(code, value)
            return False

        # 6. Macro bindings (fire on key down only).
        if code in profile.macro_bindings and value == 1:
            macro_name = profile.macro_bindings[code]
            self._macro_runner.trigger(macro_name)
            if self._grab_enabled:
                self._suppressed_held.add(code)
            return True

        # 7. Explicitly suppressed keys.
        if code in profile.suppressed_keys:
            if value == 1 and self._grab_enabled:
                self._suppressed_held.add(code)
            return True

        # 8. Single-key remaps (no-op pass-through when target == source).
        if code in profile.key_remaps:
            target = profile.key_remaps[code]
            if target != code:
                if value == 1:
                    self._active_targets[code] = target
                    if safe_write_key(self._uinput, target, 1, syn=True):
                        self._pressed_keys.add(target)
                elif value == 0:
                    safe_write_key(self._uinput, target, 0, syn=True)
                    self._pressed_keys.discard(target)
                elif value == 2:
                    safe_write_key(self._uinput, target, 2, syn=True)
                return True

        # 9. Unmapped event: pass through when grabbing.
        self._passthrough_key(code, value)
        return False
