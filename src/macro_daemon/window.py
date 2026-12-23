"""Async active-window watcher powered by kdotool."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

LOGGER = logging.getLogger(__name__)


class WindowWatcher:
    """Polls `kdotool getactivewindow getwindowname` and caches target window state."""

    def __init__(
        self,
        keywords: Iterable[str],
        poll_interval_sec: float = 0.25,
    ) -> None:
        self._keywords: tuple[str, ...] = tuple(k.lower() for k in keywords)
        self._poll_interval_sec = poll_interval_sec
        self._active_title: str = ""
        self._is_target: bool = False
        self._task: asyncio.Task[None] | None = None

    @property
    def active_title(self) -> str:
        """Return the most recently observed active window title."""
        return self._active_title

    def matches_title(self, title: str) -> bool:
        """Return True if any configured keyword matches the title (case-insensitive)."""
        lowered = title.lower()
        return any(keyword in lowered for keyword in self._keywords)

    def is_target_active(self) -> bool:
        """Return True if the cached active window matches target keywords."""
        return self._is_target

    async def refresh_once(self) -> bool:
        """Query kdotool once and update cached window state."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "kdotool",
                "getactivewindow",
                "getwindowname",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=1.0)
        except (OSError, asyncio.TimeoutError) as exc:
            LOGGER.debug("kdotool query failed: %s", exc)
            self._active_title = ""
            self._is_target = False
            return False

        if proc.returncode != 0:
            self._active_title = ""
            self._is_target = False
            return False

        title = stdout.decode("utf-8", errors="replace").strip()
        self._active_title = title
        self._is_target = self.matches_title(title)
        return self._is_target

    async def _poll_loop(self) -> None:
        """Continuously poll the active window title until cancelled."""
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
