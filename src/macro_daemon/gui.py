"""PyQt6 System Tray and frameless floating status overlay for RogueKeys."""

from __future__ import annotations

import asyncio
import logging
import signal
import subprocess
import sys
import threading
from pathlib import Path

from macro_daemon.desktop import discover_config_presets, resolve_config_path
from macro_daemon.main import DEFAULT_CONFIG_PATH, DaemonController, DaemonHooks, run_daemon
from macro_daemon.profiles import OverlayConfig, compute_overlay_position

LOGGER = logging.getLogger(__name__)


def _require_pyqt6() -> tuple[object, ...]:
    """Import PyQt6 lazily so headless CLI mode has zero GUI dependencies."""
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
    except ImportError as exc:
        raise RuntimeError(
            "PyQt6 is required for --gui mode.\n"
            "Install it on CachyOS/Arch with: sudo pacman -S python-pyqt6"
        ) from exc
    return QtCore, QtGui, QtWidgets


def run_gui(
    *,
    grab: bool | None = None,
    watch: bool = True,
    config_path: Path | None = None,
) -> int:
    """Launch the RogueKeys System Tray app, floating overlay, and background daemon."""
    try:
        QtCore, QtGui, QtWidgets = _require_pyqt6()
    except RuntimeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1

    class _DaemonSignals(QtCore.QObject):  # type: ignore[misc]
        status_changed = QtCore.pyqtSignal(bool, bool, str)
        overlay_changed = QtCore.pyqtSignal(object)
        daemon_exited = QtCore.pyqtSignal(int)

    class _OverlayWidget(QtWidgets.QWidget):  # type: ignore[misc]
        """Frameless, always-on-top, non-activating, click-through status indicator."""

        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle("RogueKeys Status")
            self.setWindowFlags(
                QtCore.Qt.WindowType.FramelessWindowHint
                | QtCore.Qt.WindowType.WindowStaysOnTopHint
                | QtCore.Qt.WindowType.Tool
                | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
                | QtCore.Qt.WindowType.WindowTransparentForInput
            )
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)

            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            self._label = QtWidgets.QLabel()
            self._label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self._label)

            self._overlay_cfg = OverlayConfig()
            self._autoclicker_on = False
            self._suspended = False
            self._user_hidden = False
            self._target_pos: tuple[int, int] | None = None

        def set_user_hidden(self, hidden: bool) -> None:
            """Manually hide/show the overlay from the tray menu."""
            self._user_hidden = hidden
            self._refresh_visual()

        def update_config(self, cfg: OverlayConfig) -> None:
            """Apply new OverlayConfig dimensions and placement."""
            self._overlay_cfg = cfg
            self.setFixedSize(cfg.width, cfg.height)
            self._position_overlay()
            self._refresh_visual()

        def update_status(self, autoclicker_on: bool, suspended: bool) -> None:
            """Update displayed ON/OFF/SUSPENDED state."""
            self._autoclicker_on = autoclicker_on
            self._suspended = suspended
            self._refresh_visual()

        def _position_overlay(self) -> None:
            """Position the overlay on the primary screen (plus kdotool move for KDE Wayland)."""
            screen = QtGui.QGuiApplication.primaryScreen()
            if screen is None:
                return
            geom = screen.availableGeometry()
            x, y = compute_overlay_position(geom.width(), geom.height(), self._overlay_cfg)
            target_x = geom.x() + x
            target_y = geom.y() + y
            self._target_pos = (target_x, target_y)
            self.move(target_x, target_y)
            QtCore.QTimer.singleShot(50, self._sync_wayland_position)

        def _sync_wayland_position(self) -> None:
            """Move overlay via kdotool so KDE Plasma Wayland honors exact placement."""
            if self._target_pos is None or not self.isVisible():
                return
            tx, ty = self._target_pos
            try:
                subprocess.Popen(
                    [
                        "kdotool",
                        "search",
                        "--name",
                        "^RogueKeys Status$",
                        "windowmove",
                        str(tx),
                        str(ty),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass

        def _refresh_visual(self) -> None:
            cfg = self._overlay_cfg
            if not cfg.enabled or self._user_hidden:
                self.hide()
                return
            if not self._autoclicker_on and not cfg.show_when_off and not self._suspended:
                self.hide()
                return

            image_path = cfg.on_image if self._autoclicker_on else cfg.off_image
            if image_path:
                expanded = str(Path(image_path).expanduser())
                pixmap = QtGui.QPixmap(expanded)
                if not pixmap.isNull():
                    scaled = pixmap.scaled(
                        cfg.width,
                        cfg.height,
                        QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        QtCore.Qt.TransformationMode.SmoothTransformation,
                    )
                    self._label.setStyleSheet("")
                    self._label.setText("")
                    self._label.setPixmap(scaled)
                    self.show()
                    QtCore.QTimer.singleShot(50, self._sync_wayland_position)
                    return

            self._label.setPixmap(QtGui.QPixmap())
            if self._suspended:
                bg = "#64748b"
                text = "PAUSED"
            elif self._autoclicker_on:
                bg = cfg.on_color
                text = "CLICK\nON"
            else:
                bg = cfg.off_color
                text = "CLICK\nOFF"

            self._label.setText(text)
            self._label.setStyleSheet(
                f"background-color: {bg}; color: white; font-weight: bold; "
                "font-size: 13px; border-radius: 10px;"
            )
            self.show()
            QtCore.QTimer.singleShot(50, self._sync_wayland_position)

    def _build_tray_icon(active: bool, suspended: bool) -> object:
        """Draw a crisp 64x64 tray icon without requiring external icon assets."""
        pixmap = QtGui.QPixmap(64, 64)
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

        color = "#64748b" if suspended else ("#22c55e" if active else "#3b82f6")
        painter.setBrush(QtGui.QColor(color))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawRoundedRect(4, 4, 56, 56, 14, 14)

        painter.setPen(QtGui.QColor("white"))
        font = painter.font()
        font.setPointSize(24)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, "RK")
        painter.end()
        return QtGui.QIcon(pixmap)

    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("RogueKeys")

    signals = _DaemonSignals()
    overlay = _OverlayWidget()
    resolved_cfg_path = resolve_config_path(config_path, DEFAULT_CONFIG_PATH)

    state: dict[str, object] = {
        "controller": None,
        "loop": None,
        "stop_event": None,
        "exit_code": 0,
    }

    def _daemon_thread_main() -> None:
        async def _runner() -> int:
            stop_event = asyncio.Event()
            state["stop_event"] = stop_event

            def _on_ready(controller: DaemonController, loop: asyncio.AbstractEventLoop) -> None:
                state["controller"] = controller
                state["loop"] = loop

            hooks = DaemonHooks(
                on_ready=_on_ready,
                on_status_change=lambda ac_on, susp, prof: signals.status_changed.emit(
                    ac_on, susp, prof
                ),
                on_overlay_change=lambda cfg: signals.overlay_changed.emit(cfg),
                external_stop_event=stop_event,
                install_signal_handlers=False,
            )
            return await run_daemon(
                grab=grab,
                watch=watch,
                config_path=config_path,
                hooks=hooks,
            )

        code = asyncio.run(_runner())
        state["exit_code"] = code
        signals.daemon_exited.emit(code)

    tray = QtWidgets.QSystemTrayIcon(_build_tray_icon(active=False, suspended=False), app)
    menu = QtWidgets.QMenu()

    status_action = menu.addAction("Profile: starting...")
    status_action.setEnabled(False)
    menu.addSeparator()

    suspend_action = menu.addAction("Suspend / Resume")
    reload_action = menu.addAction("Reload Config")
    configs_menu = menu.addMenu("Switch Config")
    overlay_action = menu.addAction("Show Overlay")
    overlay_action.setCheckable(True)
    overlay_action.setChecked(True)
    open_cfg_action = menu.addAction("Open Config Folder")
    menu.addSeparator()
    quit_action = menu.addAction("Quit RogueKeys")

    tray.setContextMenu(menu)
    tray.setToolTip("RogueKeys — Wayland AutoHotkey Daemon")
    tray.show()

    def _call_on_daemon_loop(fn: object) -> None:
        loop = state.get("loop")
        if isinstance(loop, asyncio.AbstractEventLoop) and not loop.is_closed():
            loop.call_soon_threadsafe(fn)  # type: ignore[arg-type]

    def _on_suspend_clicked() -> None:
        controller = state.get("controller")
        if isinstance(controller, DaemonController):
            _call_on_daemon_loop(controller.toggle_suspend)

    def _on_reload_clicked() -> None:
        controller = state.get("controller")
        if isinstance(controller, DaemonController):
            _call_on_daemon_loop(controller.reload)

    def _populate_configs_menu() -> None:
        configs_menu.clear()
        controller = state.get("controller")
        active_path = (
            controller.config_path
            if isinstance(controller, DaemonController)
            else resolved_cfg_path
        )
        presets = discover_config_presets(active_path, DEFAULT_CONFIG_PATH)
        for preset in presets:
            label = f"{preset.parent.name}/{preset.name}" if preset.parent.name == "configs" else preset.name
            action = configs_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(preset == active_path.resolve())
            action.triggered.connect(
                lambda _checked=False, p=preset: (
                    _call_on_daemon_loop(lambda path=p: controller.switch_config(path))
                    if isinstance(controller, DaemonController)
                    else None
                )
            )

    def _on_toggle_overlay(checked: bool) -> None:
        overlay.set_user_hidden(not checked)

    def _on_open_config_dir() -> None:
        controller = state.get("controller")
        active_path = (
            controller.config_path
            if isinstance(controller, DaemonController)
            else resolved_cfg_path
        )
        subprocess.Popen(["xdg-open", str(active_path.parent)])

    def _request_quit() -> None:
        stop_event = state.get("stop_event")
        loop = state.get("loop")
        if (
            isinstance(stop_event, asyncio.Event)
            and isinstance(loop, asyncio.AbstractEventLoop)
            and not loop.is_closed()
        ):
            loop.call_soon_threadsafe(stop_event.set)
        else:
            app.quit()

    def _on_status_changed(autoclicker_on: bool, suspended: bool, profile_name: str) -> None:
        mode = "SUSPENDED" if suspended else ("CLICK ON" if autoclicker_on else "ACTIVE")
        status_action.setText(f"Profile: {profile_name} ({mode})")
        suspend_action.setText("Resume" if suspended else "Suspend")
        tray.setIcon(_build_tray_icon(active=autoclicker_on, suspended=suspended))
        tray.setToolTip(f"RogueKeys — {profile_name} ({mode})")
        overlay.update_status(autoclicker_on, suspended)

    def _on_daemon_exited(code: int) -> None:
        overlay.hide()
        tray.hide()
        app.exit(code)

    suspend_action.triggered.connect(_on_suspend_clicked)
    reload_action.triggered.connect(_on_reload_clicked)
    configs_menu.aboutToShow.connect(_populate_configs_menu)
    overlay_action.toggled.connect(_on_toggle_overlay)
    open_cfg_action.triggered.connect(_on_open_config_dir)
    quit_action.triggered.connect(_request_quit)

    signals.status_changed.connect(_on_status_changed)
    signals.overlay_changed.connect(overlay.update_config)
    signals.daemon_exited.connect(_on_daemon_exited)

    # Allow Ctrl+C in terminal to quit Qt cleanly.
    signal.signal(signal.SIGINT, lambda *_: _request_quit())
    sig_timer = QtCore.QTimer()
    sig_timer.timeout.connect(lambda: None)
    sig_timer.start(250)

    worker = threading.Thread(target=_daemon_thread_main, name="roguekeys-daemon", daemon=True)
    worker.start()

    exit_code = int(app.exec())
    worker.join(timeout=3.0)
    return exit_code
