# RogueKeys

RogueKeys is a lightweight, native Wayland input automation and keybinding daemon written in Python—an AutoHotkey-like tool for Linux. It reads raw hardware input via `evdev` and injects remapped keys, modifier chords, multi-step macros, and rapid-fire clicks through a virtual `UInput` device. Using `kdotool` on KDE Plasma Wayland, bindings can apply globally or switch automatically per active window.

## Features

- **Global & Per-Window Profiles:** Define a global default profile alongside per-window profiles matched by window title or class (case-insensitive substring or regex).
- **True Key & Chord Remapping:** Exclusively grabs physical keyboards/mice with safe `UInput` pass-through so remapped or suppressed keys never leak the original keypress, with full modifier tracking (`Ctrl`, `Shift`, `Alt`, `Super`).
- **Declarative AHK-Style Macros:** Write multi-step sequences directly in `config.py` using `tap`, `click`, `hold`, `sleep`, `rand_sleep`, and `repeat`, or write custom `async` Python macros in `macros.py`.
- **Configurable Rapid-Fire / Autoclicker:** Toggle rapid clicking on any trigger key or mouse button with customizable CPS and randomized jitter.
- **Safety & Context Controls:** Global suspend/resume hotkey, optional per-profile pause keys (e.g., pausing remaps while typing in chat), and guaranteed device ungrabbing + key release on `SIGINT`/`SIGTERM`.

## Documentation

See the full [User Guide](docs/USER_GUIDE.md) for detailed configuration examples (remaps, modifier chords, per-window profiles, `tap`/`click`/`sleep`/`rand_sleep` macros, autoclicker jitter/hold-delay, overlay customization, and multi-config presets).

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
- **Run the daemon (terminal):**
  ```fish
  PYTHONPATH=src python3 -m macro_daemon.main --run
  ```
- **Run with System Tray & Floating Overlay (`PyQt6`):**
  ```fish
  PYTHONPATH=src python3 -m macro_daemon.main --gui
  ```
- **Validate config:**
  ```fish
  PYTHONPATH=src python3 -m macro_daemon.main --validate-config
  ```

## Troubleshooting

- **Permission denied on `/dev/input/event*` or `/dev/uinput`:** Re-run `--check-perms` and ensure your session has the `input` group (`id -nG`).
- **Window profile not matching:** Verify `kdotool getactivewindow getwindowname` and `kdotool getactivewindow getwindowclassname` output matches your profile's `WindowMatcher` rules while the target window is focused.
