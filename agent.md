# Project: Wayland Macro & Autoclicker Daemon (Python)

A lightweight, native Wayland input automation daemon written in Python to replace AutoHotkey v2 scripts for Roblox (via Sober) on Linux.

## Environment & Tech Stack
- **OS / Compositor:** CachyOS Linux, KDE Plasma 6 (Wayland), Fish shell
- **Python:** System Python 3 (already installed with `python-evdev`)
- **Window Inspection:** `kdotool` (installed via AUR)
- **Forbidden Libraries:** Do NOT use `pynput`, `pyautogui`, `xdotool`, `python-xlib`, or any X11-only automation packages.
- **Core APIs:**
  - `evdev` for reading raw hardware input events from `/dev/input/event*`
  - `evdev.UInput` for injecting virtual keyboard and mouse events
  - `asyncio` for non-blocking concurrent device listeners and rapid-click loops
  - `subprocess` (async) calling `kdotool getactivewindow getwindowname` (cached/polled) to scope hotkeys to target windows

## Project Structure
Organize the project cleanly using modular `snake_case` Python files:

```text
wayland-macro-daemon/
├── pyproject.toml          # Project metadata & dependencies
├── README.md               # Setup, udev/input group rules, usage, troubleshooting
├── config.py               # User-editable key remaps, CPS/delays, target window rules
├── src/
│   └── macro_daemon/
│       ├── __init__.py
│       ├── main.py         # CLI entry point (--list-devices, --run, --check-perms)
│       ├── devices.py      # /dev/input discovery, virtual UInput creation, feedback-loop guard
│       ├── window.py       # Async kdotool active window watcher with caching
│       ├── autoclicker.py  # XButton2 / MButton toggle + held LButton rapid-click loop
│       ├── remapper.py     # Window-scoped key remaps, F3 suspend, chat pause/unpause
│       └── macros.py       # Async macro sequences (hooks for `r`, `x`, etc.)
└── tests/
    └── test_config.py      # Basic validation for key mappings and config schema
```

## Functional Requirements

### Device Safety & Feedback Loop Prevention
- Always ignore the daemon's own virtual `UInput` device name when scanning `/dev/input/event*`.
- Provide a `--check-perms` flag to verify read access to `/dev/input/event*` (`input` group) and write access to `/dev/uinput`.
- Provide a `--list-devices` flag to inspect connected keyboards and mice.
- Ensure graceful shutdown on `SIGINT`/`SIGTERM` so no virtual keys remain stuck down.

### Autoclicker Module
- Toggle ON/OFF via `BTN_EXTRA` (XButton2/Mouse5) or `BTN_MIDDLE` (MButton).
- When toggled ON and `BTN_LEFT` is held, emit rapid left-clicks via `UInput` at a configurable CPS/interval.
- Emit lightweight status updates (terminal log + optional `notify-send`; structure it cleanly so a frameless PyQt6 overlay can be swapped in later).

### Window-Scoped Remapper & Macro Module
- Active only when `kdotool` reports a window title/class matching `Sober` or `Roblox` (case-insensitive substring match).
- Global `F3` suspend/resume toggle.
- Chat-aware pause/unpause logic (pause remaps when `/` or `Enter` opens chat, resume when `Enter` or `Esc` closes it).
- Centralize all single-key remaps (placeholder entries for `t`, `e`, `c`, `n`, `z`) and macro triggers (`r`, `x`) in `config.py` and `macros.py`.

## Coding Conventions
- Use type hints across all functions and classes.
- Include concise docstrings for public modules, classes, and functions.
- Follow PEP 8 / `ruff` formatting conventions.
- Use Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, `chore:`).
- Keep dependencies minimal—prefer the Python standard library alongside `evdev`.
