"""Key code and modifier chord resolution and validation helpers."""

from __future__ import annotations

from dataclasses import dataclass

from evdev import ecodes

KeySpec = int | str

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
    "plus": "KEY_KPPLUS",
    "minus": "KEY_MINUS",
    "equal": "KEY_EQUAL",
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

# Canonical modifier token -> (family, accepted physical codes, default virtual key to emit).
MODIFIER_SPECS: dict[str, tuple[str, tuple[int, ...], int]] = {
    "ctrl": ("ctrl", (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL), ecodes.KEY_LEFTCTRL),
    "lctrl": ("ctrl", (ecodes.KEY_LEFTCTRL,), ecodes.KEY_LEFTCTRL),
    "rctrl": ("ctrl", (ecodes.KEY_RIGHTCTRL,), ecodes.KEY_RIGHTCTRL),
    "shift": ("shift", (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT), ecodes.KEY_LEFTSHIFT),
    "lshift": ("shift", (ecodes.KEY_LEFTSHIFT,), ecodes.KEY_LEFTSHIFT),
    "rshift": ("shift", (ecodes.KEY_RIGHTSHIFT,), ecodes.KEY_RIGHTSHIFT),
    "alt": ("alt", (ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT), ecodes.KEY_LEFTALT),
    "lalt": ("alt", (ecodes.KEY_LEFTALT,), ecodes.KEY_LEFTALT),
    "ralt": ("alt", (ecodes.KEY_RIGHTALT,), ecodes.KEY_RIGHTALT),
    "super": ("super", (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA), ecodes.KEY_LEFTMETA),
    "lsuper": ("super", (ecodes.KEY_LEFTMETA,), ecodes.KEY_LEFTMETA),
    "rsuper": ("super", (ecodes.KEY_RIGHTMETA,), ecodes.KEY_RIGHTMETA),
}

_MODIFIER_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "lcontrol": "lctrl",
    "rcontrol": "rctrl",
    "key_leftctrl": "lctrl",
    "key_rightctrl": "rctrl",
    "key_leftshift": "lshift",
    "key_rightshift": "rshift",
    "key_leftalt": "lalt",
    "key_rightalt": "ralt",
    "meta": "super",
    "win": "super",
    "lmeta": "lsuper",
    "rmeta": "rsuper",
    "lwin": "lsuper",
    "rwin": "rsuper",
    "key_leftmeta": "lsuper",
    "key_rightmeta": "rsuper",
}

ALL_MODIFIER_CODES: frozenset[int] = frozenset(
    code for _, codes, _ in MODIFIER_SPECS.values() for code in codes
)

MODIFIER_FAMILY_CODES: dict[str, tuple[int, ...]] = {
    "ctrl": (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL),
    "shift": (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT),
    "alt": (ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT),
    "super": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
}


@dataclass(frozen=True)
class KeyChord:
    """Represents a key press optionally combined with one or more modifiers."""

    modifiers: frozenset[str]
    key: int

    def referenced_key_codes(self) -> set[int]:
        """Return all EV_KEY codes referenced by this chord (trigger + modifiers)."""
        codes = {self.key}
        for mod in self.modifiers:
            _, accepted, _ = MODIFIER_SPECS[mod]
            codes.update(accepted)
        return codes

    def virtual_modifier_codes(self) -> tuple[int, ...]:
        """Return the ordered virtual EV_KEY codes to press when emitting this chord."""
        return tuple(sorted(MODIFIER_SPECS[mod][2] for mod in self.modifiers))

    def matches_held_modifiers(self, held_keys: set[int]) -> bool:
        """Return True if held_keys satisfies all chord modifiers without extra modifier families."""
        required_families: set[str] = set()
        for mod in self.modifiers:
            family, accepted, _ = MODIFIER_SPECS[mod]
            required_families.add(family)
            if not any(code in held_keys for code in accepted):
                return False

        for family, family_codes in MODIFIER_FAMILY_CODES.items():
            if family not in required_families and any(code in held_keys for code in family_codes):
                return False

        return True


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


def _normalize_modifier_token(token: str) -> str:
    """Normalize a modifier string into a canonical MODIFIER_SPECS key."""
    cleaned = token.strip().lower()
    canonical = _MODIFIER_ALIASES.get(cleaned, cleaned)
    if canonical not in MODIFIER_SPECS:
        raise ValueError(f"Unknown modifier {token!r} in key chord.")
    return canonical


def resolve_chord(spec: int | str) -> KeyChord:
    """Resolve a key or modifier+key string (e.g. 'ctrl+alt+k') into a KeyChord.

    Raises:
        ValueError: If the chord syntax, modifier, or trigger key is invalid.
    """
    if isinstance(spec, (int, bool)) or (isinstance(spec, str) and "+" not in spec):
        return KeyChord(modifiers=frozenset(), key=resolve_key(spec))

    if not isinstance(spec, str):
        raise ValueError(f"Invalid key chord specification: {spec!r}")

    parts = [part.strip() for part in spec.split("+")]
    if len(parts) < 2 or any(not part for part in parts):
        raise ValueError(f"Invalid key chord syntax: {spec!r}")

    *mod_tokens, trigger_token = parts
    modifiers: set[str] = set()
    seen_families: set[str] = set()
    for token in mod_tokens:
        mod = _normalize_modifier_token(token)
        family = MODIFIER_SPECS[mod][0]
        if family in seen_families:
            raise ValueError(f"Duplicate modifier family {family!r} in chord {spec!r}.")
        seen_families.add(family)
        modifiers.add(mod)

    # Disallow modifier-only chords like 'ctrl+shift'.
    trigger_norm = trigger_token.lower()
    if trigger_norm in MODIFIER_SPECS or trigger_norm in _MODIFIER_ALIASES:
        raise ValueError(f"Chord {spec!r} must end with a non-modifier trigger key.")

    trigger_code = resolve_key(trigger_token)
    return KeyChord(modifiers=frozenset(modifiers), key=trigger_code)


def key_name(code: int) -> str:
    """Return a readable name for an EV_KEY code."""
    entry = ecodes.bytype[ecodes.EV_KEY].get(code)
    if isinstance(entry, str):
        return entry
    if isinstance(entry, list) and entry:
        return str(entry[0])
    return f"KEY_CODE_{code}"
