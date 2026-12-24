"""Profile-aware key & chord remapper with modifier tracking and grab pass-through."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from evdev import InputEvent, UInput, ecodes

from macro_daemon.devices import forward_event, safe_write_key
from macro_daemon.keys import ALL_MODIFIER_CODES, KeyChord
from macro_daemon.macros import MacroRunner
from macro_daemon.profiles import ResolvedProfile

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ActiveRemap:
    """Tracks virtual keys/modifiers pressed by an active remap so release restores cleanly."""

    target_key: int
    added_mods: tuple[int, ...]
    restore_mods: tuple[int, ...]


class Remapper:
    """Applies active profile remaps, chords, suppression, macros, suspend, and pause rules."""

    def __init__(
        self,
        uinput: UInput,
        profile: ResolvedProfile,
        macro_runner: MacroRunner,
        pressed_keys: set[int],
        suspend_chord: KeyChord | None = None,
        grab_enabled: bool = True,
        on_suspend_change: Callable[[bool], None] | None = None,
    ) -> None:
        self._uinput = uinput
        self._profile = profile
        self._macro_runner = macro_runner
        self._pressed_keys = pressed_keys
        self._suspend_chord = suspend_chord or KeyChord(frozenset(), ecodes.KEY_F3)
        self._grab_enabled = grab_enabled
        self._on_suspend_change = on_suspend_change

        self._suspended = False
        self._in_pause = False
        # Tracks physical keys currently held down for modifier chord matching.
        self._physical_pressed: set[int] = set()
        # Tracks source trigger key -> active remap state so releases never stick.
        self._active_remaps: dict[int, _ActiveRemap] = {}
        # Tracks physical keys whose press was swallowed (macros, suppressed keys, suspend key).
        self._suppressed_held: set[int] = set()

    @property
    def profile(self) -> ResolvedProfile:
        """Return the currently active profile."""
        return self._profile

    @property
    def suspended(self) -> bool:
        """Return True when globally suspended via the suspend hotkey."""
        return self._suspended

    @property
    def in_pause(self) -> bool:
        """Return True when paused because a profile pause-open key was pressed (e.g. chat)."""
        return self._in_pause

    @property
    def active_modifiers(self) -> frozenset[int]:
        """Return currently held physical modifier key codes."""
        return frozenset(self._physical_pressed & ALL_MODIFIER_CODES)

    def set_suspend_chord(self, suspend_chord: KeyChord) -> None:
        """Update the global suspend hotkey (e.g. after config hot-reload)."""
        self._suspend_chord = suspend_chord

    def set_suspended(self, suspended: bool) -> None:
        """Set suspend state explicitly (e.g. from the GUI tray toggle)."""
        if self._suspended == suspended:
            return
        self._suspended = suspended
        self._in_pause = False
        LOGGER.info("Daemon %s", "SUSPENDED" if self._suspended else "ACTIVE")
        if self._on_suspend_change is not None:
            self._on_suspend_change(self._suspended)

    def toggle_suspended(self) -> bool:
        """Toggle suspend state and return the new suspended value."""
        self.set_suspended(not self._suspended)
        return self._suspended

    def set_profile(self, profile: ResolvedProfile) -> None:
        """Switch or refresh the active profile cleanly."""
        changed_name = profile.name != self._profile.name
        self._profile = profile
        if changed_name or not (profile.pause_open_keys or profile.pause_close_keys):
            self._in_pause = False

    def _sync_uinput(self) -> None:
        """Flush pending UInput events safely."""
        try:
            self._uinput.syn()
        except OSError as exc:
            LOGGER.debug("Failed to sync UInput: %s", exc)

    def _passthrough_key(self, code: int, value: int) -> None:
        """Forward an unmapped key event when device grabbing is active."""
        if not self._grab_enabled:
            return
        if safe_write_key(self._uinput, code, value, syn=True):
            if value == 1:
                self._pressed_keys.add(code)
            elif value == 0:
                self._pressed_keys.discard(code)

    def _release_virtual_modifiers(self, keep: set[int] | None = None) -> tuple[int, ...]:
        """Temporarily release held virtual modifiers not in `keep`, returning released codes."""
        keep_set = keep or set()
        released: list[int] = []
        for mod_code in sorted(self._pressed_keys & ALL_MODIFIER_CODES):
            if mod_code in keep_set:
                continue
            if safe_write_key(self._uinput, mod_code, 0, syn=False):
                self._pressed_keys.discard(mod_code)
                released.append(mod_code)
        return tuple(released)

    def _release_active_remap(self, source_code: int) -> None:
        """Release a remap target key and restore any masked physical modifiers still held."""
        active = self._active_remaps.pop(source_code)
        safe_write_key(self._uinput, active.target_key, 0, syn=False)
        self._pressed_keys.discard(active.target_key)

        for mod_code in active.added_mods:
            if mod_code not in self._physical_pressed:
                safe_write_key(self._uinput, mod_code, 0, syn=False)
                self._pressed_keys.discard(mod_code)

        for mod_code in active.restore_mods:
            if mod_code in self._physical_pressed and mod_code not in self._pressed_keys:
                if safe_write_key(self._uinput, mod_code, 1, syn=False):
                    self._pressed_keys.add(mod_code)

        self._sync_uinput()

    def _match_binding(
        self,
        code: int,
        held_mods: set[int],
    ) -> tuple[str, KeyChord] | None:
        """Find the highest-specificity matching binding for (code, held_mods)."""
        profile = self._profile
        candidates: list[tuple[int, int, str, KeyChord]] = []

        for chord in profile.macro_bindings:
            if chord.key == code and chord.matches_held_modifiers(held_mods):
                candidates.append((len(chord.modifiers), 3, "macro", chord))

        for chord in profile.suppressed_keys:
            if chord.key == code and chord.matches_held_modifiers(held_mods):
                candidates.append((len(chord.modifiers), 2, "suppress", chord))

        for chord in profile.key_remaps:
            if chord.key == code and chord.matches_held_modifiers(held_mods):
                candidates.append((len(chord.modifiers), 1, "remap", chord))

        if not candidates:
            return None

        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        _, _, kind, best_chord = candidates[0]
        return kind, best_chord

    def _activate_remap(self, source_code: int, target_chord: KeyChord) -> None:
        """Emit a target key or chord press, masking conflicting physical modifiers."""
        desired_mods = set(target_chord.virtual_modifier_codes())
        restore_mods = self._release_virtual_modifiers(keep=desired_mods)

        added_mods: list[int] = []
        for mod_code in sorted(desired_mods):
            if mod_code not in self._pressed_keys:
                if safe_write_key(self._uinput, mod_code, 1, syn=False):
                    self._pressed_keys.add(mod_code)
                    added_mods.append(mod_code)

        if safe_write_key(self._uinput, target_chord.key, 1, syn=False):
            self._pressed_keys.add(target_chord.key)

        self._sync_uinput()
        self._active_remaps[source_code] = _ActiveRemap(
            target_key=target_chord.key,
            added_mods=tuple(added_mods),
            restore_mods=restore_mods,
        )

    def handle_event(self, event: InputEvent) -> bool:
        """Process a raw input event.

        Returns True if the event was consumed/remapped/suppressed, or False if
        it was passed through (or left untouched when not grabbing).
        """
        if event.type != ecodes.EV_KEY:
            if self._grab_enabled:
                forward_event(self._uinput, event)
            return False

        code = event.code
        value = event.value

        if value == 1:
            self._physical_pressed.add(code)
        elif value == 0:
            self._physical_pressed.discard(code)

        # 1. Always release/repeat active remapped keys using their recorded state.
        if code in self._active_remaps and value in (0, 2):
            if value == 0:
                self._release_active_remap(code)
            else:
                target_key = self._active_remaps[code].target_key
                safe_write_key(self._uinput, target_key, 2, syn=True)
            return True

        # 2. Always swallow release/repeat of keys whose press was suppressed.
        if code in self._suppressed_held and value in (0, 2):
            if value == 0:
                self._suppressed_held.discard(code)
            return True

        held_mods = (self._physical_pressed - {code}) & ALL_MODIFIER_CODES

        # 3. Global suspend/resume hotkey (supports single keys or chords).
        if (
            value == 1
            and code == self._suspend_chord.key
            and self._suspend_chord.matches_held_modifiers(held_mods)
        ):
            self._suspended = not self._suspended
            self._in_pause = False
            LOGGER.info("Daemon %s", "SUSPENDED" if self._suspended else "ACTIVE")
            if self._on_suspend_change is not None:
                self._on_suspend_change(self._suspended)
            if self._suspend_chord.modifiers:
                if self._release_virtual_modifiers():
                    self._sync_uinput()
            if self._grab_enabled:
                self._suppressed_held.add(code)
            return True

        # 4. When globally suspended, pass everything straight through.
        if self._suspended:
            self._passthrough_key(code, value)
            return False

        profile = self._profile

        # 5. Per-profile pause/resume toggle (e.g. chat open/close).
        # Pause/resume keys themselves are always passed through so the app sees them.
        if value == 1:
            if not self._in_pause and code in profile.pause_open_keys:
                self._in_pause = True
                LOGGER.debug("Profile %r paused (open key=%s)", profile.name, code)
                self._passthrough_key(code, value)
                return False
            if self._in_pause and code in profile.pause_close_keys:
                self._in_pause = False
                LOGGER.debug("Profile %r resumed (close key=%s)", profile.name, code)
                self._passthrough_key(code, value)
                return False

        if self._in_pause:
            self._passthrough_key(code, value)
            return False

        # 6. Match highest-specificity macro, suppress, or remap binding on key press.
        if value == 1:
            matched = self._match_binding(code, held_mods)
            if matched is not None:
                kind, src_chord = matched
                if kind == "macro":
                    if src_chord.modifiers:
                        if self._release_virtual_modifiers():
                            self._sync_uinput()
                    self._macro_runner.trigger(
                        profile.macro_bindings[src_chord],
                        binding_key=f"{profile.name}:{src_chord.key}:{sorted(src_chord.modifiers)}",
                    )
                    if self._grab_enabled:
                        self._suppressed_held.add(code)
                    return True

                if kind == "suppress":
                    if self._grab_enabled:
                        self._suppressed_held.add(code)
                    return True

                if kind == "remap":
                    target_chord = profile.key_remaps[src_chord]
                    if target_chord != src_chord:
                        self._activate_remap(code, target_chord)
                        return True

        # 7. Unmapped event: pass through when grabbing.
        self._passthrough_key(code, value)
        return False
