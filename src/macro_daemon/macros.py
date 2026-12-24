"""Declarative AHK-style macro DSL, async action helpers, and execution runner."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from evdev import UInput, ecodes

from macro_daemon.devices import safe_write_key
from macro_daemon.keys import KeyChord, KeySpec, resolve_chord, resolve_key

LOGGER = logging.getLogger(__name__)

MacroHandler = Callable[[UInput, set[int]], Awaitable[None]]


# ---------------------------------------------------------------------------
# User-facing declarative macro actions (usable directly in config.py)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TapAction:
    """Tap a single key or modifier chord."""

    key: KeySpec
    hold_sec: float = 0.03


@dataclass(frozen=True)
class ClickAction:
    """Click a mouse button one or more times."""

    button: KeySpec = "lbutton"
    count: int = 1
    hold_sec: float = 0.03
    gap_sec: float = 0.03


@dataclass(frozen=True)
class HoldAction:
    """Hold a key or modifier chord for a specified duration."""

    key: KeySpec
    duration_sec: float


@dataclass(frozen=True)
class SleepAction:
    """Pause for a fixed duration in seconds."""

    seconds: float


@dataclass(frozen=True)
class RandSleepAction:
    """Pause for a random duration between min_sec and max_sec seconds."""

    min_sec: float
    max_sec: float


@dataclass(frozen=True)
class RepeatAction:
    """Repeat a sequence of macro actions a fixed number of times."""

    times: int
    actions: tuple[MacroAction, ...]


MacroAction = (
    TapAction | ClickAction | HoldAction | SleepAction | RandSleepAction | RepeatAction
)


def tap(key: KeySpec, hold_sec: float = 0.03) -> TapAction:
    """Create a TapAction for a key or chord (e.g. tap('r'), tap('ctrl+c'))."""
    return TapAction(key=key, hold_sec=hold_sec)


def click(
    button: KeySpec = "lbutton",
    count: int = 1,
    hold_sec: float = 0.03,
    gap_sec: float = 0.03,
) -> ClickAction:
    """Create a ClickAction for a mouse button (e.g. click('lbutton'))."""
    return ClickAction(button=button, count=count, hold_sec=hold_sec, gap_sec=gap_sec)


def hold(key: KeySpec, duration_sec: float) -> HoldAction:
    """Create a HoldAction for a key or chord held for duration_sec."""
    return HoldAction(key=key, duration_sec=duration_sec)


def sleep(seconds: float) -> SleepAction:
    """Create a SleepAction for a fixed delay in seconds."""
    return SleepAction(seconds=seconds)


def rand_sleep(min_sec: float, max_sec: float) -> RandSleepAction:
    """Create a RandSleepAction for a random delay between min_sec and max_sec."""
    return RandSleepAction(min_sec=min_sec, max_sec=max_sec)


def repeat(times: int, *actions: MacroAction) -> RepeatAction:
    """Create a RepeatAction repeating the given actions `times` times."""
    return RepeatAction(times=times, actions=actions)


# ---------------------------------------------------------------------------
# Validated / resolved macro actions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedTap:
    """Validated key/chord tap."""

    chord: KeyChord
    hold_sec: float


@dataclass(frozen=True)
class ResolvedClick:
    """Validated mouse button click."""

    button: int
    count: int
    hold_sec: float
    gap_sec: float


@dataclass(frozen=True)
class ResolvedHold:
    """Validated key/chord hold."""

    chord: KeyChord
    duration_sec: float


@dataclass(frozen=True)
class ResolvedSleep:
    """Validated fixed sleep."""

    seconds: float


@dataclass(frozen=True)
class ResolvedRandSleep:
    """Validated random sleep."""

    min_sec: float
    max_sec: float


@dataclass(frozen=True)
class ResolvedRepeat:
    """Validated repeat block."""

    times: int
    actions: tuple[ResolvedMacroAction, ...]


ResolvedMacroAction = (
    ResolvedTap
    | ResolvedClick
    | ResolvedHold
    | ResolvedSleep
    | ResolvedRandSleep
    | ResolvedRepeat
)


@dataclass(frozen=True)
class ResolvedMacroSequence:
    """Validated, executable inline macro sequence."""

    actions: tuple[ResolvedMacroAction, ...]

    def referenced_key_codes(self) -> set[int]:
        """Return all EV_KEY codes referenced anywhere in this sequence."""
        codes: set[int] = set()
        for action in self.actions:
            codes.update(_action_referenced_codes(action))
        return codes


def _action_referenced_codes(action: ResolvedMacroAction) -> set[int]:
    """Collect EV_KEY codes referenced by a single resolved action."""
    if isinstance(action, (ResolvedTap, ResolvedHold)):
        return action.chord.referenced_key_codes()
    if isinstance(action, ResolvedClick):
        return {action.button}
    if isinstance(action, ResolvedRepeat):
        codes: set[int] = set()
        for sub in action.actions:
            codes.update(_action_referenced_codes(sub))
        return codes
    return set()


def _validate_non_negative(value: float, field_name: str, context: str) -> float:
    """Ensure a numeric duration is >= 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{context}: {field_name} must be >= 0 (got {value!r}).")
    return float(value)


def _resolve_action(action: MacroAction, context: str) -> ResolvedMacroAction:
    """Validate and resolve a single MacroAction."""
    if isinstance(action, TapAction):
        return ResolvedTap(
            chord=resolve_chord(action.key),
            hold_sec=_validate_non_negative(action.hold_sec, "hold_sec", context),
        )
    if isinstance(action, ClickAction):
        if isinstance(action.count, bool) or not isinstance(action.count, int) or action.count < 1:
            raise ValueError(f"{context}: click count must be >= 1 (got {action.count!r}).")
        return ResolvedClick(
            button=resolve_key(action.button),
            count=action.count,
            hold_sec=_validate_non_negative(action.hold_sec, "hold_sec", context),
            gap_sec=_validate_non_negative(action.gap_sec, "gap_sec", context),
        )
    if isinstance(action, HoldAction):
        return ResolvedHold(
            chord=resolve_chord(action.key),
            duration_sec=_validate_non_negative(action.duration_sec, "duration_sec", context),
        )
    if isinstance(action, SleepAction):
        return ResolvedSleep(
            seconds=_validate_non_negative(action.seconds, "seconds", context),
        )
    if isinstance(action, RandSleepAction):
        min_sec = _validate_non_negative(action.min_sec, "min_sec", context)
        max_sec = _validate_non_negative(action.max_sec, "max_sec", context)
        if min_sec > max_sec:
            raise ValueError(
                f"{context}: rand_sleep min_sec ({min_sec}) must be <= max_sec ({max_sec})."
            )
        return ResolvedRandSleep(min_sec=min_sec, max_sec=max_sec)
    if isinstance(action, RepeatAction):
        if isinstance(action.times, bool) or not isinstance(action.times, int) or action.times < 1:
            raise ValueError(f"{context}: repeat times must be >= 1 (got {action.times!r}).")
        if not action.actions:
            raise ValueError(f"{context}: repeat block must contain at least one action.")
        return ResolvedRepeat(
            times=action.times,
            actions=tuple(_resolve_action(sub, context) for sub in action.actions),
        )
    raise ValueError(f"{context}: unsupported macro action {action!r}.")


def resolve_macro_sequence(
    actions: Sequence[MacroAction],
    context: str = "macro",
) -> ResolvedMacroSequence:
    """Validate and compile a sequence of declarative MacroActions."""
    if not actions:
        raise ValueError(f"{context}: macro sequence must not be empty.")
    resolved = tuple(_resolve_action(action, context) for action in actions)
    return ResolvedMacroSequence(actions=resolved)


# ---------------------------------------------------------------------------
# Async execution primitives
# ---------------------------------------------------------------------------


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


async def _run_chord(
    uinput: UInput,
    pressed_keys: set[int],
    chord: KeyChord,
    hold_sec: float,
) -> None:
    """Press and release a KeyChord cleanly."""
    if chord.modifiers:
        keys = (*chord.virtual_modifier_codes(), chord.key)
        await combo(uinput, pressed_keys, *keys, hold_sec=hold_sec)
    else:
        await tap_key(uinput, pressed_keys, chord.key, hold_sec=hold_sec)


async def _execute_actions(
    uinput: UInput,
    pressed_keys: set[int],
    actions: tuple[ResolvedMacroAction, ...],
) -> None:
    """Execute a compiled tuple of macro actions sequentially."""
    for action in actions:
        if isinstance(action, ResolvedTap):
            await _run_chord(uinput, pressed_keys, action.chord, action.hold_sec)
        elif isinstance(action, ResolvedHold):
            await _run_chord(uinput, pressed_keys, action.chord, action.duration_sec)
        elif isinstance(action, ResolvedClick):
            for idx in range(action.count):
                await tap_key(uinput, pressed_keys, action.button, hold_sec=action.hold_sec)
                if idx + 1 < action.count and action.gap_sec > 0:
                    await asyncio.sleep(action.gap_sec)
        elif isinstance(action, ResolvedSleep):
            await asyncio.sleep(action.seconds)
        elif isinstance(action, ResolvedRandSleep):
            delay = random.uniform(action.min_sec, action.max_sec)
            await asyncio.sleep(delay)
        elif isinstance(action, ResolvedRepeat):
            for _ in range(action.times):
                await _execute_actions(uinput, pressed_keys, action.actions)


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
    """Runs named Python macros and declarative inline sequences without blocking input."""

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
        self._keyed_tasks: dict[str, asyncio.Task[None]] = {}

    def trigger(
        self,
        binding: str | ResolvedMacroSequence,
        *,
        binding_key: str | None = None,
        allow_overlap: bool = False,
    ) -> bool:
        """Launch a named macro or declarative sequence if not already running."""
        if not allow_overlap and binding_key is not None:
            existing = self._keyed_tasks.get(binding_key)
            if existing is not None and not existing.done():
                LOGGER.debug("Skipping overlapping trigger for %s", binding_key)
                return False

        if isinstance(binding, ResolvedMacroSequence):
            coro = _execute_actions(self._uinput, self._pressed_keys, binding.actions)
            task_name = f"macro-seq-{binding_key or 'inline'}"
        else:
            handler = self._macros.get(binding)
            if handler is None:
                LOGGER.warning("Macro %r is not registered in macros.py.", binding)
                return False
            coro = handler(self._uinput, self._pressed_keys)
            task_name = f"macro-{binding}"

        task = asyncio.create_task(coro, name=task_name)
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

        if binding_key is not None:
            self._keyed_tasks[binding_key] = task

            def _cleanup_keyed(done_task: asyncio.Task[None]) -> None:
                if self._keyed_tasks.get(binding_key) is done_task:
                    self._keyed_tasks.pop(binding_key, None)

            task.add_done_callback(_cleanup_keyed)

        return True

    async def stop(self) -> None:
        """Cancel all running macro tasks and wait for clean release."""
        for task in list(self._active_tasks):
            task.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        self._active_tasks.clear()
        self._keyed_tasks.clear()
