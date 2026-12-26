"""Coordinate live broker signals with periodic reconciliation and local notifications."""

import sqlite3
import threading
from datetime import UTC, datetime, timedelta

from invest_client import InvestError

POLL_INTERVAL = timedelta(seconds=60)
RECONCILE_INTERVAL = timedelta(minutes=5)
BLOCK_JOURNAL = {"rate_limit", "disconnected", "wrong_token", "invalid_token", "access_denied", "no_read_access",
                 "write_access", "broker_pause_active", "service_stopping"}


class InvestUpdater:
    def __init__(self, snapshot, journal, *, configured=lambda: True, clock=lambda: datetime.now(UTC)):
        self.snapshot = snapshot
        self.journal = journal
        self.clock = clock
        self.configured = configured
        self._changed = threading.Condition()
        self._reconciling = threading.Lock()
        self._closed = False
        self._thread = None
        self._stream = False
        self._generation = 0
        self._verified_generation = None
        self._reason = None
        self._transport = None
        self._market = None
        self._attempt = None
        self._success = None
        self._next = None
        self._pause = None
        self._snapshot_version = 0
        self._event = 0
        self.after_cycle = None
        self._again = False

    def start(self):
        with self._changed:
            if self._thread is None and not self._closed:
                self._thread = threading.Thread(target=self._run, name="finance-hub-reconcile", daemon=True)
                self._thread.start()

    def close(self):
        with self._changed:
            self._closed = True
            self._changed.notify_all()
            worker = self._thread
        if worker is not None:
            worker.join()

    def _notify(self):
        self._event += 1
        self._changed.notify_all()

    def stream_ready(self):
        with self._changed:
            if self._stream:
                return
            self._stream = True
            self._transport = None
            self._generation += 1
            self._next = self.clock()
            self._notify()

    def stream_failure(self, reason):
        with self._changed:
            if self._stream:
                self._next = self.clock()
                self._generation += 1
            if reason == "rate_limit":
                self._pause_until(self.clock())
            if self._stream or self._transport != reason:
                self._stream = False
                self._transport = reason
                self._market = None
                self._notify()

    def market_state(self, state):
        with self._changed:
            if state != self._market:
                self._market = state
                self._notify()

    def data_published(self, version=None):
        with self._changed:
            if version is not None:
                self._snapshot_version = max(version, self._snapshot_version)
            self._notify()

    def signals(self, event, timeout):
        with self._changed:
            self._changed.wait_for(lambda: self._closed or self._event != event, timeout=timeout)
            return (None if self._closed else self._status(self.clock())), self._event

    def broker_paused(self):
        with self._changed:
            return self._pause is not None and self.clock() < self._pause

    def _pause_until(self, now, seconds=60):
        until = now + max(POLL_INTERVAL, timedelta(seconds=seconds))
        self._pause = max(until, self._pause or until)

    def rate_limited(self, seconds=60):
        with self._changed:
            self._pause_until(self.clock(), seconds)
            self._notify()

    def request_reconcile(self):
        with self._changed:
            self._next = self.clock()
            self._again = True
            self._changed.notify_all()

    def due(self):
        with self._changed:
            return self._due(self.clock())

    def _due(self, now):
        return not self._closed and (self._pause is None or now >= self._pause) and (self._next is None or now >= self._next)

    def _run(self):
        while True:
            with self._changed:
                while not self._due(self.clock()):
                    if self._closed:
                        return
                    self._changed.wait(timeout=1)
            self.reconcile()

    def reconcile(self, now=None):
        with self._reconciling:
            with self._changed:
                start = self.clock() if now is None else now
                if self._closed or (self._pause is not None and start < self._pause):
                    return self._status(start)
                generation, last_success = self._generation, self._success
                self._again = False
                self._attempt = start
                self._notify()
            version, error = None, None
            try:
                version = self.snapshot()
            except InvestError as failure:
                error = failure.code
            except sqlite3.Error:
                error = "storage_unavailable"
            if error not in BLOCK_JOURNAL:
                try:
                    self.journal(start, last_success)
                except InvestError as failure:
                    if failure.code == "rate_limit" or error is None:
                        error = failure.code
                except sqlite3.Error:
                    error = error or "storage_unavailable"
            if self.after_cycle and error is None:
                self.after_cycle(start)
            with self._changed:
                finished = self.clock() if now is None else now
                if version is not None:
                    self._snapshot_version = max(version, self._snapshot_version)
                self._reason = error
                if generation == self._generation:
                    interval = RECONCILE_INTERVAL if self._stream and error is None and not self.after_cycle else POLL_INTERVAL
                    self._next = finished if self._again else start + interval
                    if error is None:
                        self._verified_generation = generation
                        self._success = start
                if error == "rate_limit" and (self._pause is None or self._pause <= finished):
                    self._pause_until(finished)
                self._notify()
                return self._status(finished)

    def _status(self, now):
        pending = self._verified_generation != self._generation
        outdated = self._success is not None and now - self._success >= RECONCILE_INTERVAL
        if self._pause is not None and now < self._pause:
            state = "paused"
        elif not self.configured() or self._reason in {"disconnected", "wrong_token", "invalid_token", "access_denied",
                                                       "no_read_access", "write_access"}:
            state = "disconnected"
        elif outdated:
            state = "stale"
        elif pending or self._success is None:
            state = "reconciling"
        elif self._market == "closed" and self._stream:
            state = "market_closed"
        else:
            state = "fresh"
        return {"state": state, "mode": "stream" if self._stream else "polling",
                "reason": self._reason or self._transport, "market": self._market,
                "retryAt": self._pause.isoformat() if state=="paused" else None,
                "lastAttemptAt": self._attempt.isoformat() if self._attempt else None,
                "lastSuccessAt": self._success.isoformat() if self._success else None,
                "snapshotVersion": self._snapshot_version}

    def status(self):
        with self._changed:
            return self._status(self.clock())
