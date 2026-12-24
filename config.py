"""User-editable configuration for RogueKeys (Wayland AutoHotkey Daemon).

Where RogueKeys looks for this file (in priority order):
  1. Explicit CLI flag:  --config /path/to/config.py
  2. User XDG config:    ~/.config/roguekeys/config.py  (recommended for personal bindings)
  3. Repository default: ./config.py                    (this template)

Tip: Copy this file to ~/.config/roguekeys/config.py so your personal
keybinds stay private and aren't overwritten by git pulls.

Key & Chord Syntax:
  - Single keys (case-insensitive):
      "a".."z", "0".."9", "f1".."f24", "esc", "enter", "space", "tab",
      "backspace", "capslock", "slash", "semicolon", "equal", "minus",
      "up", "down", "left", "right", "home", "end", "pgup", "pgdn"
  - Mouse buttons:
      "lbutton" (left), "rbutton" (right), "mbutton" (middle),
      "xbutton1" (Mouse4 / Side), "xbutton2" (Mouse5 / Extra)
  - Modifier chords (combine with "+"):
      "ctrl+h", "ctrl+alt+k", "shift+space", "super+enter", "lctrl+c"
      Generic modifiers ("ctrl", "shift", "alt", "super") match either side;
      use "lctrl"/"rctrl", "lshift"/"rshift", "lalt"/"ralt", "lsuper"/"rsuper"
      for side-specific matching.
  - Raw evdev constants also work: ecodes.KEY_A, ecodes.BTN_EXTRA, etc.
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
    OverlayConfig,
    ProfileConfig,
    WindowMatcher,
)

# Name of the virtual UInput device created by RogueKeys (used to prevent feedback loops).
VIRTUAL_DEVICE_NAME: str = "wayland-macro-daemon-uinput"

# How often (seconds) kdotool checks the active Wayland window title and class.
WINDOW_POLL_INTERVAL_SEC: float = 0.25

# Global hotkey to suspend/resume all remaps, macros, and rapid-fire rules.
# Supports single keys ("f3") or modifier chords ("ctrl+alt+f3").
SUSPEND_KEY: int | str = "f3"

# Exclusively grab physical keyboards/mice and forward unmapped events via UInput.
# Keep True so remapped/suppressed keys don't also send the original physical key.
# Set to False (or pass --no-grab) only when debugging.
GRAB_DEVICES: bool = True

# Emit desktop notifications via `notify-send` when toggling modes or reloading.
NOTIFY_SEND: bool = True

# Automatically reload config.py when saved on disk (disable with --no-watch).
AUTO_RELOAD: bool = True
RELOAD_INTERVAL_SEC: float = 1.0

# ---------------------------------------------------------------------------
# Floating Status Overlay (--gui mode)
# ---------------------------------------------------------------------------
# Shows a frameless, always-on-top, click-through indicator on screen.
# - Use on_image / off_image for custom images (e.g. "~/Pictures/on.png"),
#   or leave both None for a plain-text colored badge.
# - anchor options: "right-center", "left-center", "top-left", "top-right",
#   "bottom-left", "bottom-right", or an explicit (x, y) pixel tuple.
OVERLAY = OverlayConfig(
    enabled=True,
    width=100,
    height=100,
    anchor="right-center",
    margin=0,
    on_image=None,
    off_image=None,
    on_color="#22c55e",
    off_color="#ef4444",
    show_when_off=True,
)

# ---------------------------------------------------------------------------
# Global Default Profile (active whenever no window profile matches)
# ---------------------------------------------------------------------------
GLOBAL_PROFILE = ProfileConfig(
    name="global",
    # Single-key or chord remaps:
    #   "capslock": "esc"          -> tap CapsLock as Escape
    #   "ctrl+h": "left"           -> Ctrl+H acts as Left Arrow
    #   "f8": "ctrl+c"             -> F8 sends Ctrl+C
    key_remaps={},
    # Keys/chords to block completely (e.g. ("capslock", "alt+f4")):
    suppressed_keys=(),
    # Inline AHK-style macro sequences or named functions from macros.py:
    #   "f9": [
    #       tap("r"),                  # tap key or chord ("ctrl+c")
    #       sleep(0.5),                # fixed delay (seconds)
    #       click("lbutton", count=2), # mouse clicks
    #       rand_sleep(0.3, 0.6),      # randomized delay between 0.3s and 0.6s
    #       hold("w", 0.25),           # hold key for 0.25s
    #       repeat(3, tap("space")),   # repeat actions 3 times
    #   ],
    macro_bindings={},
    # Keys that pause remaps/macros (e.g. opening chat) and resume them:
    pause_open_keys=(),
    pause_close_keys=(),
    # Optional global rapid-fire / autoclicker rule:
    # autoclicker=AutoclickerRule(
    #     enabled=True,
    #     toggle_keys=("xbutton2", "mbutton"),  # buttons/keys that toggle ON/OFF
    #     trigger_key="lbutton",                # held button/key that rapid-clicks
    #     cps=14.0,                             # clicks per second
    #     cps_jitter=2.0,                       # randomize within [cps - jitter, cps + jitter]
    #     hold_delay_sec=0.12,                  # >0: short taps stay single clicks; hold starts loop
    #     notify=True,
    #     consume_toggle=False,                 # True suppresses toggle button from reaching apps
    # ),
    autoclicker=None,
)

# ---------------------------------------------------------------------------
# Per-Window Profiles (checked in order; first match wins)
# ---------------------------------------------------------------------------
# Inspect any window's title and class on KDE Plasma Wayland with:
#   kdotool getactivewindow getwindowname
#   kdotool getactivewindow getwindowclassname
WINDOW_PROFILES: tuple[ProfileConfig, ...] = (
    ProfileConfig(
        name="example-game",
        matcher=WindowMatcher(
            title_substrings=("sober", "roblox"),
            class_substrings=("sober",),
            # Regex patterns are also supported:
            # title_regex=r"minecraft|terraria",
        ),
        key_remaps={
            # Example placeholders (replace with your own bindings):
            "t": "t",
            "e": "e",
        },
        macro_bindings={
            # Supports named Python macros in macros.py OR inline action lists:
            "r": "macro_r",
            "x": "macro_x",
        },
        # Pause remaps/macros when opening in-game chat, resume on Esc/Enter:
        pause_open_keys=("slash", "enter"),
        pause_close_keys=("esc", "enter"),
        autoclicker=AutoclickerRule(
            enabled=True,
            toggle_keys=("xbutton2", "mbutton"),
            trigger_key="lbutton",
            cps=14.0,
            cps_jitter=0.0,
            hold_delay_sec=0.0,
            notify=True,
            consume_toggle=False,
        ),
    ),
)
