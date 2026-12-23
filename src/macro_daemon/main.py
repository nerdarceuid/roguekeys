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
    list_input_devices,
    release_all_keys,
)
from macro_daemon.macros import MacroRunner  # noqa: E402
from macro_daemon.remapper import Remapper  # noqa: E402
from macro_daemon.window import WindowWatcher  # noqa: E402

LOGGER = logging.getLogger(__name__)


async def _read_device_loop(
    device: evdev.InputDevice,
    autoclicker: Autoclicker,
    remapper: Remapper,
) -> None:
    """Read events from a single evdev device and dispatch to modules."""
    LOGGER.info("Listening on %s (%s)", device.path, device.name)
    try:
        async for event in device.async_read_loop():
            await autoclicker.handle_event(event)
            remapper.handle_event(event)
    except OSError as exc:
        LOGGER.warning("Device disconnected (%s): %s", device.path, exc)
    except asyncio.CancelledError:
        raise


async def run_daemon() -> int:
    """Start the Wayland macro and autoclicker daemon until SIGINT/SIGTERM."""
    devices = discover_target_devices(config.VIRTUAL_DEVICE_NAME)
    if not devices:
        LOGGER.error("No keyboard/mouse input devices accessible. Run --check-perms.")
        return 1

    uinput = create_virtual_device(config.VIRTUAL_DEVICE_NAME)
    pressed_keys: set[int] = set()

    window_watcher = WindowWatcher(
        keywords=config.TARGET_WINDOW_KEYWORDS,
        poll_interval_sec=config.WINDOW_POLL_INTERVAL_SEC,
    )
    notifier = LoggingNotifier(use_notify_send=config.AUTOCLICKER.notify)
    autoclicker = Autoclicker(
        uinput=uinput,
        window_watcher=window_watcher,
        toggle_keys=config.AUTOCLICKER.toggle_keys,
        trigger_key=config.AUTOCLICKER.trigger_key,
        cps=config.AUTOCLICKER.cps,
        notifier=notifier,
    )
    macro_runner = MacroRunner(uinput=uinput, pressed_keys=pressed_keys)
    remapper = Remapper(
        uinput=uinput,
        window_watcher=window_watcher,
        macro_runner=macro_runner,
        pressed_keys=pressed_keys,
        suspend_key=config.REMAPPER.suspend_key,
        chat_open_keys=config.REMAPPER.chat_open_keys,
        chat_close_keys=config.REMAPPER.chat_close_keys,
        key_remaps=config.REMAPPER.key_remaps,
        macro_triggers=config.REMAPPER.macro_triggers,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    window_watcher.start()
    reader_tasks = [
        asyncio.create_task(_read_device_loop(dev, autoclicker, remapper), name=f"read-{dev.path}")
        for dev in devices
    ]

    LOGGER.info("Daemon started. Press Ctrl+C to exit.")
    try:
        await stop_event.wait()
    finally:
        LOGGER.info("Shutting down daemon...")
        for task in reader_tasks:
            task.cancel()
        await asyncio.gather(*reader_tasks, return_exceptions=True)

        await autoclicker.stop()
        await macro_runner.stop()
        await window_watcher.stop()

        release_all_keys(uinput, pressed_keys)
        uinput.close()
        for dev in devices:
            dev.close()

    return 0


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


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="macro-daemon",
        description="Native Wayland macro & autoclicker daemon.",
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
        "--run",
        action="store_true",
        help="Run the Wayland macro and autoclicker daemon.",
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
    if args.run:
        return asyncio.run(run_daemon())
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_entrypoint())
