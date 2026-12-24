"""Profile schema, window matching, and configuration validation."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from macro_daemon.keys import KeyChord, KeySpec, resolve_chord, resolve_key
from macro_daemon.macros import MacroAction, ResolvedMacroSequence, resolve_macro_sequence


@dataclass(frozen=True)
class WindowMatcher:
    """Matches an active Wayland window by title and/or window class."""

    title_substrings: tuple[str, ...] = ()
    title_regex: str | None = None
    class_substrings: tuple[str, ...] = ()
    class_regex: str | None = None

    @property
    def is_empty(self) -> bool:
        """Return True if no matching rules are defined."""
        return not (
            self.title_substrings
            or self.title_regex
            or self.class_substrings
            or self.class_regex
        )


VALID_OVERLAY_ANCHORS = frozenset(
    {
        "right-center",
        "left-center",
        "top-left",
        "top-right",
        "bottom-left",
        "bottom-right",
    }
)


@dataclass(frozen=True)
class OverlayConfig:
    """Configuration for the optional floating PyQt6 status overlay."""

    enabled: bool = True
    width: int = 100
    height: int = 100
    anchor: str | tuple[int, int] = "right-center"
    margin: int = 10
    on_image: str | None = None
    off_image: str | None = None
    on_color: str = "#22c55e"
    off_color: str = "#ef4444"
    show_when_off: bool = True


def validate_overlay_config(overlay: OverlayConfig) -> OverlayConfig:
    """Validate an OverlayConfig instance."""
    if isinstance(overlay.width, bool) or not isinstance(overlay.width, int) or overlay.width <= 0:
        raise ValueError(f"Overlay width must be > 0 (got {overlay.width!r}).")
    if isinstance(overlay.height, bool) or not isinstance(overlay.height, int) or overlay.height <= 0:
        raise ValueError(f"Overlay height must be > 0 (got {overlay.height!r}).")
    if isinstance(overlay.margin, bool) or not isinstance(overlay.margin, int) or overlay.margin < 0:
        raise ValueError(f"Overlay margin must be >= 0 (got {overlay.margin!r}).")

    if isinstance(overlay.anchor, str):
        if overlay.anchor not in VALID_OVERLAY_ANCHORS:
            raise ValueError(
                f"Overlay anchor {overlay.anchor!r} must be one of {sorted(VALID_OVERLAY_ANCHORS)} "
                "or an (x, y) tuple."
            )
    elif (
        isinstance(overlay.anchor, tuple)
        and len(overlay.anchor) == 2
        and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in overlay.anchor)
    ):
        pass
    else:
        raise ValueError(f"Invalid overlay anchor: {overlay.anchor!r}")

    for color_field, color_val in (("on_color", overlay.on_color), ("off_color", overlay.off_color)):
        if not isinstance(color_val, str) or not color_val.strip():
            raise ValueError(f"Overlay {color_field} must be a non-empty color string.")

    return overlay


def compute_overlay_position(
    screen_width: int,
    screen_height: int,
    overlay: OverlayConfig,
) -> tuple[int, int]:
    """Compute top-left (x, y) coordinates for the overlay on a screen."""
    w, h, m = overlay.width, overlay.height, overlay.margin
    anchor = overlay.anchor

    if isinstance(anchor, tuple):
        return max(0, anchor[0]), max(0, anchor[1])
    if anchor == "right-center":
        return max(0, screen_width - w - m), max(0, (screen_height - h) // 2)
    if anchor == "left-center":
        return max(0, m), max(0, (screen_height - h) // 2)
    if anchor == "top-left":
        return max(0, m), max(0, m)
    if anchor == "top-right":
        return max(0, screen_width - w - m), max(0, m)
    if anchor == "bottom-left":
        return max(0, m), max(0, screen_height - h - m)
    if anchor == "bottom-right":
        return max(0, screen_width - w - m), max(0, screen_height - h - m)
    raise ValueError(f"Unsupported overlay anchor: {anchor!r}")


@dataclass(frozen=True)
class AutoclickerRule:
    """User-editable rapid-click / rapid-fire rule."""

    enabled: bool = True
    toggle_keys: tuple[KeySpec, ...] = ("xbutton2", "mbutton")
    trigger_key: KeySpec = "lbutton"
    cps: float = 14.0
    cps_jitter: float = 0.0
    hold_delay_sec: float = 0.0
    notify: bool = True
    consume_toggle: bool = False


@dataclass(frozen=True)
class ProfileConfig:
    """User-editable profile defining key/chord remaps, suppression, macros, and pause keys."""

    name: str
    matcher: WindowMatcher = field(default_factory=WindowMatcher)
    key_remaps: dict[KeySpec, KeySpec] = field(default_factory=dict)
    suppressed_keys: tuple[KeySpec, ...] = ()
    macro_bindings: dict[KeySpec, str | Sequence[MacroAction]] = field(default_factory=dict)
    pause_open_keys: tuple[KeySpec, ...] = ()
    pause_close_keys: tuple[KeySpec, ...] = ()
    autoclicker: AutoclickerRule | None = None


@dataclass(frozen=True)
class CompiledMatcher:
    """Validated and pre-compiled window matcher."""

    title_substrings: tuple[str, ...]
    title_pattern: re.Pattern[str] | None
    class_substrings: tuple[str, ...]
    class_pattern: re.Pattern[str] | None

    def matches(self, title: str, window_class: str = "") -> bool:
        """Return True if title or class matches any configured rule."""
        lower_title = title.lower()
        lower_class = window_class.lower()

        if any(sub in lower_title for sub in self.title_substrings):
            return True
        if self.title_pattern is not None and self.title_pattern.search(title):
            return True
        if any(sub in lower_class for sub in self.class_substrings):
            return True
        if self.class_pattern is not None and self.class_pattern.search(window_class):
            return True
        return False


@dataclass(frozen=True)
class ResolvedAutoclickerRule:
    """Validated autoclicker rule with resolved EV_KEY codes."""

    enabled: bool
    toggle_keys: frozenset[int]
    trigger_key: int
    cps: float
    cps_jitter: float
    hold_delay_sec: float
    notify: bool
    consume_toggle: bool


@dataclass(frozen=True)
class ResolvedProfile:
    """Validated profile with all keys and chords resolved to KeyChord / EV_KEY codes."""

    name: str
    is_global: bool
    matcher: CompiledMatcher | None
    key_remaps: dict[KeyChord, KeyChord]
    suppressed_keys: frozenset[KeyChord]
    macro_bindings: dict[KeyChord, str | ResolvedMacroSequence]
    pause_open_keys: frozenset[int]
    pause_close_keys: frozenset[int]
    autoclicker: ResolvedAutoclickerRule | None

    def all_referenced_key_codes(self) -> set[int]:
        """Return all EV_KEY codes referenced by this profile's bindings."""
        codes: set[int] = set()
        for src, dst in self.key_remaps.items():
            codes.update(src.referenced_key_codes())
            codes.update(dst.referenced_key_codes())
        for chord in self.suppressed_keys:
            codes.update(chord.referenced_key_codes())
        for chord, binding in self.macro_bindings.items():
            codes.update(chord.referenced_key_codes())
            if isinstance(binding, ResolvedMacroSequence):
                codes.update(binding.referenced_key_codes())
        codes.update(self.pause_open_keys)
        codes.update(self.pause_close_keys)
        if self.autoclicker is not None:
            codes.update(self.autoclicker.toggle_keys)
            codes.add(self.autoclicker.trigger_key)
        return codes


def _compile_pattern(pattern: str | None, field_name: str, profile_name: str) -> re.Pattern[str] | None:
    """Compile an optional case-insensitive regex pattern."""
    if pattern is None:
        return None
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"Profile {profile_name!r}: {field_name} must be a non-empty string.")
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Profile {profile_name!r}: invalid {field_name} {pattern!r}: {exc}") from exc


def _resolve_autoclicker(rule: AutoclickerRule | None, profile_name: str) -> ResolvedAutoclickerRule | None:
    """Validate and resolve an optional autoclicker rule."""
    if rule is None:
        return None
    if isinstance(rule.cps, bool) or rule.cps <= 0:
        raise ValueError(f"Profile {profile_name!r}: autoclicker cps must be > 0 (got {rule.cps!r}).")
    if isinstance(rule.cps_jitter, bool) or rule.cps_jitter < 0:
        raise ValueError(
            f"Profile {profile_name!r}: autoclicker cps_jitter must be >= 0 (got {rule.cps_jitter!r})."
        )
    if rule.cps - rule.cps_jitter <= 0:
        raise ValueError(
            f"Profile {profile_name!r}: autoclicker cps ({rule.cps}) - cps_jitter ({rule.cps_jitter}) must be > 0."
        )
    if isinstance(rule.hold_delay_sec, bool) or rule.hold_delay_sec < 0:
        raise ValueError(
            f"Profile {profile_name!r}: autoclicker hold_delay_sec must be >= 0 (got {rule.hold_delay_sec!r})."
        )

    toggle_keys = frozenset(resolve_key(k) for k in rule.toggle_keys)
    if rule.enabled and not toggle_keys:
        raise ValueError(f"Profile {profile_name!r}: enabled autoclicker requires at least one toggle key.")
    trigger_key = resolve_key(rule.trigger_key)
    return ResolvedAutoclickerRule(
        enabled=rule.enabled,
        toggle_keys=toggle_keys,
        trigger_key=trigger_key,
        cps=float(rule.cps),
        cps_jitter=float(rule.cps_jitter),
        hold_delay_sec=float(rule.hold_delay_sec),
        notify=rule.notify,
        consume_toggle=rule.consume_toggle,
    )


def resolve_profile(profile: ProfileConfig, *, is_global: bool = False) -> ResolvedProfile:
    """Validate and compile a single ProfileConfig into a ResolvedProfile."""
    if not isinstance(profile.name, str) or not profile.name.strip():
        raise ValueError("Profile name must be a non-empty string.")

    matcher: CompiledMatcher | None = None
    if not is_global:
        if profile.matcher.is_empty:
            raise ValueError(
                f"Window profile {profile.name!r} must define at least one matcher rule "
                "(title_substrings, title_regex, class_substrings, or class_regex)."
            )
        matcher = CompiledMatcher(
            title_substrings=tuple(s.lower() for s in profile.matcher.title_substrings if s),
            title_pattern=_compile_pattern(profile.matcher.title_regex, "title_regex", profile.name),
            class_substrings=tuple(s.lower() for s in profile.matcher.class_substrings if s),
            class_pattern=_compile_pattern(profile.matcher.class_regex, "class_regex", profile.name),
        )
        if not (
            matcher.title_substrings
            or matcher.title_pattern
            or matcher.class_substrings
            or matcher.class_pattern
        ):
            raise ValueError(f"Window profile {profile.name!r} has only empty matcher rules.")

    key_remaps: dict[KeyChord, KeyChord] = {}
    for src_spec, dst_spec in profile.key_remaps.items():
        src_chord = resolve_chord(src_spec)
        dst_chord = resolve_chord(dst_spec)
        if src_chord in key_remaps:
            raise ValueError(f"Profile {profile.name!r}: duplicate remap binding {src_spec!r}.")
        key_remaps[src_chord] = dst_chord

    suppressed_keys = frozenset(resolve_chord(k) for k in profile.suppressed_keys)

    macro_bindings: dict[KeyChord, str | ResolvedMacroSequence] = {}
    for src_spec, macro_spec in profile.macro_bindings.items():
        src_chord = resolve_chord(src_spec)
        if src_chord in macro_bindings:
            raise ValueError(f"Profile {profile.name!r}: duplicate macro binding {src_spec!r}.")
        if isinstance(macro_spec, str):
            if not macro_spec.strip():
                raise ValueError(f"Profile {profile.name!r}: macro name must be a non-empty string.")
            macro_bindings[src_chord] = macro_spec
        elif isinstance(macro_spec, Sequence):
            macro_bindings[src_chord] = resolve_macro_sequence(
                macro_spec,
                context=f"Profile {profile.name!r} macro {src_spec!r}",
            )
        else:
            raise ValueError(
                f"Profile {profile.name!r}: macro binding for {src_spec!r} must be a macro name "
                "or a sequence of macro actions."
            )

    pause_open_keys = frozenset(resolve_key(k) for k in profile.pause_open_keys)
    pause_close_keys = frozenset(resolve_key(k) for k in profile.pause_close_keys)
    autoclicker = _resolve_autoclicker(profile.autoclicker, profile.name)

    return ResolvedProfile(
        name=profile.name,
        is_global=is_global,
        matcher=matcher,
        key_remaps=key_remaps,
        suppressed_keys=suppressed_keys,
        macro_bindings=macro_bindings,
        pause_open_keys=pause_open_keys,
        pause_close_keys=pause_close_keys,
        autoclicker=autoclicker,
    )


def validate_and_resolve_profiles(
    global_profile: ProfileConfig,
    window_profiles: Iterable[ProfileConfig],
) -> tuple[ResolvedProfile, tuple[ResolvedProfile, ...]]:
    """Validate global and window-scoped profiles, ensuring unique names."""
    resolved_global = resolve_profile(global_profile, is_global=True)
    seen_names: set[str] = {resolved_global.name}
    resolved_windows: list[ResolvedProfile] = []

    for profile in window_profiles:
        if profile.name in seen_names:
            raise ValueError(f"Duplicate profile name: {profile.name!r}")
        seen_names.add(profile.name)
        resolved_windows.append(resolve_profile(profile, is_global=False))

    return resolved_global, tuple(resolved_windows)


def select_active_profile(
    title: str,
    window_class: str,
    global_profile: ResolvedProfile,
    window_profiles: Iterable[ResolvedProfile],
) -> ResolvedProfile:
    """Return the first matching window profile, or the global profile as fallback."""
    for profile in window_profiles:
        if profile.matcher is not None and profile.matcher.matches(title, window_class):
            return profile
    return global_profile
