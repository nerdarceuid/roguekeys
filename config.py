"""User-editable configuration for the Wayland AutoHotkey Daemon.

Define a GLOBAL_PROFILE (active everywhere unless overridden) and any number
of WINDOW_PROFILES (matched against active window title/class via kdotool).

Keys can be written as friendly strings (e.g. "capslock", "esc", "f3",
"xbutton2", "mbutton", "lbutton"), modifier chords (e.g. "ctrl+alt+k",
"ctrl+h", "super+space"), OR `evdev.ecodes` integers (e.g. ecodes.KEY_A).
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from macro_daemon.macros import click, hold, rand_sleep, repeat, sleep, tap  # noqa: E402,F401
from macro_daemon.profiles import (  # noqa: E402
    AutoclickerRule,
    ProfileConfig,
    WindowMatcher,
)

VIRTUAL_DEVICE_NAME: str = "wayland-macro-daemon-uinput"
WINDOW_POLL_INTERVAL_SEC: float = 0.25

# Global hotkey that suspends/resumes all remaps, macros, and rapid-fire rules.
# Supports single keys ("f3") or modifier chords ("ctrl+alt+f3").
SUSPEND_KEY: int | str = "f3"

# Grab physical keyboards/mice and forward unmapped events via UInput so remapped
# or suppressed keys never leak the original physical key.
# Set to False (or pass --no-grab) only when debugging.
GRAB_DEVICES: bool = True

# Emit desktop notifications via `notify-send` when toggling modes or reloading.
NOTIFY_SEND: bool = True

# Automatically reload config.py when saved on disk (disable with --no-watch).
AUTO_RELOAD: bool = True
RELOAD_INTERVAL_SEC: float = 1.0

# Default profile active whenever no per-window profile matches.
GLOBAL_PROFILE = ProfileConfig(
    name="global",
    # Example global remaps and inline macros (empty by default so your keyboard
    # behaves normally until you add your own bindings):
    # key_remaps={
    #     "capslock": "esc",
    # },
    # macro_bindings={
    #     "f9": [
    #         tap("r"),
    #         sleep(0.5),
    #         click("lbutton"),
    #         rand_sleep(0.3, 0.6),
    #     ],
    # },
    key_remaps={},
    suppressed_keys=(),
    macro_bindings={},
    pause_open_keys=(),
    pause_close_keys=(),
    autoclicker=None,
)

# Per-window profiles checked in order; the first matching profile wins.
WINDOW_PROFILES: tuple[ProfileConfig, ...] = (
    # Example profile demonstrating window matching, remaps, pause keys, macros,
    # and rapid-fire rules. Customize or replace for any app (games, editors, browsers).
    ProfileConfig(
        name="example-game",
        matcher=WindowMatcher(
            title_substrings=("sober", "roblox"),
            class_substrings=("sober",),
        ),
        key_remaps={
            # Replace targets with your desired keys:
            "t": "t",
            "e": "e",
            "c": "c",
            "n": "n",
            "z": "z",
        },
        macro_bindings={
            "r": "macro_r",
            "x": "macro_x",
        },
        pause_open_keys=("slash", "enter"),
        pause_close_keys=("enter", "esc"),
        autoclicker=AutoclickerRule(
            enabled=True,
            toggle_keys=("xbutton2", "mbutton"),
            trigger_key="lbutton",
            cps=14.0,
            cps_jitter=0.0,
            notify=True,
            consume_toggle=False,
        ),
    ),
)
