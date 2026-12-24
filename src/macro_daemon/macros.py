"""Async macro sequence definitions and execution runner."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from evdev import UInput, ecodes

from macro_daemon.devices import safe_write_key

LOGGER = logging.getLogger(__name__)

MacroHandler = Callable[[UInput, set[int]], Awaitable[None]]


async def tap_key(
    uinput: UInput,
    pressed_keys: set[int],
    key_code: int,
    hold_sec: float = 0.03,
) -> None:
    """Press and release a virtual key cleanly, even if cancelled mid-sleep."""
    if safe_write_key(uinput, key_code, 1):
        pressed_keys.add(key_code)
    try:
        await asyncio.sleep(hold_sec)
    finally:
        safe_write_key(uinput, key_code, 0)
        pressed_keys.discard(key_code)


async def combo(
    uinput: UInput,
    pressed_keys: set[int],
    *key_codes: int,
    hold_sec: float = 0.03,
) -> None:
    """Press a chord of keys in order, hold briefly, and release in reverse order."""
    pressed_here: list[int] = []
    try:
        for code in key_codes:
            if safe_write_key(uinput, code, 1):
                pressed_keys.add(code)
                pressed_here.append(code)
        await asyncio.sleep(hold_sec)
    finally:
        for code in reversed(pressed_here):
            safe_write_key(uinput, code, 0)
            pressed_keys.discard(code)


async def macro_r(uinput: UInput, pressed_keys: set[int]) -> None:
    """Example async macro hook for `macro_r`."""
    LOGGER.debug("Executing macro_r")
    await tap_key(uinput, pressed_keys, ecodes.KEY_R)


async def macro_x(uinput: UInput, pressed_keys: set[int]) -> None:
    """Example async macro hook for `macro_x`."""
    LOGGER.debug("Executing macro_x")
    await tap_key(uinput, pressed_keys, ecodes.KEY_X)


DEFAULT_MACROS: dict[str, MacroHandler] = {
    "macro_r": macro_r,
    "macro_x": macro_x,
}


class MacroRunner:
    """Runs async macro sequences without blocking the input event loop."""

    def __init__(
        self,
        uinput: UInput,
        pressed_keys: set[int],
        macros: dict[str, MacroHandler] | None = None,
    ) -> None:
        self._uinput = uinput
        self._pressed_keys = pressed_keys
        self._macros: dict[str, MacroHandler] = dict(macros or DEFAULT_MACROS)
        self._active_tasks: set[asyncio.Task[None]] = set()

    def trigger(self, macro_name: str) -> bool:
        """Launch the macro bound to macro_name if one exists."""
        handler = self._macros.get(macro_name)
        if handler is None:
            LOGGER.warning("Macro %r is not registered in macros.py.", macro_name)
            return False

        task = asyncio.create_task(
            handler(self._uinput, self._pressed_keys),
            name=f"macro-{macro_name}",
        )
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return True

    async def stop(self) -> None:
        """Cancel all running macro tasks and wait for clean release."""
        for task in list(self._active_tasks):
            task.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        self._active_tasks.clear()
