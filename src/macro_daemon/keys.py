"""Key code resolution and validation helpers for user-friendly configs."""

from __future__ import annotations

from evdev import ecodes

_EXCLUDED_KEY_NAMES = frozenset({"KEY_RESERVED", "KEY_MAX", "KEY_CNT"})

VALID_EV_KEYS: frozenset[int] = frozenset(
    code
    for code in ecodes.bytype[ecodes.EV_KEY]
    if isinstance(code, int)
    and code > 0
    and not (
        isinstance(ecodes.bytype[ecodes.EV_KEY][code], str)
        and ecodes.bytype[ecodes.EV_KEY][code] in _EXCLUDED_KEY_NAMES
    )
)

# Common AutoHotkey-style and human-friendly aliases mapped to evdev ecode names.
KEY_ALIASES: dict[str, str] = {
    "esc": "KEY_ESC",
    "escape": "KEY_ESC",
    "enter": "KEY_ENTER",
    "return": "KEY_ENTER",
    "space": "KEY_SPACE",
    "tab": "KEY_TAB",
    "backspace": "KEY_BACKSPACE",
    "bs": "KEY_BACKSPACE",
    "del": "KEY_DELETE",
    "delete": "KEY_DELETE",
    "ins": "KEY_INSERT",
    "insert": "KEY_INSERT",
    "capslock": "KEY_CAPSLOCK",
    "caps": "KEY_CAPSLOCK",
    "slash": "KEY_SLASH",
    "backslash": "KEY_BACKSLASH",
    "up": "KEY_UP",
    "down": "KEY_DOWN",
    "left": "KEY_LEFT",
    "right": "KEY_RIGHT",
    "home": "KEY_HOME",
    "end": "KEY_END",
    "pgup": "KEY_PAGEUP",
    "pageup": "KEY_PAGEUP",
    "pgdn": "KEY_PAGEDOWN",
    "pagedown": "KEY_PAGEDOWN",
    "lctrl": "KEY_LEFTCTRL",
    "rctrl": "KEY_RIGHTCTRL",
    "ctrl": "KEY_LEFTCTRL",
    "lshift": "KEY_LEFTSHIFT",
    "rshift": "KEY_RIGHTSHIFT",
    "shift": "KEY_LEFTSHIFT",
    "lalt": "KEY_LEFTALT",
    "ralt": "KEY_RIGHTALT",
    "alt": "KEY_LEFTALT",
    "super": "KEY_LEFTMETA",
    "meta": "KEY_LEFTMETA",
    "lmeta": "KEY_LEFTMETA",
    "rmeta": "KEY_RIGHTMETA",
    "lwin": "KEY_LEFTMETA",
    "rwin": "KEY_RIGHTMETA",
    "lbutton": "BTN_LEFT",
    "mouse_left": "BTN_LEFT",
    "rbutton": "BTN_RIGHT",
    "mouse_right": "BTN_RIGHT",
    "mbutton": "BTN_MIDDLE",
    "mouse_middle": "BTN_MIDDLE",
    "xbutton1": "BTN_SIDE",
    "mouse_side": "BTN_SIDE",
    "mouse4": "BTN_SIDE",
    "xbutton2": "BTN_EXTRA",
    "mouse_extra": "BTN_EXTRA",
    "mouse5": "BTN_EXTRA",
}


def is_valid_ev_key(code: int) -> bool:
    """Return True if code is a valid EV_KEY keyboard or mouse button code."""
    return isinstance(code, int) and not isinstance(code, bool) and code in VALID_EV_KEYS


def resolve_key(key: int | str) -> int:
    """Resolve an evdev key int or human-friendly string name to an EV_KEY code.

    Raises:
        ValueError: If the key name or code is invalid.
    """
    if isinstance(key, bool):
        raise ValueError(f"Invalid key value (bool): {key!r}")

    if isinstance(key, int):
        if not is_valid_ev_key(key):
            raise ValueError(f"Unknown or unsupported EV_KEY code: {key}")
        return key

    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"Invalid key specification: {key!r}")

    normalized = key.strip().lower()
    if normalized in KEY_ALIASES:
        target_name = KEY_ALIASES[normalized]
    else:
        upper = normalized.upper()
        if upper.startswith(("KEY_", "BTN_")):
            target_name = upper
        else:
            target_name = f"KEY_{upper}"

    code = ecodes.ecodes.get(target_name)
    if not isinstance(code, int) or not is_valid_ev_key(code):
        raise ValueError(f"Unknown key name {key!r} (resolved to {target_name!r})")
    return code


def key_name(code: int) -> str:
    """Return a readable name for an EV_KEY code."""
    entry = ecodes.bytype[ecodes.EV_KEY].get(code)
    if isinstance(entry, str):
        return entry
    if isinstance(entry, list) and entry:
        return str(entry[0])
    return f"KEY_CODE_{code}"
