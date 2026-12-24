"""XDG config discovery and desktop launcher installation helpers."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def get_xdg_config_path() -> Path:
    """Return the XDG user config path (~/.config/roguekeys/config.py)."""
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "roguekeys" / "config.py"


def get_xdg_configs_dir() -> Path:
    """Return the XDG user presets directory (~/.config/roguekeys/configs/)."""
    return get_xdg_config_path().parent / "configs"


def discover_config_presets(
    active_config_path: Path,
    repo_default_path: Path,
) -> list[Path]:
    """Discover available config preset files across XDG and repository directories."""
    candidates: list[Path] = [active_config_path]

    xdg_main = get_xdg_config_path()
    if xdg_main.is_file():
        candidates.append(xdg_main)

    xdg_dir = get_xdg_configs_dir()
    if xdg_dir.is_dir():
        candidates.extend(sorted(xdg_dir.glob("*.py")))

    repo_dir = repo_default_path.parent / "configs"
    if repo_dir.is_dir():
        candidates.extend(sorted(repo_dir.glob("*.py")))

    if repo_default_path.is_file():
        candidates.append(repo_default_path)

    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        resolved = path.expanduser().resolve()
        if resolved not in seen and resolved.is_file():
            seen.add(resolved)
            unique.append(resolved)
    return unique


def resolve_config_path(
    explicit_path: Path | None,
    repo_default_path: Path,
) -> Path:
    """Resolve the active config.py path.

    Priority:
    1. Explicit --config PATH
    2. $XDG_CONFIG_HOME/roguekeys/config.py (or ~/.config/roguekeys/config.py) if present
    3. Repository default config.py
    """
    if explicit_path is not None:
        return explicit_path.expanduser().resolve()

    xdg_path = get_xdg_config_path()
    if xdg_path.is_file():
        return xdg_path

    return repo_default_path


def ensure_user_config(repo_default_path: Path, target_path: Path | None = None) -> Path:
    """Ensure a writable user config exists at ~/.config/roguekeys/config.py."""
    dest = target_path or get_xdg_config_path()
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_default_path, dest)
    return dest


def render_desktop_entry(
    python_executable: Path,
    project_root: Path,
    config_path: Path | None = None,
) -> str:
    """Render an XDG .desktop entry launching RogueKeys on demand (--gui)."""
    src_dir = project_root / "src"
    exec_parts = [
        "env",
        f"PYTHONPATH={src_dir}",
        str(python_executable),
        "-m",
        "macro_daemon.main",
        "--gui",
    ]
    if config_path is not None:
        exec_parts.extend(["--config", str(config_path)])

    exec_line = " ".join(exec_parts)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=RogueKeys\n"
        "GenericName=Wayland AutoHotkey Daemon\n"
        "Comment=Native Wayland key remapper, macro engine, and autoclicker\n"
        f"Exec={exec_line}\n"
        "Icon=input-keyboard\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "StartupNotify=false\n"
    )


def install_desktop_entry(
    project_root: Path,
    applications_dir: Path | None = None,
    config_path: Path | None = None,
    python_executable: Path | None = None,
) -> Path:
    """Install roguekeys.desktop into ~/.local/share/applications/."""
    target_dir = applications_dir or (Path.home() / ".local" / "share" / "applications")
    target_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = target_dir / "roguekeys.desktop"

    py_exec = python_executable or Path(sys.executable)
    content = render_desktop_entry(
        python_executable=py_exec,
        project_root=project_root,
        config_path=config_path,
    )
    desktop_file.write_text(content, encoding="utf-8")
    return desktop_file
