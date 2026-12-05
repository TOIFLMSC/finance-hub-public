"""Fetch and retain investment prices, issuer events, and broker reports."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Lock

from invest_client import InvestError, utc_text

SOURCE = "t-invest-rest"


def time_windows(start, end):
    current = datetime.fromisoformat(start)
    until = datetime.fromisoformat(end)
    while current <= until:
        next_year = datetime(current.year + 1, 1, 1, tzinfo=UTC)
        boundary = min(until, next_year - timedelta(microseconds=1))
        yield current.isoformat(timespec="microseconds"), boundary.isoformat(timespec="microseconds")
        current = next_year


def to_payload(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class InvestMarket:
    def __init__(self, database):
        self.database = database
        self._instrument_locks = tuple(Lock() for _ in range(37))
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS invest_instrument (
                    uid TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invest_candle (
                    uid TEXT NOT NULL, occurred TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(uid, occurred)
                );
                CREATE TABLE IF NOT EXISTS invest_issuer_event (
                    uid TEXT NOT NULL, occurred TEXT NOT NULL, source_time TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(uid, occurred, payload)
                );
                CREATE TABLE IF NOT EXISTS invest_issuer_check (
                    uid TEXT PRIMARY KEY, start TEXT NOT NULL, end TEXT NOT NULL, checked TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invest_price_check (
                    uid TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, checked TEXT NOT NULL,
                    PRIMARY KEY(uid,start,end)
                );
                CREATE TABLE IF NOT EXISTS invest_issuer_history_check (
                    uid TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, checked TEXT NOT NULL,
                    PRIMARY KEY(uid,start,end)
                );
                CREATE TABLE IF NOT EXISTS invest_report (
                    account TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                    task TEXT, state TEXT NOT NULL, reason TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(account, start, end)
                );
            """)
            if "source_time" not in {row[1] for row in db.execute("PRAGMA table_info(invest_issuer_event)")}:
                db.execute("ALTER TABLE invest_issuer_event ADD COLUMN source_time TEXT")
            db.execute("""UPDATE invest_issuer_event SET source_time=occurred
                WHERE source_time IS NULL AND json_extract(payload,'$.kind')='coupon'""")

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def refresh(self, client, uid, start, end, *, redemptions=False):
        with self._instrument_locks[hash(uid) % len(self._instrument_locks)]:
            return self._refresh(client, uid, start, end, redemptions=redemptions, prices=True)

    def instrument(self, client, uid, *, currency_figi=None):
        with closing(self._connect()) as db:
            cached = db.execute("SELECT payload FROM invest_instrument WHERE uid=?",(uid,)).fetchone()
        instrument = (json.loads(cached["payload"]) if cached else client.get_currency_terms(uid,figi=currency_figi)
                      if currency_figi else client.get_instrument(uid))
        if instrument.get("kind")=="currency" and not instrument.get("isoCurrencyName"):
            instrument |= client.get_currency_terms(uid,figi=currency_figi)
        with closing(self._connect()) as db, db:
            db.execute("""INSERT INTO invest_instrument VALUES (?,?)
                ON CONFLICT(uid) DO UPDATE SET payload=excluded.payload""",(uid,to_payload(instrument)))
        return instrument

    def refresh_prices(self, client, uid, start, end, *, now,currency_figi=None):
        start, end = utc_text(start),utc_text(end)
        with self._instrument_locks[hash(uid) % len(self._instrument_locks)]:
            instrument=self.instrument(client,uid,currency_figi=currency_figi)
            if instrument.get("kind")=="currency":
                return {"instrument":instrument,"candles":[]}
            checked=utc_text(now.isoformat())
            cutoff=utc_text((now-timedelta(hours=6)).isoformat())
            for lower,upper in time_windows(start,end):
                with closing(self._connect()) as db:
                    cached=db.execute("""SELECT 1 FROM invest_price_check
                        WHERE uid=? AND start<=? AND end>=? AND checked>=?""",(uid,lower,upper,cutoff)).fetchone()
                if cached:
                    continue
                prices=client.get_daily_candles(instrument,lower,upper)
                with closing(self._connect()) as db, db:
                    db.executemany("""INSERT INTO invest_candle VALUES (?,?,?)
                        ON CONFLICT(uid,occurred) DO UPDATE SET payload=excluded.payload""",
                                   ((uid,item["time"],to_payload(item)) for item in prices if lower<=item["time"]<=upper))
                    db.execute("""INSERT INTO invest_price_check VALUES (?,?,?,?)
                        ON CONFLICT(uid,start,end) DO UPDATE SET checked=excluded.checked""",(uid,lower,upper,checked))
            return self.get_market_data(uid,start,end)

    def cache_reference_prices(self,uid,prices):
        with closing(self._connect()) as db, db:
            db.executemany("INSERT OR IGNORE INTO invest_candle VALUES (?,?,?)",
                           ((uid,day+"T16:00:00.000000+00:00",to_payload(point)) for day,point in prices.items()))

    def refresh_issuer_events(self, client, uid, start, end, *, now):
        start, end = utc_text(start), utc_text(end)
        cutoff = utc_text((now - timedelta(hours=1)).isoformat())
        with self._instrument_locks[hash(uid) % len(self._instrument_locks)]:
            with closing(self._connect()) as db:
                fresh = db.execute("""SELECT 1 FROM invest_issuer_check
                    WHERE uid=? AND start<=? AND end>=? AND checked>=?""", (uid, start, end, cutoff)).fetchone()
            if not fresh:
                self._refresh(client, uid, start, end, redemptions=True, prices=False, checked=utc_text(now.isoformat()))

    def refresh_historical_events(self, client, uid, start, end, *, now):
        start,end=utc_text(start),utc_text(end)
        cutoff=utc_text((now-timedelta(hours=6)).isoformat())
        with self._instrument_locks[hash(uid)%len(self._instrument_locks)]:
            with closing(self._connect()) as db:
                cached=db.execute("""SELECT 1 FROM invest_issuer_history_check
                    WHERE uid=? AND start<=? AND end>=? AND checked>=?""",(uid,start,end,cutoff)).fetchone()
            if cached:
                return
            self._refresh(client,uid,start,end,redemptions=True,prices=False)
            with closing(self._connect()) as db, db:
                db.execute("""INSERT INTO invest_issuer_history_check VALUES(?,?,?,?)
                    ON CONFLICT(uid,start,end) DO UPDATE SET checked=excluded.checked""",(uid,start,end,utc_text(now.isoformat())))

    def _refresh(self, client, uid, start, end, *, redemptions, prices, checked=None):
        start, end = utc_text(start), utc_text(end)
        if start > end:
            raise InvestError("invalid_window")
        instrument = self.instrument(client,uid)
        candles, events = {}, []
        if prices:
            for first, last in time_windows(start, end):
                for candle in client.get_daily_candles(instrument, first, last):
                    if first <= candle["time"] <= last:
                        candles[candle["time"]] = candle
        events_start = start
        if instrument["kind"] == "share":
            events_start = (datetime.fromisoformat(start) - timedelta(days=60)).isoformat(timespec="microseconds")
        for first, last in time_windows(events_start, end):
            events.extend(client.get_issuer_events(instrument, first, last))
            if redemptions and instrument["kind"] == "bond":
                events.extend(client.get_bond_redemptions(uid, first, last))
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO invest_instrument VALUES (?,?)
                ON CONFLICT(uid) DO UPDATE SET payload=excluded.payload""", (uid, to_payload(instrument)))
            db.executemany("""INSERT INTO invest_candle VALUES (?,?,?)
                ON CONFLICT(uid,occurred) DO UPDATE SET payload=excluded.payload""",
                           ((uid, at, to_payload(item)) for at, item in candles.items()))
            managed = {"bond": ["coupon", "redemption", "amortization"] if redemptions else ["coupon"],
                       "share": ["dividend"]}.get(instrument["kind"], [])
            for kind in managed:
                db.execute("""DELETE FROM invest_issuer_event WHERE uid=? AND source_time BETWEEN ? AND ?
                    AND json_extract(payload,'$.kind')=?""", (uid, events_start, end, kind))
            db.executemany("""DELETE FROM invest_issuer_event WHERE uid=? AND occurred=?
                AND json_extract(payload,'$.kind')=? AND json_extract(payload,'$.sourceTime') IS NULL""",
                           ((uid, item["time"], item["kind"]) for item in events))
            db.executemany("""INSERT OR IGNORE INTO invest_issuer_event (uid,occurred,source_time,payload)
                VALUES (?,?,?,?)""", ((uid, item["time"], item["sourceTime"], to_payload(item)) for item in events))
            if checked:
                db.execute("""INSERT INTO invest_issuer_check VALUES (?,?,?,?)
                    ON CONFLICT(uid) DO UPDATE SET start=excluded.start,end=excluded.end,checked=excluded.checked""",
                           (uid, start, end, checked))
        return self.get_market_data(uid, start, end) if prices else None

    def get_market_data(self, uid, start, end):
        conditions = (uid, utc_text(start), utc_text(end))
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            instrument = db.execute("SELECT payload FROM invest_instrument WHERE uid=?", (uid,)).fetchone()
            candles = db.execute("""SELECT payload FROM invest_candle
                WHERE uid=? AND occurred BETWEEN ? AND ? ORDER BY occurred""", conditions)
            events = db.execute("""SELECT payload FROM invest_issuer_event
                WHERE uid=? AND occurred BETWEEN ? AND ? ORDER BY occurred,payload""", conditions)
            return {"instrument": json.loads(instrument["payload"]) if instrument else None,
                    "candles": [json.loads(row["payload"]) for row in candles],
                    "events": [json.loads(row["payload"]) for row in events], "source": SOURCE}

    def report(self, account, start, end):
        values = account, utc_text(start), utc_text(end)
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM invest_report WHERE account=? AND start=? AND end=?", values).fetchone()
            return {"state": row["state"], "taskId": row["task"], "reason": row["reason"],
                    "rows": json.loads(row["payload"])} if row else {
                        "state": "missing", "taskId": None, "reason": None, "rows": [],
                    }

    def refresh_report(self, client, account, start, end):
        start, end = utc_text(start), utc_text(end)
        first, last = datetime.fromisoformat(start), datetime.fromisoformat(end)
        interval = last - first
        if first.year != last.year or not timedelta(0) <= interval < timedelta(days=31):
            raise InvestError("invalid_report_window")
        report = self.report(account, start, end)
        task = None if report["state"] == "ready" else report["taskId"]
        try:
            if task is None:
                task = client.generate_report(account, start, end)
                self._save_report(account, start, end, task, "pending")
            result = client.read_report(task)
        except InvestError as error:
            state = "pending" if error.code == "report_pending" else "error"
            if error.code == "report_task_missing":
                task = None
            self._save_report(account, start, end, task, state, error.code)
        else:
            self._save_report(account, start, end, task, "ready", data=result)
        return self.report(account, start, end)

    def _save_report(self, account, start, end, task, state, reason=None, *, data=None):
        with closing(self._connect()) as db, db:
            db.execute("""INSERT INTO invest_report VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(account,start,end) DO UPDATE SET task=excluded.task,state=excluded.state,
                reason=excluded.reason,payload=CASE WHEN ? THEN invest_report.payload ELSE excluded.payload END""",
                       (account, start, end, task, state, reason, to_payload([] if data is None else data),
                        data is None))
