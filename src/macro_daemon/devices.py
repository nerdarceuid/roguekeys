"""Input device discovery, permission checks, grabbing, and virtual UInput management."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from pathlib import Path

import evdev
from evdev import InputEvent, UInput, ecodes

from macro_daemon.keys import VALID_EV_KEYS

LOGGER = logging.getLogger(__name__)

UINPUT_PATH = Path("/dev/uinput")
INPUT_DIR = Path("/dev/input")

_DEFAULT_REL_CODES: tuple[int, ...] = (
    ecodes.REL_X,
    ecodes.REL_Y,
    ecodes.REL_HWHEEL,
    ecodes.REL_WHEEL,
    ecodes.REL_WHEEL_HI_RES,
    ecodes.REL_HWHEEL_HI_RES,
)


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
    try:
        caps = device.capabilities(verbose=False)
    except OSError as exc:
        LOGGER.debug("Could not read capabilities for %s: %s", device.path, exc)
        return False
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


def build_virtual_capabilities(
    devices: Iterable[evdev.InputDevice] = (),
    extra_key_codes: Iterable[int] = (),
    *,
    include_all_valid_keys: bool = True,
) -> dict[int, list[int]]:
    """Build sanitized UInput capabilities from target devices and profile key codes.

    Excludes invalid/sentinel codes (KEY_RESERVED, KEY_MAX, KEY_CNT) so libinput
    and KDE Plasma classify the virtual keyboard/mouse cleanly.
    """
    key_codes: set[int] = set(VALID_EV_KEYS) if include_all_valid_keys else set()
    key_codes.update(code for code in extra_key_codes if code in VALID_EV_KEYS)
    rel_codes: set[int] = set(_DEFAULT_REL_CODES)

    for dev in devices:
        try:
            caps = dev.capabilities(verbose=False)
        except OSError:
            continue
        for code in caps.get(ecodes.EV_KEY, []):
            if isinstance(code, int) and code in VALID_EV_KEYS:
                key_codes.add(code)
        for code in caps.get(ecodes.EV_REL, []):
            if isinstance(code, int) and code >= 0:
                rel_codes.add(code)

    if not key_codes:
        key_codes = set(VALID_EV_KEYS)

    return {
        ecodes.EV_KEY: sorted(key_codes),
        ecodes.EV_REL: sorted(rel_codes),
    }


def create_virtual_device(
    virtual_device_name: str,
    devices: Iterable[evdev.InputDevice] = (),
    extra_key_codes: Iterable[int] = (),
) -> UInput:
    """Create a virtual UInput device capable of keyboard and mouse event injection."""
    capabilities = build_virtual_capabilities(devices=devices, extra_key_codes=extra_key_codes)
    return UInput(events=capabilities, name=virtual_device_name)


def grab_devices(devices: Iterable[evdev.InputDevice]) -> list[evdev.InputDevice]:
    """Exclusively grab all target devices, rolling back already-grabbed ones on error."""
    grabbed: list[evdev.InputDevice] = []
    try:
        for dev in devices:
            dev.grab()
            grabbed.append(dev)
            LOGGER.info("Grabbed %s (%s)", dev.path, dev.name)
    except OSError:
        ungrab_devices(grabbed)
        raise
    return grabbed


def ungrab_devices(devices: Iterable[evdev.InputDevice]) -> None:
    """Safely ungrab all devices, ignoring disconnects so every device gets released."""
    for dev in devices:
        try:
            dev.ungrab()
            LOGGER.info("Ungrabbed %s (%s)", dev.path, dev.name)
        except OSError as exc:
            LOGGER.debug("Could not ungrab %s: %s", getattr(dev, "path", "?"), exc)


def safe_write_key(uinput: UInput, key_code: int, value: int, *, syn: bool = True) -> bool:
    """Write an EV_KEY event to UInput safely, returning False if writing fails."""
    try:
        uinput.write(ecodes.EV_KEY, key_code, value)
        if syn:
            uinput.syn()
        return True
    except OSError as exc:
        LOGGER.debug("Failed to write EV_KEY (%s, %s): %s", key_code, value, exc)
        return False


def forward_event(uinput: UInput, event: InputEvent) -> bool:
    """Forward a raw evdev event through UInput safely."""
    try:
        if event.type == ecodes.EV_SYN:
            if event.code == ecodes.SYN_REPORT:
                uinput.syn()
            return True
        if event.type == ecodes.EV_MSC:
            # Skip hardware scan codes during pass-through.
            return True
        uinput.write(event.type, event.code, event.value)
        return True
    except OSError as exc:
        LOGGER.debug(
            "Failed to forward event (type=%s code=%s value=%s): %s",
            event.type,
            event.code,
            event.value,
            exc,
        )
        return False


def release_all_keys(uinput: UInput, pressed_keys: set[int]) -> None:
    """Release all tracked virtual keys so none remain stuck down on shutdown."""
    if not pressed_keys:
        return

    wrote_any = False
    for key_code in list(pressed_keys):
        if safe_write_key(uinput, key_code, 0, syn=False):
            wrote_any = True
    if wrote_any:
        try:
            uinput.syn()
        except OSError as exc:
            LOGGER.debug("Failed to sync after releasing keys: %s", exc)
    pressed_keys.clear()
