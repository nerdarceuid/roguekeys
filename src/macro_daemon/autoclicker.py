"""Autoclicker module with toggle state, held-left-button rapid click, and notifier."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from evdev import InputEvent, UInput, ecodes

from macro_daemon.window import WindowWatcher

LOGGER = logging.getLogger(__name__)


class StatusNotifier(Protocol):
    """Interface for status updates (terminal/notify-send now, PyQt6 overlay later)."""

    async def notify(self, title: str, message: str) -> None:
        """Emit a status update."""


class LoggingNotifier:
    """Default status notifier that logs to terminal and optionally calls notify-send."""

    def __init__(self, use_notify_send: bool = True) -> None:
        self._use_notify_send = use_notify_send

    async def notify(self, title: str, message: str) -> None:
        """Log the status update and dispatch notify-send if enabled."""
        LOGGER.info("[%s] %s", title, message)
        if not self._use_notify_send:
            return

        try:
            proc = await asyncio.create_subprocess_exec(
                "notify-send",
                "-a",
                "Wayland Macro Daemon",
                "-t",
                "1500",
                title,
                message,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except (OSError, asyncio.TimeoutError):
            LOGGER.debug("notify-send unavailable or timed out.")


class Autoclicker:
    """Toggles via XButton2/MButton and rapid-clicks while LButton is held."""

    def __init__(
        self,
        uinput: UInput,
        window_watcher: WindowWatcher,
        toggle_keys: tuple[int, ...],
        trigger_key: int = ecodes.BTN_LEFT,
        cps: float = 14.0,
        notifier: StatusNotifier | None = None,
    ) -> None:
        self._uinput = uinput
        self._window_watcher = window_watcher
        self._toggle_keys = set(toggle_keys)
        self._trigger_key = trigger_key
        self._interval = 1.0 / max(cps, 1.0)
        self._notifier = notifier or LoggingNotifier(use_notify_send=True)

        self._enabled = False
        self._trigger_held = False
        self._click_task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        """Return True if the autoclicker toggle is currently ON."""
        return self._enabled

    async def handle_event(self, event: InputEvent) -> None:
        """Process a raw EV_KEY event for autoclicker toggle or trigger state."""
        if event.type != ecodes.EV_KEY:
            return

        if event.code in self._toggle_keys and event.value == 1:
            self._enabled = not self._enabled
            state_label = "ON" if self._enabled else "OFF"
            await self._notifier.notify("Autoclicker", f"Autoclicker {state_label}")
            if not self._enabled:
                await self._stop_clicking()
            elif self._trigger_held:
                self._start_clicking()
            return

        if event.code == self._trigger_key:
            if event.value == 1:
                self._trigger_held = True
                if self._enabled:
                    self._start_clicking()
            elif event.value == 0:
                self._trigger_held = False
                await self._stop_clicking()

    def _start_clicking(self) -> None:
        """Start the rapid-click background task if not already running."""
        if self._click_task is None or self._click_task.done():
            self._click_task = asyncio.create_task(self._click_loop(), name="autoclicker-loop")

    async def _stop_clicking(self) -> None:
        """Stop the rapid-click background task."""
        if self._click_task is not None and not self._click_task.done():
            self._click_task.cancel()
            try:
                await self._click_task
            except asyncio.CancelledError:
                pass
        self._click_task = None

    async def _click_loop(self) -> None:
        """Emit rapid left-clicks while enabled, held, and target window is active."""
        half_period = self._interval / 2.0
        while self._enabled and self._trigger_held:
            if self._window_watcher.is_target_active():
                self._uinput.write(ecodes.EV_KEY, self._trigger_key, 1)
                self._uinput.syn()
                await asyncio.sleep(half_period)
                self._uinput.write(ecodes.EV_KEY, self._trigger_key, 0)
                self._uinput.syn()
                await asyncio.sleep(half_period)
            else:
                await asyncio.sleep(0.05)

    async def stop(self) -> None:
        """Cleanly stop any active clicking loop."""
        self._enabled = False
        self._trigger_held = False
        await self._stop_clicking()
