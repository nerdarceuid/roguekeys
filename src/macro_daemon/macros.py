"""Async macro sequence definitions and execution runner."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from evdev import UInput, ecodes

LOGGER = logging.getLogger(__name__)

MacroHandler = Callable[[UInput, set[int]], Awaitable[None]]


async def _tap_key(
    uinput: UInput,
    pressed_keys: set[int],
    key_code: int,
    hold_sec: float = 0.03,
) -> None:
    """Press and release a virtual key cleanly."""
    uinput.write(ecodes.EV_KEY, key_code, 1)
    uinput.syn()
    pressed_keys.add(key_code)
    try:
        await asyncio.sleep(hold_sec)
    finally:
        uinput.write(ecodes.EV_KEY, key_code, 0)
        uinput.syn()
        pressed_keys.discard(key_code)


async def macro_r(uinput: UInput, pressed_keys: set[int]) -> None:
    """Placeholder async macro hook for `r`."""
    LOGGER.debug("Executing macro_r")
    await _tap_key(uinput, pressed_keys, ecodes.KEY_R)


async def macro_x(uinput: UInput, pressed_keys: set[int]) -> None:
    """Placeholder async macro hook for `x`."""
    LOGGER.debug("Executing macro_x")
    await _tap_key(uinput, pressed_keys, ecodes.KEY_X)


DEFAULT_MACROS: dict[int, MacroHandler] = {
    ecodes.KEY_R: macro_r,
    ecodes.KEY_X: macro_x,
}


class MacroRunner:
    """Runs async macro sequences without blocking the input event loop."""

    def __init__(
        self,
        uinput: UInput,
        pressed_keys: set[int],
        macros: dict[int, MacroHandler] | None = None,
    ) -> None:
        self._uinput = uinput
        self._pressed_keys = pressed_keys
        self._macros: dict[int, MacroHandler] = dict(macros or DEFAULT_MACROS)
        self._active_tasks: set[asyncio.Task[None]] = set()

    def trigger(self, key_code: int) -> bool:
        """Launch the macro bound to key_code if one exists."""
        handler = self._macros.get(key_code)
        if handler is None:
            return False

        task = asyncio.create_task(
            handler(self._uinput, self._pressed_keys),
            name=f"macro-{key_code}",
        )
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return True

    async def stop(self) -> None:
        """Cancel all running macro tasks."""
        for task in list(self._active_tasks):
            task.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        self._active_tasks.clear()
