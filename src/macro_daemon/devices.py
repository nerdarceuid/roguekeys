"""Input device discovery, permission checks, and virtual UInput management."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import evdev
from evdev import UInput, ecodes

LOGGER = logging.getLogger(__name__)

UINPUT_PATH = Path("/dev/uinput")
INPUT_DIR = Path("/dev/input")


def check_permissions() -> bool:
    """Verify read access to /dev/input/event* and write access to /dev/uinput."""
    event_nodes = sorted(INPUT_DIR.glob("event*"))
    if not event_nodes:
        print("FAIL: No /dev/input/event* devices found.")
        event_ok = False
    else:
        readable = [node for node in event_nodes if os.access(node, os.R_OK)]
        event_ok = len(readable) == len(event_nodes)
        if event_ok:
            print(f"OK: Read access to all {len(event_nodes)} /dev/input/event* devices.")
        else:
            print(
                f"FAIL: Read access to {len(readable)}/{len(event_nodes)} /dev/input/event* devices. "
                "Ensure your user is in the 'input' group."
            )

    if not UINPUT_PATH.exists():
        print("FAIL: /dev/uinput does not exist (is the uinput kernel module loaded?).")
        uinput_ok = False
    elif os.access(UINPUT_PATH, os.W_OK):
        print("OK: Write access to /dev/uinput.")
        uinput_ok = True
    else:
        print("FAIL: No write access to /dev/uinput. Check udev rules for /dev/uinput.")
        uinput_ok = False

    return event_ok and uinput_ok


def _is_keyboard_or_mouse(device: evdev.InputDevice) -> bool:
    """Return True if the device exposes keyboard keys or mouse buttons."""
    caps = device.capabilities(verbose=False)
    key_caps = set(caps.get(ecodes.EV_KEY, []))
    has_keyboard = ecodes.KEY_A in key_caps or ecodes.KEY_ENTER in key_caps
    has_mouse = ecodes.BTN_LEFT in key_caps
    return has_keyboard or has_mouse


def list_input_devices(virtual_device_name: str) -> list[evdev.InputDevice]:
    """Return connected input devices excluding the daemon's own virtual UInput device."""
    devices: list[evdev.InputDevice] = []
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except OSError as exc:
            LOGGER.debug("Skipping unreadable device %s: %s", path, exc)
            continue

        if dev.name == virtual_device_name:
            dev.close()
            continue

        devices.append(dev)
    return devices


def discover_target_devices(virtual_device_name: str) -> list[evdev.InputDevice]:
    """Discover physical keyboards and mice while guarding against feedback loops."""
    targets: list[evdev.InputDevice] = []
    for dev in list_input_devices(virtual_device_name):
        if _is_keyboard_or_mouse(dev):
            targets.append(dev)
        else:
            dev.close()
    return targets


def create_virtual_device(virtual_device_name: str) -> UInput:
    """Create a virtual UInput device capable of keyboard and mouse button injection."""
    key_codes = [
        code
        for name, code in ecodes.ecodes.items()
        if (name.startswith("KEY_") or name.startswith("BTN_")) and isinstance(code, int)
    ]
    capabilities: dict[int, list[int]] = {
        ecodes.EV_KEY: sorted(set(key_codes)),
        ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y, ecodes.REL_WHEEL],
    }
    return UInput(events=capabilities, name=virtual_device_name)


def release_all_keys(uinput: UInput, pressed_keys: set[int]) -> None:
    """Release all tracked virtual keys so none remain stuck down on shutdown."""
    if not pressed_keys:
        return

    for key_code in list(pressed_keys):
        uinput.write(ecodes.EV_KEY, key_code, 0)
    uinput.syn()
    pressed_keys.clear()
