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
        ttl = max(300, self.interval * 3)  # outlasts a slow cycle; a clean stop releases it at once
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
        self.release()  # the lock only needs to cover this cycle; other instances may check right after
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

    def release(self) -> None:
        try:
            self.e.db.exec("DELETE FROM app_settings WHERE key='worker_lease' AND value->>'owner' = %s", (self.owner,))
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.release()


def main() -> None:
    """Headless monitor (no web UI): `python -m glowleaf.worker`. Checks Gmail every GLOWLEAF_POLL_INTERVAL_S
    seconds (default 60), runs reminders/timers, sends queued emails and the summary. Meant to run as a macOS
    LaunchAgent so it keeps going without any browser tab open."""
    import signal

    from .api import build_engine
    from .config import load_settings
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    s = load_settings()
    w = Worker(build_engine(s), s.poll_interval_s)
    signal.signal(signal.SIGTERM, lambda *_: w.stop())
    log.info("glowleaf monitor started as %s, every %ss", w.owner, w.interval)
    try:
        w.run()
    finally:
        w.release()


if __name__ == "__main__":
    main()
