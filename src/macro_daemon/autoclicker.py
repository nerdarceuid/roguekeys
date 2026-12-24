"""Configurable rapid-click / rapid-fire module with non-blocking notifications."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from typing import Protocol

from evdev import InputEvent, UInput, ecodes

from macro_daemon.devices import safe_write_key
from macro_daemon.profiles import ResolvedAutoclickerRule

LOGGER = logging.getLogger(__name__)


class StatusNotifier(Protocol):
    """Interface for status updates (terminal/notify-send now, PyQt6 overlay later)."""

    async def notify(self, title: str, message: str) -> None:
        """Emit a status update."""


class LoggingNotifier:
    """Default status notifier that logs to terminal and optionally calls notify-send."""

    def __init__(self, use_notify_send: bool = True) -> None:
        self._use_notify_send = use_notify_send

    def set_use_notify_send(self, enabled: bool) -> None:
        """Enable or disable notify-send dispatch dynamically."""
        self._use_notify_send = enabled

    async def notify(self, title: str, message: str) -> None:
        """Log the status update and dispatch notify-send if enabled."""
        LOGGER.info("[%s] %s", title, message)
        if not self._use_notify_send:
            return

        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "notify-send",
                "-a",
                "Wayland AutoHotkey Daemon",
                "-t",
                "1500",
                title,
                message,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass
            LOGGER.debug("notify-send timed out.")
        except OSError:
            LOGGER.debug("notify-send unavailable.")


class Autoclicker:
    """Configurable toggle + held-trigger rapid-click loop scoped to the active profile."""

    def __init__(
        self,
        uinput: UInput,
        rule: ResolvedAutoclickerRule | None = None,
        notifier: StatusNotifier | None = None,
        pressed_keys: set[int] | None = None,
        on_toggle: Callable[[bool], None] | None = None,
    ) -> None:
        self._uinput = uinput
        self._notifier = notifier or LoggingNotifier(use_notify_send=True)
        self._pressed_keys = pressed_keys if pressed_keys is not None else set()
        self._on_toggle = on_toggle

        self._rule: ResolvedAutoclickerRule | None = None
        self._suspended = False
        self._enabled = False
        self._trigger_held = False
        self._suppressed_trigger_key: int | None = None
        self._consumed_toggles: set[int] = set()
        self._click_task: asyncio.Task[None] | None = None
        self._notify_tasks: set[asyncio.Task[None]] = set()

        self.set_rule(rule)

    @property
    def enabled(self) -> bool:
        """Return True if the autoclicker toggle is currently ON."""
        return self._enabled

    @property
    def active_rule(self) -> ResolvedAutoclickerRule | None:
        """Return the currently bound profile autoclicker rule."""
        return self._rule

    def _emit_notification(self, title: str, message: str) -> None:
        """Schedule a notification without blocking the input event loop."""
        if self._rule is not None and not self._rule.notify:
            LOGGER.info("[%s] %s", title, message)
            return

        task = asyncio.create_task(
            self._notifier.notify(title, message),
            name="status-notify",
        )
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    def set_rule(self, rule: ResolvedAutoclickerRule | None) -> None:
        """Update the active autoclicker rule (e.g., after a profile switch)."""
        if rule is not None:
            if rule.cps <= 0:
                raise ValueError(f"Autoclicker cps must be > 0 (got {rule.cps!r}).")
            if rule.cps_jitter < 0 or rule.cps - rule.cps_jitter <= 0:
                raise ValueError(
                    f"Autoclicker cps_jitter must be >= 0 and < cps (got {rule.cps_jitter!r})."
                )
            if rule.hold_delay_sec < 0:
                raise ValueError(
                    f"Autoclicker hold_delay_sec must be >= 0 (got {rule.hold_delay_sec!r})."
                )

        if rule == self._rule:
            return

        self._rule = rule
        if rule is None or not rule.enabled:
            self._enabled = False
            self._cancel_click_task()
            if self._on_toggle is not None:
                self._on_toggle(False)
        elif self._trigger_held and self._enabled and not self._suspended:
            self._start_clicking()

    def set_suspended(self, suspended: bool) -> None:
        """Pause/resume rapid clicking when the global suspend hotkey is toggled."""
        self._suspended = suspended
        if suspended:
            self._cancel_click_task()
        elif self._enabled and self._trigger_held and self._rule is not None and self._rule.enabled:
            self._start_clicking()

    def handle_event(self, event: InputEvent) -> bool:
        """Process a raw EV_KEY event.

        Returns True if the event was consumed by the autoclicker and should NOT
        be forwarded through pass-through.
        """
        if event.type != ecodes.EV_KEY:
            return False

        # Ensure consumed toggle releases/repeats are never leaked even after rule switch.
        if event.code in self._consumed_toggles and event.value in (0, 2):
            if event.value == 0:
                self._consumed_toggles.discard(event.code)
            return True

        rule = self._rule
        # Always swallow release/repeat of a suppressed trigger key even after a rule change.
        if self._suppressed_trigger_key is not None and event.code == self._suppressed_trigger_key:
            if event.value == 0:
                self._trigger_held = False
                self._suppressed_trigger_key = None
                self._cancel_click_task()
                return True
            if event.value == 2:
                return True

        if rule is None or not rule.enabled:
            return False

        if self._suspended:
            if event.code == rule.trigger_key and event.value == 0:
                self._trigger_held = False
            return False

        if event.code in rule.toggle_keys and event.value == 1:
            self._enabled = not self._enabled
            state_label = "ON" if self._enabled else "OFF"
            self._emit_notification("Autoclicker", f"Autoclicker {state_label}")
            if self._on_toggle is not None:
                self._on_toggle(self._enabled)
            if not self._enabled:
                self._cancel_click_task()
            elif self._trigger_held:
                self._start_clicking()

            if rule.consume_toggle:
                self._consumed_toggles.add(event.code)
                return True
            return False

        if event.code == rule.trigger_key:
            if event.value == 1:
                self._trigger_held = True
                if self._enabled:
                    self._suppressed_trigger_key = event.code
                    self._start_clicking()
                    return True
                return False

            if event.value == 2:
                return self._suppressed_trigger_key == event.code

            if event.value == 0:
                self._trigger_held = False
                self._cancel_click_task()
                return False

        return False

    def _start_clicking(self) -> None:
        """Start the rapid-click background task if not already running."""
        if self._rule is None or not self._rule.enabled:
            return
        if self._click_task is None or self._click_task.done():
            self._click_task = asyncio.create_task(
                self._click_loop(
                    self._rule.trigger_key,
                    self._rule.cps,
                    self._rule.cps_jitter,
                    self._rule.hold_delay_sec,
                ),
                name="autoclicker-loop",
            )

    def _cancel_click_task(self) -> None:
        """Cancel the active click task immediately (release runs in its finally block)."""
        if self._click_task is not None and not self._click_task.done():
            self._click_task.cancel()

    async def _stop_clicking(self) -> None:
        """Cancel the rapid-click task and wait for clean exit."""
        if self._click_task is not None and not self._click_task.done():
            self._click_task.cancel()
            try:
                await self._click_task
            except asyncio.CancelledError:
                pass
        self._click_task = None

    async def _click_loop(
        self,
        trigger_key: int,
        cps: float,
        cps_jitter: float = 0.0,
        hold_delay_sec: float = 0.0,
    ) -> None:
        """Emit balanced rapid clicks, optionally waiting hold_delay_sec like AHK KeyWait."""
        button_down = False
        try:
            if hold_delay_sec > 0:
                if safe_write_key(self._uinput, trigger_key, 1):
                    button_down = True
                    self._pressed_keys.add(trigger_key)
                await asyncio.sleep(hold_delay_sec)
                if button_down:
                    safe_write_key(self._uinput, trigger_key, 0)
                    button_down = False
                    self._pressed_keys.discard(trigger_key)

            while self._enabled and self._trigger_held and not self._suspended:
                effective_cps = (
                    random.uniform(cps - cps_jitter, cps + cps_jitter)
                    if cps_jitter > 0
                    else cps
                )
                half_period = 1.0 / (effective_cps * 2.0)
                if safe_write_key(self._uinput, trigger_key, 1):
                    button_down = True
                    self._pressed_keys.add(trigger_key)
                await asyncio.sleep(half_period)
                if button_down:
                    safe_write_key(self._uinput, trigger_key, 0)
                    button_down = False
                    self._pressed_keys.discard(trigger_key)
                await asyncio.sleep(half_period)
        finally:
            if button_down:
                safe_write_key(self._uinput, trigger_key, 0)
                self._pressed_keys.discard(trigger_key)

    async def stop(self) -> None:
        """Cleanly stop clicking and cancel any pending notification tasks."""
        self._enabled = False
        self._trigger_held = False
        self._suppressed_trigger_key = None
        self._consumed_toggles.clear()
        await self._stop_clicking()

        for task in list(self._notify_tasks):
            task.cancel()
        if self._notify_tasks:
            await asyncio.gather(*self._notify_tasks, return_exceptions=True)
        self._notify_tasks.clear()
