# Wayland Macro & Autoclicker Daemon

A lightweight, native Wayland input automation daemon written in Python using `evdev`, `evdev.UInput`, `asyncio`, and `kdotool`. Designed to replace AutoHotkey v2 scripts for Roblox (via Sober) on KDE Plasma 6 (Wayland).

## Requirements

- Linux with Wayland compositor (tested target: CachyOS / KDE Plasma 6)
- Python 3.11+ with `python-evdev`
- `kdotool` (for active window inspection on KDE Plasma)
- Optional: `libnotify` (`notify-send`) for desktop notifications

## Permissions Setup

The daemon reads raw input devices (`/dev/input/event*`) and writes virtual events (`/dev/uinput`).

1. Add your user to the `input` group:
   ```fish
   sudo usermod -aG input $USER
   ```

2. Create a udev rule so `/dev/uinput` is writable by the `input` group:
   ```fish
   echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/99-uinput.rules
   sudo udevadm control --reload-rules
   sudo udevadm trigger
   ```

3. Log out and back in, then verify permissions:
   ```fish
   PYTHONPATH=src python3 -m macro_daemon.main --check-perms
   ```

## Usage

- **Check permissions:**
  ```fish
  PYTHONPATH=src python3 -m macro_daemon.main --check-perms
  ```
- **List detected keyboards and mice:**
  ```fish
  PYTHONPATH=src python3 -m macro_daemon.main --list-devices
  ```
- **Run the daemon:**
  ```fish
  PYTHONPATH=src python3 -m macro_daemon.main --run
  ```

## Configuration

- Edit `config.py` to customize:
  - `TARGET_WINDOW_KEYWORDS` (`sober`, `roblox`)
  - `AUTOCLICKER` toggle buttons (`BTN_EXTRA`, `BTN_MIDDLE`), trigger (`BTN_LEFT`), and `cps`
  - `REMAPPER` suspend key (`KEY_F3`), chat pause/resume keys, `key_remaps`, and `macro_triggers`
- Edit `src/macro_daemon/macros.py` to implement async macro sequences for `r`, `x`, or additional triggers.

## Troubleshooting

- **Permission denied on `/dev/input/event*` or `/dev/uinput`:** Re-run `--check-perms` and ensure your session has the `input` group (`id -nG`).
- **Remaps not firing in Sober/Roblox:** Verify `kdotool getactivewindow getwindowname` prints a title matching `TARGET_WINDOW_KEYWORDS` while the game is focused.
