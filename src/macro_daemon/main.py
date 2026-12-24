"""CLI entry point, hot-reload controller, and async daemon orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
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
    ProfileConfig,
    ResolvedProfile,
    validate_and_resolve_profiles,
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
    global_profile: ResolvedProfile
    window_profiles: tuple[ResolvedProfile, ...]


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
    """Coordinates live config hot-reload and file-watch polling with safe rollback."""

    def __init__(
        self,
        config_path: Path,
        initial_config: LoadedConfig,
        window_watcher: WindowWatcher,
        remapper: Remapper,
        autoclicker: Autoclicker,
        notifier: LoggingNotifier,
    ) -> None:
        self._config_path = config_path
        self._current_config = initial_config
        self._window_watcher = window_watcher
        self._remapper = remapper
        self._autoclicker = autoclicker
        self._notifier = notifier

        self._last_mtime_ns: int | None = self._read_mtime_ns()
        self._notify_tasks: set[asyncio.Task[None]] = set()
        self._watch_task: asyncio.Task[None] | None = None

    @property
    def current_config(self) -> LoadedConfig:
        """Return the currently active validated configuration."""
        return self._current_config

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

    def reload(self) -> bool:
        """Reload config_path safely; roll back to previous config if validation fails."""
        try:
            next_config = load_config_from_path(self._config_path)
        except Exception as exc:
            LOGGER.error("Config reload failed (keeping previous config): %s", exc)
            self._emit_notification("RogueKeys", f"Config reload failed: {exc}")
            return False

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
        LOGGER.info("Reloaded config cleanly (active profile=%s).", active_profile.name)
        self._emit_notification("RogueKeys", f"Config reloaded (profile: {active_profile.name})")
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


async def run_daemon(*, grab: bool = True, watch: bool = True) -> int:
    """Start the Wayland AutoHotkey daemon until SIGINT/SIGTERM."""
    config_path = Path(getattr(default_config_module, "__file__", DEFAULT_CONFIG_PATH))
    try:
        loaded = load_config_from_path(config_path)
    except Exception as exc:
        LOGGER.error("Invalid configuration: %s", exc)
        return 1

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

        notifier = LoggingNotifier(use_notify_send=loaded.notify_send)
        autoclicker = Autoclicker(
            uinput=uinput,
            rule=loaded.global_profile.autoclicker,
            notifier=notifier,
            pressed_keys=pressed_keys,
        )
        macro_runner = MacroRunner(uinput=uinput, pressed_keys=pressed_keys)

        def _on_suspend_change(is_suspended: bool) -> None:
            if autoclicker is not None:
                autoclicker.set_suspended(is_suspended)

        remapper = Remapper(
            uinput=uinput,
            profile=loaded.global_profile,
            macro_runner=macro_runner,
            pressed_keys=pressed_keys,
            suspend_chord=loaded.suspend_chord,
            grab_enabled=grab,
            on_suspend_change=_on_suspend_change,
        )

        def _on_profile_change(next_profile: ResolvedProfile) -> None:
            remapper.set_profile(next_profile)
            if autoclicker is not None:
                autoclicker.set_rule(next_profile.autoclicker)

        window_watcher = WindowWatcher(
            global_profile=loaded.global_profile,
            window_profiles=loaded.window_profiles,
            poll_interval_sec=loaded.poll_interval_sec,
            on_profile_change=_on_profile_change,
        )

        controller = DaemonController(
            config_path=config_path,
            initial_config=loaded,
            window_watcher=window_watcher,
            remapper=remapper,
            autoclicker=autoclicker,
            notifier=notifier,
        )

        if grab:
            try:
                grabbed_devices = grab_devices(devices)
            except OSError as exc:
                LOGGER.error("Failed to grab input devices: %s", exc)
                return 1
        else:
            LOGGER.warning("Running with --no-grab: unmapped pass-through disabled.")

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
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

        LOGGER.info(
            "Daemon started (profile=%s, grab=%s, auto_reload=%s, suspend=%s). Press Ctrl+C to exit.",
            window_watcher.active_profile.name,
            grab,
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


def _cmd_list_devices() -> int:
    """Print connected input devices excluding our virtual UInput device."""
    devices = list_input_devices(default_config_module.VIRTUAL_DEVICE_NAME)
    if not devices:
        print("No readable input devices found.")
        return 1

    for dev in devices:
        print(f"{dev.path:<20} | {dev.name} | phys={dev.phys}")
        dev.close()
    return 0


def _cmd_validate_config() -> int:
    """Validate config.py and print resolved profile summary."""
    config_path = Path(getattr(default_config_module, "__file__", DEFAULT_CONFIG_PATH))
    try:
        loaded = load_config_from_path(config_path)
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1

    print(
        f"OK: suspend_hotkey={loaded.suspend_key_label!r} "
        f"(key={loaded.suspend_chord.key}, mods={sorted(loaded.suspend_chord.modifiers)})"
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
        description="Native Wayland AutoHotkey-like input automation daemon.",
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
        help="Validate config.py profiles, key names, and regex matchers.",
    )
    group.add_argument(
        "--run",
        action="store_true",
        help="Run the Wayland AutoHotkey daemon.",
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
        return _cmd_list_devices()
    if args.validate_config:
        return _cmd_validate_config()
    if args.run:
        return asyncio.run(
            run_daemon(
                grab=default_config_module.GRAB_DEVICES and not args.no_grab,
                watch=not args.no_watch,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_entrypoint())
