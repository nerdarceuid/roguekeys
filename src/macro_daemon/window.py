"""Async active-window watcher and profile selector powered by kdotool."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable

from macro_daemon.profiles import ResolvedProfile, select_active_profile

LOGGER = logging.getLogger(__name__)


async def _run_kdotool(*args: str, timeout_sec: float = 1.0) -> str | None:
    """Run a kdotool command safely, killing it if it times out."""
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "kdotool",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        LOGGER.debug("kdotool %s timed out", " ".join(args))
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
        return None
    except OSError as exc:
        LOGGER.debug("kdotool query failed: %s", exc)
        return None

    if proc.returncode != 0:
        return None
    return stdout.decode("utf-8", errors="replace").strip()


class WindowWatcher:
    """Polls active window title/class via kdotool and selects the matching profile."""

    def __init__(
        self,
        global_profile: ResolvedProfile,
        window_profiles: Iterable[ResolvedProfile] = (),
        poll_interval_sec: float = 0.25,
        on_profile_change: Callable[[ResolvedProfile], None] | None = None,
    ) -> None:
        self._global_profile = global_profile
        self._window_profiles: tuple[ResolvedProfile, ...] = tuple(window_profiles)
        self._poll_interval_sec = poll_interval_sec
        self._on_profile_change = on_profile_change

        self._active_title: str = ""
        self._active_class: str = ""
        self._active_profile: ResolvedProfile = global_profile
        self._task: asyncio.Task[None] | None = None

    @property
    def active_title(self) -> str:
        """Return the most recently observed active window title."""
        return self._active_title

    @property
    def active_class(self) -> str:
        """Return the most recently observed active window class."""
        return self._active_class

    @property
    def active_profile(self) -> ResolvedProfile:
        """Return the currently active resolved profile."""
        return self._active_profile

    @property
    def has_window_match(self) -> bool:
        """Return True when a per-window profile (not global fallback) is active."""
        return not self._active_profile.is_global

    def update_profiles(
        self,
        global_profile: ResolvedProfile,
        window_profiles: Iterable[ResolvedProfile] = (),
        poll_interval_sec: float | None = None,
    ) -> ResolvedProfile:
        """Replace profile definitions (e.g. after hot-reload) and re-evaluate active window."""
        self._global_profile = global_profile
        self._window_profiles = tuple(window_profiles)
        if poll_interval_sec is not None and poll_interval_sec > 0:
            self._poll_interval_sec = poll_interval_sec

        next_profile = select_active_profile(
            title=self._active_title,
            window_class=self._active_class,
            global_profile=self._global_profile,
            window_profiles=self._window_profiles,
        )
        self._active_profile = next_profile
        if self._on_profile_change is not None:
            self._on_profile_change(next_profile)
        return next_profile

    def update_window_state(self, title: str, window_class: str = "") -> ResolvedProfile:
        """Update cached title/class and switch active profile if matched differently."""
        self._active_title = title
        self._active_class = window_class

        next_profile = select_active_profile(
            title=title,
            window_class=window_class,
            global_profile=self._global_profile,
            window_profiles=self._window_profiles,
        )
        if next_profile.name != self._active_profile.name:
            LOGGER.info(
                "Switched profile: %s -> %s (title=%r, class=%r)",
                self._active_profile.name,
                next_profile.name,
                title,
                window_class,
            )
            self._active_profile = next_profile
            if self._on_profile_change is not None:
                self._on_profile_change(next_profile)
        return self._active_profile

    async def refresh_once(self) -> ResolvedProfile:
        """Query kdotool for the active window title/class and update profile state."""
        title_result, class_result = await asyncio.gather(
            _run_kdotool("getactivewindow", "getwindowname"),
            _run_kdotool("getactivewindow", "getwindowclassname"),
        )
        title = title_result or ""
        window_class = class_result or ""
        return self.update_window_state(title, window_class)

    async def _poll_loop(self) -> None:
        """Continuously poll the active window until cancelled."""
        while True:
            await self.refresh_once()
            await asyncio.sleep(self._poll_interval_sec)

    def start(self) -> None:
        """Start background polling if not already running."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._poll_loop(), name="window-watcher")

    async def stop(self) -> None:
        """Cancel background polling and wait for clean exit."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
