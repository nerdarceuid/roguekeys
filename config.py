"""User-editable configuration for the Wayland Macro & Autoclicker Daemon."""

from __future__ import annotations

from dataclasses import dataclass, field
from evdev import ecodes

VIRTUAL_DEVICE_NAME: str = "wayland-macro-daemon-uinput"

# Case-insensitive substrings matched against `kdotool getactivewindow getwindowname`.
TARGET_WINDOW_KEYWORDS: tuple[str, ...] = ("sober", "roblox")
WINDOW_POLL_INTERVAL_SEC: float = 0.25


@dataclass(frozen=True)
class AutoclickerConfig:
    """Configuration for the rapid-click module."""

    toggle_keys: tuple[int, ...] = (ecodes.BTN_EXTRA, ecodes.BTN_MIDDLE)
    trigger_key: int = ecodes.BTN_LEFT
    cps: float = 14.0
    notify: bool = True


@dataclass(frozen=True)
class RemapperConfig:
    """Configuration for window-scoped key remaps and macro triggers."""

    suspend_key: int = ecodes.KEY_F3
    chat_open_keys: tuple[int, ...] = (ecodes.KEY_SLASH, ecodes.KEY_ENTER)
    chat_close_keys: tuple[int, ...] = (ecodes.KEY_ENTER, ecodes.KEY_ESC)
    # Placeholder single-key remaps (source_keycode -> target_keycode).
    # Replace targets with your desired evdev.ecodes.KEY_* values.
    key_remaps: dict[int, int] = field(
        default_factory=lambda: {
            ecodes.KEY_T: ecodes.KEY_T,
            ecodes.KEY_E: ecodes.KEY_E,
            ecodes.KEY_C: ecodes.KEY_C,
            ecodes.KEY_N: ecodes.KEY_N,
            ecodes.KEY_Z: ecodes.KEY_Z,
        }
    )
    macro_triggers: tuple[int, ...] = (ecodes.KEY_R, ecodes.KEY_X)


AUTOCLICKER = AutoclickerConfig()
REMAPPER = RemapperConfig()
