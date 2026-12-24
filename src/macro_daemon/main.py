"""CLI entry point, hot-reload controller, and async daemon orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import evdev

# Ensure root-level config.py is importable when running from source.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import config as default_config_module  # noqa: E402
from macro_daemon.autoclicker import Autoclicker, LoggingNotifier  # noqa: E402
from macro_daemon.desktop import install_desktop_entry, resolve_config_path  # noqa: E402
from macro_daemon.devices import (  # noqa: E402
    check_permissions,
    create_virtual_device,
    discover_target_devices,
    grab_devices,
    list_input_devices,
    release_all_keys,
    ungrab_devices,
)
from macro_daemon.keys import KeyChord, KeySpec, resolve_chord  # noqa: E402
from macro_daemon.macros import DEFAULT_MACROS, MacroRunner  # noqa: E402
from macro_daemon.profiles import (  # noqa: E402
    OverlayConfig,
    ProfileConfig,
    ResolvedProfile,
    validate_and_resolve_profiles,
    validate_overlay_config,
)
from macro_daemon.remapper import Remapper  # noqa: E402
from macro_daemon.window import WindowWatcher  # noqa: E402

LOGGER = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = _PROJECT_ROOT / "config.py"


@dataclass(frozen=True)
class LoadedConfig:
    """Validated snapshot of user configuration."""

    virtual_device_name: str
    poll_interval_sec: float
    suspend_key_label: KeySpec
    suspend_chord: KeyChord
    grab_devices: bool
    notify_send: bool
    auto_reload: bool
    reload_interval_sec: float
    overlay: OverlayConfig
    global_profile: ResolvedProfile
    window_profiles: tuple[ResolvedProfile, ...]


@dataclass(frozen=True)
class DaemonHooks:
    """Optional integration callbacks for a GUI tray/overlay host."""

    on_ready: Callable[[DaemonController, asyncio.AbstractEventLoop], None] | None = None
    on_status_change: Callable[[bool, bool, str], None] | None = None
    on_overlay_change: Callable[[OverlayConfig], None] | None = None
    external_stop_event: asyncio.Event | None = None
    install_signal_handlers: bool = True


def _validate_namespace(ns: dict[str, Any]) -> LoadedConfig:
    """Validate and resolve a config namespace dictionary into a LoadedConfig."""
    virtual_device_name = ns.get("VIRTUAL_DEVICE_NAME")
    if not isinstance(virtual_device_name, str) or not virtual_device_name.strip():
        raise ValueError("VIRTUAL_DEVICE_NAME must be a non-empty string.")

    poll_interval = ns.get("WINDOW_POLL_INTERVAL_SEC")
    if isinstance(poll_interval, bool) or not isinstance(poll_interval, (int, float)) or poll_interval <= 0:
        raise ValueError(f"WINDOW_POLL_INTERVAL_SEC must be > 0 (got {poll_interval!r}).")

    reload_interval = ns.get("RELOAD_INTERVAL_SEC", 1.0)
    if (
        isinstance(reload_interval, bool)
        or not isinstance(reload_interval, (int, float))
        or reload_interval <= 0
    ):
        raise ValueError(f"RELOAD_INTERVAL_SEC must be > 0 (got {reload_interval!r}).")

    suspend_key_label = ns.get("SUSPEND_KEY")
    if suspend_key_label is None:
        raise ValueError("SUSPEND_KEY must be defined.")
    suspend_chord = resolve_chord(suspend_key_label)

    overlay_cfg = ns.get("OVERLAY", OverlayConfig())
    if not isinstance(overlay_cfg, OverlayConfig):
        raise ValueError("OVERLAY must be an OverlayConfig instance.")
    overlay = validate_overlay_config(overlay_cfg)

    global_profile_cfg = ns.get("GLOBAL_PROFILE")
    if not isinstance(global_profile_cfg, ProfileConfig):
        raise ValueError("GLOBAL_PROFILE must be a ProfileConfig instance.")

    window_profiles_cfg = ns.get("WINDOW_PROFILES", ())
    global_profile, window_profiles = validate_and_resolve_profiles(
        global_profile_cfg,
        window_profiles_cfg,
    )

    return LoadedConfig(
        virtual_device_name=virtual_device_name,
        poll_interval_sec=float(poll_interval),
        suspend_key_label=suspend_key_label,
        suspend_chord=suspend_chord,
        grab_devices=bool(ns.get("GRAB_DEVICES", True)),
        notify_send=bool(ns.get("NOTIFY_SEND", True)),
        auto_reload=bool(ns.get("AUTO_RELOAD", True)),
        reload_interval_sec=float(reload_interval),
        overlay=overlay,
        global_profile=global_profile,
        window_profiles=window_profiles,
    )


def load_config_from_path(config_path: Path = DEFAULT_CONFIG_PATH) -> LoadedConfig:
    """Compile and execute config.py in an isolated namespace without mutating live state."""
    source = config_path.read_text(encoding="utf-8")
    code_obj = compile(source, str(config_path), "exec")
    namespace: dict[str, Any] = {
        "__file__": str(config_path),
        "__name__": "_roguekeys_config_reload",
    }
    exec(code_obj, namespace)
    return _validate_namespace(namespace)


def _warn_unregistered_macros(loaded: LoadedConfig) -> None:
    """Warn if any profile references an unregistered macro name."""
    for profile in (loaded.global_profile, *loaded.window_profiles):
        for macro_binding in profile.macro_bindings.values():
            if isinstance(macro_binding, str) and macro_binding not in DEFAULT_MACROS:
                LOGGER.warning(
                    "Profile %r references unregistered macro %r (add it to macros.py).",
                    profile.name,
                    macro_binding,
                )


class DaemonController:
    """Coordinates live config hot-reload, suspend control, and file-watch polling."""

    def __init__(
        self,
        config_path: Path,
        initial_config: LoadedConfig,
        window_watcher: WindowWatcher,
        remapper: Remapper,
        autoclicker: Autoclicker,
        notifier: LoggingNotifier,
        on_overlay_change: Callable[[OverlayConfig], None] | None = None,
        on_status_change: Callable[[bool, bool, str], None] | None = None,
    ) -> None:
        self._config_path = config_path
        self._current_config = initial_config
        self._window_watcher = window_watcher
        self._remapper = remapper
        self._autoclicker = autoclicker
        self._notifier = notifier
        self._on_overlay_change = on_overlay_change
        self._on_status_change = on_status_change

        self._last_mtime_ns: int | None = self._read_mtime_ns()
        self._notify_tasks: set[asyncio.Task[None]] = set()
        self._watch_task: asyncio.Task[None] | None = None

    @property
    def current_config(self) -> LoadedConfig:
        """Return the currently active validated configuration."""
        return self._current_config

    @property
    def config_path(self) -> Path:
        """Return the active config file path."""
        return self._config_path

    def toggle_suspend(self) -> bool:
        """Toggle global suspend state cleanly."""
        return self._remapper.toggle_suspended()

    def _emit_status(self) -> None:
        """Push current autoclicker/suspend/profile state to any attached listener."""
        if self._on_status_change is not None:
            self._on_status_change(
                self._autoclicker.enabled,
                self._remapper.suspended,
                self._window_watcher.active_profile.name,
            )

    def _read_mtime_ns(self) -> int | None:
        """Return config_path nanosecond modification time, or None if unavailable."""
        try:
            return self._config_path.stat().st_mtime_ns
        except OSError:
            return None

    def _emit_notification(self, title: str, message: str) -> None:
        """Schedule a non-blocking status notification if an event loop is running."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            LOGGER.info("[%s] %s", title, message)
            return

        task = asyncio.create_task(self._notifier.notify(title, message), name="reload-notify")
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    def _apply_loaded_config(self, next_config: LoadedConfig) -> ResolvedProfile:
        """Apply a validated LoadedConfig to all live daemon modules."""
        _warn_unregistered_macros(next_config)

        if next_config.virtual_device_name != self._current_config.virtual_device_name:
            LOGGER.warning(
                "VIRTUAL_DEVICE_NAME change (%r -> %r) requires a daemon restart.",
                self._current_config.virtual_device_name,
                next_config.virtual_device_name,
            )

        self._notifier.set_use_notify_send(next_config.notify_send)
        self._remapper.set_suspend_chord(next_config.suspend_chord)
        active_profile = self._window_watcher.update_profiles(
            global_profile=next_config.global_profile,
            window_profiles=next_config.window_profiles,
            poll_interval_sec=next_config.poll_interval_sec,
        )
        self._remapper.set_profile(active_profile)
        self._autoclicker.set_rule(active_profile.autoclicker)

        self._current_config = next_config
        self._last_mtime_ns = self._read_mtime_ns()
        if self._on_overlay_change is not None:
            self._on_overlay_change(next_config.overlay)
        self._emit_status()
        return active_profile

    def reload(self) -> bool:
        """Reload config_path safely; roll back to previous config if validation fails."""
        try:
            next_config = load_config_from_path(self._config_path)
        except Exception as exc:
            LOGGER.error("Config reload failed (keeping previous config): %s", exc)
            self._emit_notification("RogueKeys", f"Config reload failed: {exc}")
            return False

        active_profile = self._apply_loaded_config(next_config)
        LOGGER.info("Reloaded config cleanly (active profile=%s).", active_profile.name)
        self._emit_notification("RogueKeys", f"Config reloaded (profile: {active_profile.name})")
        return True

    def switch_config(self, new_config_path: Path) -> bool:
        """Switch to a different config file live; keep current config if loading fails."""
        resolved = new_config_path.expanduser().resolve()
        try:
            next_config = load_config_from_path(resolved)
        except Exception as exc:
            LOGGER.error("Failed to switch config to %s: %s", resolved, exc)
            self._emit_notification("RogueKeys", f"Config switch failed ({resolved.name}): {exc}")
            return False

        self._config_path = resolved
        active_profile = self._apply_loaded_config(next_config)
        LOGGER.info("Switched config to %s (active profile=%s).", resolved, active_profile.name)
        self._emit_notification("RogueKeys", f"Config: {resolved.stem} ({active_profile.name})")
        return True

    def check_file_changed(self) -> bool:
        """Check whether config_path mtime changed since last check and reload if so."""
        current_mtime = self._read_mtime_ns()
        if current_mtime is None or current_mtime == self._last_mtime_ns:
            return False
        self._last_mtime_ns = current_mtime
        return self.reload()

    async def _watch_loop(self) -> None:
        """Periodically poll config_path for edits."""
        while True:
            await asyncio.sleep(self._current_config.reload_interval_sec)
            self.check_file_changed()

    def start_watching(self) -> None:
        """Start the background config file-watch loop."""
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(self._watch_loop(), name="config-watcher")

    async def stop(self) -> None:
        """Stop file-watching and cancel any pending reload notifications."""
        if self._watch_task is not None and not self._watch_task.done():
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass
        self._watch_task = None

        for task in list(self._notify_tasks):
            task.cancel()
        if self._notify_tasks:
            await asyncio.gather(*self._notify_tasks, return_exceptions=True)
        self._notify_tasks.clear()


async def _read_device_loop(
    device: evdev.InputDevice,
    autoclicker: Autoclicker,
    remapper: Remapper,
) -> None:
    """Read events from a single evdev device and dispatch to modules."""
    LOGGER.info("Listening on %s (%s)", device.path, device.name)
    try:
        async for event in device.async_read_loop():
            if autoclicker.handle_event(event):
                continue
            remapper.handle_event(event)
    except OSError as exc:
        LOGGER.warning("Device disconnected (%s): %s", device.path, exc)
    except asyncio.CancelledError:
        raise


async def run_daemon(
    *,
    grab: bool | None = None,
    watch: bool = True,
    config_path: Path | None = None,
    hooks: DaemonHooks | None = None,
) -> int:
    """Start the Wayland AutoHotkey daemon until stopped."""
    resolved_config_path = resolve_config_path(config_path, DEFAULT_CONFIG_PATH)
    try:
        loaded = load_config_from_path(resolved_config_path)
    except Exception as exc:
        LOGGER.error("Invalid configuration (%s): %s", resolved_config_path, exc)
        return 1

    effective_grab = loaded.grab_devices if grab is None else grab

    _warn_unregistered_macros(loaded)

    devices = discover_target_devices(loaded.virtual_device_name)
    if not devices:
        LOGGER.error("No keyboard/mouse input devices accessible. Run --check-perms.")
        return 1

    extra_keys: set[int] = set(loaded.suspend_chord.referenced_key_codes())
    for profile in (loaded.global_profile, *loaded.window_profiles):
        extra_keys.update(profile.all_referenced_key_codes())

    uinput: evdev.UInput | None = None
    grabbed_devices: list[evdev.InputDevice] = []
    pressed_keys: set[int] = set()
    reader_tasks: list[asyncio.Task[None]] = []
    autoclicker: Autoclicker | None = None
    macro_runner: MacroRunner | None = None
    window_watcher: WindowWatcher | None = None
    controller: DaemonController | None = None

    try:
        uinput = create_virtual_device(
            loaded.virtual_device_name,
            devices=devices,
            extra_key_codes=extra_keys,
        )

        active_hooks = hooks or DaemonHooks()

        def _notify_status() -> None:
            if (
                active_hooks.on_status_change is not None
                and autoclicker is not None
                and window_watcher is not None
            ):
                active_hooks.on_status_change(
                    autoclicker.enabled,
                    remapper.suspended,
                    window_watcher.active_profile.name,
                )

        notifier = LoggingNotifier(use_notify_send=loaded.notify_send)
        autoclicker = Autoclicker(
            uinput=uinput,
            rule=loaded.global_profile.autoclicker,
            notifier=notifier,
            pressed_keys=pressed_keys,
            on_toggle=lambda _enabled: _notify_status(),
        )
        macro_runner = MacroRunner(uinput=uinput, pressed_keys=pressed_keys)

        def _on_suspend_change(is_suspended: bool) -> None:
            if autoclicker is not None:
                autoclicker.set_suspended(is_suspended)
            _notify_status()

        remapper = Remapper(
            uinput=uinput,
            profile=loaded.global_profile,
            macro_runner=macro_runner,
            pressed_keys=pressed_keys,
            suspend_chord=loaded.suspend_chord,
            grab_enabled=effective_grab,
            on_suspend_change=_on_suspend_change,
        )

        def _on_profile_change(next_profile: ResolvedProfile) -> None:
            remapper.set_profile(next_profile)
            if autoclicker is not None:
                autoclicker.set_rule(next_profile.autoclicker)
            _notify_status()

        window_watcher = WindowWatcher(
            global_profile=loaded.global_profile,
            window_profiles=loaded.window_profiles,
            poll_interval_sec=loaded.poll_interval_sec,
            on_profile_change=_on_profile_change,
        )

        controller = DaemonController(
            config_path=resolved_config_path,
            initial_config=loaded,
            window_watcher=window_watcher,
            remapper=remapper,
            autoclicker=autoclicker,
            notifier=notifier,
            on_overlay_change=active_hooks.on_overlay_change,
            on_status_change=active_hooks.on_status_change,
        )

        if effective_grab:
            try:
                grabbed_devices = grab_devices(devices)
            except OSError as exc:
                LOGGER.error("Failed to grab input devices: %s", exc)
                return 1
        else:
            LOGGER.warning("Running without device grab: unmapped pass-through disabled.")

        stop_event = active_hooks.external_stop_event or asyncio.Event()
        loop = asyncio.get_running_loop()
        if active_hooks.install_signal_handlers:
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, stop_event.set)
            if hasattr(signal, "SIGHUP"):
                loop.add_signal_handler(signal.SIGHUP, controller.reload)

        window_watcher.start()
        if watch and loaded.auto_reload:
            controller.start_watching()

        reader_tasks = [
            asyncio.create_task(
                _read_device_loop(dev, autoclicker, remapper),
                name=f"read-{dev.path}",
            )
            for dev in devices
        ]

        if active_hooks.on_overlay_change is not None:
            active_hooks.on_overlay_change(loaded.overlay)
        _notify_status()
        if active_hooks.on_ready is not None:
            active_hooks.on_ready(controller, loop)

        LOGGER.info(
            "Daemon started (config=%s, profile=%s, grab=%s, auto_reload=%s, suspend=%s).",
            resolved_config_path,
            window_watcher.active_profile.name,
            effective_grab,
            watch and loaded.auto_reload,
            loaded.suspend_key_label,
        )
        await stop_event.wait()
        return 0
    finally:
        LOGGER.info("Shutting down daemon...")
        for task in reader_tasks:
            task.cancel()
        if reader_tasks:
            await asyncio.gather(*reader_tasks, return_exceptions=True)

        if controller is not None:
            await controller.stop()
        if autoclicker is not None:
            await autoclicker.stop()
        if macro_runner is not None:
            await macro_runner.stop()
        if window_watcher is not None:
            await window_watcher.stop()

        if uinput is not None:
            release_all_keys(uinput, pressed_keys)
        if grabbed_devices:
            ungrab_devices(grabbed_devices)
        if uinput is not None:
            try:
                uinput.close()
            except OSError:
                pass
        for dev in devices:
            try:
                dev.close()
            except OSError:
                pass


def _cmd_list_devices(config_path: Path | None) -> int:
    """Print connected input devices excluding our virtual UInput device."""
    resolved = resolve_config_path(config_path, DEFAULT_CONFIG_PATH)
    try:
        virtual_name = load_config_from_path(resolved).virtual_device_name
    except Exception:
        virtual_name = default_config_module.VIRTUAL_DEVICE_NAME

    devices = list_input_devices(virtual_name)
    if not devices:
        print("No readable input devices found.")
        return 1

    for dev in devices:
        print(f"{dev.path:<20} | {dev.name} | phys={dev.phys}")
        dev.close()
    return 0


def _cmd_validate_config(config_path: Path | None) -> int:
    """Validate config.py and print resolved profile summary."""
    resolved = resolve_config_path(config_path, DEFAULT_CONFIG_PATH)
    try:
        loaded = load_config_from_path(resolved)
    except Exception as exc:
        print(f"FAIL ({resolved}): {exc}")
        return 1

    print(f"OK: config={resolved}")
    print(
        f"OK: suspend_hotkey={loaded.suspend_key_label!r} "
        f"(key={loaded.suspend_chord.key}, mods={sorted(loaded.suspend_chord.modifiers)})"
    )
    print(
        f"OK: overlay enabled={loaded.overlay.enabled} "
        f"size={loaded.overlay.width}x{loaded.overlay.height} anchor={loaded.overlay.anchor!r}"
    )
    print(
        f"OK: global profile {loaded.global_profile.name!r} "
        f"(remaps={len(loaded.global_profile.key_remaps)}, "
        f"macros={len(loaded.global_profile.macro_bindings)})"
    )
    for profile in loaded.window_profiles:
        print(
            f"OK: window profile {profile.name!r} "
            f"(remaps={len(profile.key_remaps)}, macros={len(profile.macro_bindings)}, "
            f"autoclicker={'on' if profile.autoclicker and profile.autoclicker.enabled else 'off'})"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="macro-daemon",
        description="RogueKeys: native Wayland AutoHotkey-like input automation daemon.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config.py (defaults to ~/.config/roguekeys/config.py if present, else repo config.py).",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--check-perms",
        action="store_true",
        help="Verify read access to /dev/input/event* and write access to /dev/uinput.",
    )
    group.add_argument(
        "--list-devices",
        action="store_true",
        help="List connected input devices (excluding the virtual UInput device).",
    )
    group.add_argument(
        "--validate-config",
        action="store_true",
        help="Validate config.py profiles, key names, overlay, and regex matchers.",
    )
    group.add_argument(
        "--install-desktop",
        action="store_true",
        help="Install ~/.local/share/applications/roguekeys.desktop for on-demand launch.",
    )
    group.add_argument(
        "--run",
        action="store_true",
        help="Run the Wayland AutoHotkey daemon in the terminal.",
    )
    group.add_argument(
        "--gui",
        action="store_true",
        help="Launch RogueKeys with PyQt6 System Tray and floating status overlay.",
    )
    parser.add_argument(
        "--no-grab",
        action="store_true",
        help="Run without exclusively grabbing input devices (debugging only).",
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="Disable automatic config.py reload on file save (SIGHUP still works).",
    )
    return parser


def cli_entrypoint() -> int:
    """CLI main entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_parser().parse_args()

    if args.check_perms:
        return 0 if check_permissions() else 1
    if args.list_devices:
        return _cmd_list_devices(args.config)
    if args.validate_config:
        return _cmd_validate_config(args.config)
    if args.install_desktop:
        desktop_file = install_desktop_entry(
            project_root=_PROJECT_ROOT,
            config_path=args.config.expanduser().resolve() if args.config else None,
        )
        print(f"OK: Installed desktop launcher at {desktop_file}")
        return 0
    if args.run:
        return asyncio.run(
            run_daemon(
                grab=False if args.no_grab else None,
                watch=not args.no_watch,
                config_path=args.config,
            )
        )
    if args.gui:
        from macro_daemon.gui import run_gui

        return run_gui(
            grab=False if args.no_grab else None,
            watch=not args.no_watch,
            config_path=args.config,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_entrypoint())
