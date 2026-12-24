# RogueKeys User Guide

RogueKeys is a native Wayland AutoHotkey-like daemon for Linux (built with `evdev`, `evdev.UInput`, `asyncio`, `kdotool`, and optional `PyQt6`). This guide covers setup, running the tray/CLI, writing configs, managing multiple presets, and troubleshooting.

---

## 1. Installation & System Setup

### Dependencies (CachyOS / Arch Linux)
- **Required:** Python 3.11+, `python-evdev`, `kdotool` (AUR)
- **Optional (GUI Tray & Overlay):** `python-pyqt6`
- **Optional (Desktop Notifications):** `libnotify` (`notify-send`)

```fish
sudo pacman -S python-evdev python-pyqt6 libnotify
# kdotool via AUR helper (e.g. paru or yay):
paru -S kdotool
```

### Input & `/dev/uinput` Permissions
RogueKeys reads raw hardware events from `/dev/input/event*` and injects virtual events via `/dev/uinput`.

1. Add your user to the `input` group:
   ```fish
   sudo usermod -aG input $USER
   ```
2. Create a udev rule for `/dev/uinput`:
   ```fish
   echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/99-uinput.rules
   sudo udevadm control --reload-rules
   sudo udevadm trigger
   ```
3. **Log out and back in** (or reboot) so the `input` group applies to your session, then verify:
   ```fish
   cd ~/Documents/roguekeys
   PYTHONPATH=src python3 -m macro_daemon.main --check-perms
   PYTHONPATH=src python3 -m macro_daemon.main --list-devices
   ```

---

## 2. Running RogueKeys

### On-Demand System Tray & Floating Overlay (`--gui`)
Runs RogueKeys in your KDE system tray (**RK** icon) with a frameless floating status overlay. When you click **Quit RogueKeys**, the daemon stops completely and ungrabs all devices.

```fish
cd ~/Documents/roguekeys
PYTHONPATH=src python3 -m macro_daemon.main --gui
```

**Tray Menu Actions:**
- **Profile / Mode Status:** Shows active profile and whether RogueKeys is `ACTIVE`, `CLICK ON`, or `SUSPENDED`.
- **Suspend / Resume:** Pause or resume all remaps, macros, and autoclicker rules.
- **Reload Config:** Manually reload the active config file.
- **Switch Config:** Live-switch between presets in `~/.config/roguekeys/configs/` (or `configs/`) without restarting.
- **Show Overlay:** Toggle visibility of the floating status badge.
- **Open Config Folder:** Opens the directory containing your active config.
- **Quit RogueKeys:** Cleanly stops the daemon, releases all virtual keys, and ungrabs devices.

### Add to KDE Application Menu (`--install-desktop`)
```fish
cd ~/Documents/roguekeys
PYTHONPATH=src python3 -m macro_daemon.main --install-desktop
```
This installs `~/.local/share/applications/roguekeys.desktop` so you can launch **RogueKeys** directly from your KDE application launcher.

### Terminal Mode (`--run`) & Other CLI Flags
```fish
# Run in terminal foreground (Ctrl+C to stop)
PYTHONPATH=src python3 -m macro_daemon.main --run

# Validate config without starting the daemon
PYTHONPATH=src python3 -m macro_daemon.main --validate-config

# Run with a specific preset file
PYTHONPATH=src python3 -m macro_daemon.main --config ~/.config/roguekeys/configs/my_preset.py --gui

# Debug without grabbing hardware devices
PYTHONPATH=src python3 -m macro_daemon.main --run --no-grab

# Disable automatic reload on file save (SIGHUP still reloads)
PYTHONPATH=src python3 -m macro_daemon.main --run --no-watch
```

### Optional AppImage Packaging
```fish
./packaging/build_appimage.sh
```
Stages the AppDir under `build/appdir/` and builds `dist/RogueKeys-x86_64.AppImage` when `appimagetool` is installed.

---

## 3. Config Discovery, Multiple Presets & Hot-Reload

### Config Lookup Priority
1. Explicit `--config /path/to/file.py`
2. `~/.config/roguekeys/config.py` (or `$XDG_CONFIG_HOME/roguekeys/config.py`) if it exists
3. Repository `./config.py`

> **Tip:** Copy `./config.py` to `~/.config/roguekeys/config.py` so your personal bindings stay outside the Git repo.

### Multiple Config Presets
Place additional `.py` presets in `~/.config/roguekeys/configs/` (or `./configs/`):
```text
~/.config/roguekeys/
├── config.py
└── configs/
    ├── game_one.py
    └── coding.py
```
Any `.py` file inside `configs/` appears automatically under **RK Tray → Switch Config**. Clicking a preset loads it live without restarting.

### Live Auto-Reload & Safe Rollback
When `AUTO_RELOAD = True` (default), saving your active config file reloads it automatically within `RELOAD_INTERVAL_SEC` (default `1.0s`). You can also trigger a reload via `pkill -HUP -f macro_daemon`.

If you save a syntax error or invalid key name while editing, RogueKeys logs/notifies the error and **keeps your previous valid config running**.

---

## 4. Configuration Reference (`config.py`)

### Key & Mouse Button Names
Keys are case-insensitive strings or `evdev.ecodes` integers:
- **Letters & Numbers:** `"a"`–`"z"`, `"0"`–`"9"`
- **Function Keys:** `"f1"`–`"f24"`
- **Navigation & Editing:** `"esc"`, `"enter"`, `"space"`, `"tab"`, `"backspace"`, `"del"`, `"ins"`, `"capslock"`, `"up"`, `"down"`, `"left"`, `"right"`, `"home"`, `"end"`, `"pgup"`, `"pgdn"`
- **Punctuation:** `"slash"` (`/`), `"backslash"` (`\`), `"semicolon"` (`;`), `"equal"` (`=`), `"minus"` (`-`), `"plus"`
- **Mouse Buttons:** `"lbutton"`, `"rbutton"`, `"mbutton"`, `"xbutton1"` (`BTN_SIDE` / Mouse4), `"xbutton2"` (`BTN_EXTRA` / Mouse5)

### Modifier Chords
Combine modifiers with `+`:
- Generic modifiers (match left or right): `"ctrl"`, `"shift"`, `"alt"`, `"super"`
- Side-specific modifiers: `"lctrl"`, `"rctrl"`, `"lshift"`, `"rshift"`, `"lalt"`, `"ralt"`, `"lsuper"`, `"rsuper"`
- Examples: `"ctrl+h"`, `"ctrl+alt+k"`, `"shift+space"`, `"lctrl+c"`

Chord matching checks **exact modifier families**: `"ctrl+k"` triggers only when `Ctrl` is held without `Shift`/`Alt`/`Super`, so `"ctrl+shift+k"` won't accidentally trigger `"ctrl+k"`. Conflicting physical modifiers are masked cleanly during chord remaps and restored on release if still physically held.

### Global Settings
```python
VIRTUAL_DEVICE_NAME = "wayland-macro-daemon-uinput"
WINDOW_POLL_INTERVAL_SEC = 0.25
SUSPEND_KEY = "f3"          # Single key ("f3") or chord ("ctrl+alt+f3")
GRAB_DEVICES = True         # Must be True to suppress original remapped keys
NOTIFY_SEND = True          # Desktop notifications on toggle/reload
AUTO_RELOAD = True          # Auto-reload active config on save
RELOAD_INTERVAL_SEC = 1.0
```

### Profiles & Window Matching (`GLOBAL_PROFILE` / `WINDOW_PROFILES`)
`GLOBAL_PROFILE` is active whenever no profile in `WINDOW_PROFILES` matches. Profiles in `WINDOW_PROFILES` are checked in order; the first match wins.

Inspect any focused window's title and class on KDE Plasma Wayland with:
```fish
sleep 2; kdotool getactivewindow getwindowname; kdotool getactivewindow getwindowclassname
```

```python
WINDOW_PROFILES = (
    ProfileConfig(
        name="my-app",
        matcher=WindowMatcher(
            title_substrings=("firefox", "chromium"),  # case-insensitive
            class_substrings=("firefox",),
            # Optional regex matchers:
            # title_regex=r"neovim|vscode",
            # class_regex=r"^code$",
        ),
        key_remaps={
            "capslock": "esc",
            "ctrl+h": "left",
            "f8": "ctrl+c",
        },
        suppressed_keys=("alt+f4",),
        pause_open_keys=("slash", "semicolon"),
        pause_close_keys=("esc", "enter"),
    ),
)
```

### Declarative Macro DSL (`tap`, `click`, `hold`, `sleep`, `rand_sleep`, `repeat`)
Write sequences directly in `macro_bindings` inside `config.py`:
```python
macro_bindings={
    "r": [
        tap("5", hold_sec=0.01),                   # tap key or chord
        sleep(0.15),                               # fixed delay (seconds)
        click("lbutton", count=2, gap_sec=0.02),   # click mouse button
        rand_sleep(0.3, 0.6),                      # random delay in [0.3s, 0.6s]
        hold("w", 0.25),                           # hold key for 0.25s
        repeat(3, tap("space"), sleep(0.05)),      # repeat block 3 times
    ],
    # You can still bind custom async functions from src/macro_daemon/macros.py:
    "x": "macro_x",
}
```
Pressing the same macro key again while a sequence is still running is ignored (overlap guard) so sequences don't interleave.

### Autoclicker / Rapid-Fire (`AutoclickerRule`)
```python
autoclicker=AutoclickerRule(
    enabled=True,
    toggle_keys=("xbutton2", "mbutton"),  # any key/button toggles ON/OFF
    trigger_key="lbutton",                # held key/button that rapid-clicks
    cps=14.0,                             # target clicks per second
    cps_jitter=2.0,                       # randomizes within [12.0, 16.0] CPS (0.0 = fixed)
    hold_delay_sec=0.12,                  # >0: short taps act as normal single clicks; holding starts loop
    notify=True,                          # emit notify-send on toggle
    consume_toggle=False,                 # True suppresses toggle button from reaching apps
)
```

### Floating Status Overlay (`OverlayConfig`)
```python
OVERLAY = OverlayConfig(
    enabled=True,
    width=100,
    height=100,
    anchor="right-center",  # "right-center", "left-center", "top-left", "top-right", "bottom-left", "bottom-right", or (x, y)
    margin=0,               # distance from screen edge in pixels
    on_image=None,          # path to custom ON image, or None for colored text badge
    off_image=None,         # path to custom OFF image, or None for colored text badge
    on_color="#22c55e",
    off_color="#ef4444",
    show_when_off=True,     # False hides the overlay when autoclicker is OFF
)
```

---

## 5. Troubleshooting

- **`FAIL: Read access to 0/N /dev/input/event* devices`:**
  Confirm `input` appears in `id -nG`. If you just ran `sudo usermod -aG input $USER`, log out and log back in (or reboot).
- **`FAIL: No write access to /dev/uinput`:**
  Re-apply `/etc/udev/rules.d/99-uinput.rules` and run `sudo udevadm control --reload-rules && sudo udevadm trigger`.
- **Remapped keys send both the old and new key:**
  Make sure `GRAB_DEVICES = True` and you didn't pass `--no-grab`.
- **Window profile isn't activating:**
  Run `sleep 2; kdotool getactivewindow getwindowname; kdotool getactivewindow getwindowclassname`, switch to your target window, and compare the output with your `WindowMatcher` rules.
- **Check config syntax before launching:**
  Run `PYTHONPATH=src python3 -m macro_daemon.main --validate-config`.
