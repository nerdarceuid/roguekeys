"""Window-scoped key remapper with F3 suspend toggle and chat-aware pause/unpause."""

from __future__ import annotations

import logging

from evdev import InputEvent, UInput, ecodes

from macro_daemon.macros import MacroRunner
from macro_daemon.window import WindowWatcher

LOGGER = logging.getLogger(__name__)


class Remapper:
    """Handles window-scoped key remaps, F3 suspend, chat pause, and macro triggers."""

    def __init__(
        self,
        uinput: UInput,
        window_watcher: WindowWatcher,
        macro_runner: MacroRunner,
        pressed_keys: set[int],
        suspend_key: int = ecodes.KEY_F3,
        chat_open_keys: tuple[int, ...] = (ecodes.KEY_SLASH, ecodes.KEY_ENTER),
        chat_close_keys: tuple[int, ...] = (ecodes.KEY_ENTER, ecodes.KEY_ESC),
        key_remaps: dict[int, int] | None = None,
        macro_triggers: tuple[int, ...] = (),
    ) -> None:
        self._uinput = uinput
        self._window_watcher = window_watcher
        self._macro_runner = macro_runner
        self._pressed_keys = pressed_keys
        self._suspend_key = suspend_key
        self._chat_open_keys = set(chat_open_keys)
        self._chat_close_keys = set(chat_close_keys)
        self._key_remaps = dict(key_remaps or {})
        self._macro_triggers = set(macro_triggers)

        self._suspended = False
        self._in_chat = False
        self._active_remap_targets: dict[int, int] = {}

    @property
    def suspended(self) -> bool:
        """Return True when globally suspended via F3."""
        return self._suspended

    @property
    def in_chat(self) -> bool:
        """Return True when paused because in-game chat is open."""
        return self._in_chat

    def handle_event(self, event: InputEvent) -> None:
        """Process a raw EV_KEY event for remapping, chat state, and macros."""
        if event.type != ecodes.EV_KEY:
            return

        # Global F3 suspend/resume toggle.
        if event.code == self._suspend_key and event.value == 1:
            self._suspended = not self._suspended
            LOGGER.info("Remapper %s", "SUSPENDED" if self._suspended else "ACTIVE")
            if self._suspended:
                self._in_chat = False
            return

        if not self._window_watcher.is_target_active() or self._suspended:
            return

        # Chat-aware pause/unpause state machine.
        if event.value == 1:
            if not self._in_chat and event.code in self._chat_open_keys:
                self._in_chat = True
                LOGGER.debug("Chat opened: remaps paused")
                return
            if self._in_chat and event.code in self._chat_close_keys:
                self._in_chat = False
                LOGGER.debug("Chat closed: remaps resumed")
                return

        if self._in_chat:
            return

        # Macro triggers (fire on key down only).
        if event.code in self._macro_triggers and event.value == 1:
            self._macro_runner.trigger(event.code)
            return

        # Single-key remaps (placeholder / pass-through when target == source).
        if event.code in self._key_remaps:
            target = self._key_remaps[event.code]
            if target == event.code:
                return

            if event.value == 1:
                self._active_remap_targets[event.code] = target
                self._uinput.write(ecodes.EV_KEY, target, 1)
                self._uinput.syn()
                self._pressed_keys.add(target)
            elif event.value == 0:
                released_target = self._active_remap_targets.pop(event.code, target)
                self._uinput.write(ecodes.EV_KEY, released_target, 0)
                self._uinput.syn()
                self._pressed_keys.discard(released_target)
