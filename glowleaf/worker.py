"""Background monitor: every poll interval it reads new Gmail messages, runs reminders/no-response timers,
sends queued emails and the summary. A lease row in Neon keeps a second copy of the app from doing the same work."""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid

from .engine import Engine

log = logging.getLogger("glowleaf.worker")


class Worker(threading.Thread):
    def __init__(self, engine: Engine, interval: int = 60):
        super().__init__(daemon=True, name="glowleaf-worker")
        self.e, self.interval = engine, max(10, interval)
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._wake, self._stop = threading.Event(), threading.Event()
        self.last_run: dict = {}

    def lease(self) -> bool:
        ttl = self.interval * 3
        row = self.e.db.one(
            "INSERT INTO app_settings (key, value) VALUES ('worker_lease', jsonb_build_object('owner', %s::text, "
            "'until', extract(epoch from now()) + %s)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value "
            "WHERE (app_settings.value->>'until')::float < extract(epoch from now()) "
            "OR app_settings.value->>'owner' = %s RETURNING key", (self.owner, ttl, self.owner))
        return row is not None

    def run_once(self) -> dict:
        started = time.time()
        if not self.lease():
            self.last_run = {"at": started, "skipped": "another instance holds the lease"}
            return self.last_run
        out = {"at": started}
        try:
            out["poll"] = self.e.poll()
        except Exception as ex:  # noqa: BLE001 — one bad cycle must not kill the monitor
            log.exception("poll failed")
            out["poll_error"] = str(ex)
        try:
            out["tick"] = self.e.tick()
        except Exception as ex:  # noqa: BLE001
            log.exception("tick failed")
            out["tick_error"] = str(ex)
        out["took_s"] = round(time.time() - started, 1)
        self.last_run = out
        return out

    def run(self) -> None:
        try:
            n = self.e.recover_after_restart()
            if n:
                log.warning("%d email(s) were mid-send when the app stopped; marked uncertain", n)
        except Exception:  # noqa: BLE001
            log.exception("restart recovery failed")
        while not self._stop.is_set():
            self.run_once()
            self._wake.wait(self.interval)
            self._wake.clear()

    def trigger(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
