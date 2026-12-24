"""CLI entry point and async daemon orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

import evdev

# Ensure root-level config.py is importable when running from source.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import config  # noqa: E402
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
from macro_daemon.keys import KeyChord, resolve_chord  # noqa: E402
from macro_daemon.macros import DEFAULT_MACROS, MacroRunner  # noqa: E402
from macro_daemon.profiles import (  # noqa: E402
    ResolvedProfile,
    validate_and_resolve_profiles,
)
from macro_daemon.remapper import Remapper  # noqa: E402
from macro_daemon.window import WindowWatcher  # noqa: E402

LOGGER = logging.getLogger(__name__)


def _load_and_validate_config() -> tuple[KeyChord, ResolvedProfile, tuple[ResolvedProfile, ...]]:
    """Validate and resolve config.py settings into evdev-ready profiles."""
    if config.WINDOW_POLL_INTERVAL_SEC <= 0:
        raise ValueError(
            f"WINDOW_POLL_INTERVAL_SEC must be > 0 (got {config.WINDOW_POLL_INTERVAL_SEC!r})."
        )
    if not isinstance(config.VIRTUAL_DEVICE_NAME, str) or not config.VIRTUAL_DEVICE_NAME.strip():
        raise ValueError("VIRTUAL_DEVICE_NAME must be a non-empty string.")

    suspend_chord = resolve_chord(config.SUSPEND_KEY)
    global_profile, window_profiles = validate_and_resolve_profiles(
        config.GLOBAL_PROFILE,
        config.WINDOW_PROFILES,
    )
    return suspend_chord, global_profile, window_profiles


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


async def run_daemon(*, grab: bool = True) -> int:
    """Start the Wayland AutoHotkey daemon until SIGINT/SIGTERM."""
    try:
        suspend_chord, global_profile, window_profiles = _load_and_validate_config()
    except ValueError as exc:
        LOGGER.error("Invalid configuration: %s", exc)
        return 1

    # Warn early if any profile references an unregistered macro name.
    for profile in (global_profile, *window_profiles):
        for macro_binding in profile.macro_bindings.values():
            if isinstance(macro_binding, str) and macro_binding not in DEFAULT_MACROS:
                LOGGER.warning(
                    "Profile %r references unregistered macro %r (add it to macros.py).",
                    profile.name,
                    macro_binding,
                )

    devices = discover_target_devices(config.VIRTUAL_DEVICE_NAME)
    if not devices:
        LOGGER.error("No keyboard/mouse input devices accessible. Run --check-perms.")
        return 1

    extra_keys: set[int] = set(suspend_chord.referenced_key_codes())
    for profile in (global_profile, *window_profiles):
        extra_keys.update(profile.all_referenced_key_codes())

    uinput: evdev.UInput | None = None
    grabbed_devices: list[evdev.InputDevice] = []
    pressed_keys: set[int] = set()
    reader_tasks: list[asyncio.Task[None]] = []
    autoclicker: Autoclicker | None = None
    macro_runner: MacroRunner | None = None
    window_watcher: WindowWatcher | None = None

    try:
        uinput = create_virtual_device(
            config.VIRTUAL_DEVICE_NAME,
            devices=devices,
            extra_key_codes=extra_keys,
        )

        notifier = LoggingNotifier(use_notify_send=config.NOTIFY_SEND)
        autoclicker = Autoclicker(
            uinput=uinput,
            rule=global_profile.autoclicker,
            notifier=notifier,
            pressed_keys=pressed_keys,
        )
        macro_runner = MacroRunner(uinput=uinput, pressed_keys=pressed_keys)

        def _on_suspend_change(is_suspended: bool) -> None:
            if autoclicker is not None:
                autoclicker.set_suspended(is_suspended)

        remapper = Remapper(
            uinput=uinput,
            profile=global_profile,
            macro_runner=macro_runner,
            pressed_keys=pressed_keys,
            suspend_chord=suspend_chord,
            grab_enabled=grab,
            on_suspend_change=_on_suspend_change,
        )

        def _on_profile_change(next_profile: ResolvedProfile) -> None:
            remapper.set_profile(next_profile)
            if autoclicker is not None:
                autoclicker.set_rule(next_profile.autoclicker)

        window_watcher = WindowWatcher(
            global_profile=global_profile,
            window_profiles=window_profiles,
            poll_interval_sec=config.WINDOW_POLL_INTERVAL_SEC,
            on_profile_change=_on_profile_change,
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

        window_watcher.start()
        reader_tasks = [
            asyncio.create_task(
                _read_device_loop(dev, autoclicker, remapper),
                name=f"read-{dev.path}",
            )
            for dev in devices
        ]

        LOGGER.info(
            "Daemon started (profile=%s, grab=%s, suspend=%s). Press Ctrl+C to exit.",
            window_watcher.active_profile.name,
            grab,
            config.SUSPEND_KEY,
        )
        await stop_event.wait()
        return 0
    finally:
        LOGGER.info("Shutting down daemon...")
        for task in reader_tasks:
            task.cancel()
        if reader_tasks:
            await asyncio.gather(*reader_tasks, return_exceptions=True)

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
    devices = list_input_devices(config.VIRTUAL_DEVICE_NAME)
    if not devices:
        print("No readable input devices found.")
        return 1

    for dev in devices:
        print(f"{dev.path:<20} | {dev.name} | phys={dev.phys}")
        dev.close()
    return 0


def _cmd_validate_config() -> int:
    """Validate config.py and print resolved profile summary."""
    try:
        suspend_chord, global_profile, window_profiles = _load_and_validate_config()
    except ValueError as exc:
        print(f"FAIL: {exc}")
        return 1

    print(f"OK: suspend_hotkey={config.SUSPEND_KEY!r} (key={suspend_chord.key}, mods={sorted(suspend_chord.modifiers)})")
    print(
        f"OK: global profile {global_profile.name!r} "
        f"(remaps={len(global_profile.key_remaps)}, macros={len(global_profile.macro_bindings)})"
    )
    for profile in window_profiles:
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
        return asyncio.run(run_daemon(grab=config.GRAB_DEVICES and not args.no_grab))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_entrypoint())
