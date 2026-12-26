"""Reconcile confirmed contributions and expose account-bound buy plans."""

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from decimal import InvalidOperation
from pathlib import Path

from invest_client import InvestError, utc_text
from invest_credentials import load_runtime_token
from invest_orders import OrderClient, Receipts, offer
from invest_payouts import MOSCOW
from invest_plan import (
    CAP,
    ROLES,
    SCALE,
    allocate,
    budgets,
    cash,
    check,
    observations,
    percentages,
    rub,
    validate,
)

FAILURES = (
    InvestError,
    KeyError,
    IndexError,
    TypeError,
    ValueError,
    InvalidOperation,
    AttributeError,
    OSError,
    sqlite3.Error,
)


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


def configured(database, sync, history, ca_file):
    path = Path(os.getenv("FINANCE_HUB_STRATEGY_PATH", database.parent / "strategy.json"))
    if not path.exists():
        return None
    seed = json.loads(path.read_text(encoding="utf-8-sig"))

    def trading():
        source = os.getenv("FINANCE_HUB_ORDER_TOKEN_PATH")
        if not source:
            return None
        return OrderClient(
            load_runtime_token(Path(source)), ca_file=ca_file, paused=history.broker_paused, timeout=6
        )

    return Planner(seed, sync, history, trading)


class Planner:
    def __init__(self, seed, sync, history, trading=lambda: None, clock=lambda: datetime.now(UTC)):
        validate(seed)
        self.seed = seed
        self.groups = seed["groups"]
        self.accounts = seed["accounts"]
        self.rate = D(str(seed.get("reservePercent", "0.5"))) / 100
        check(self.rate.is_finite() and 0 < self.rate <= D(".1"))
        self.sync, self.history, self.trading, self.clock = sync, history, trading, clock
        self.ledger = history.ledger
        self.receipts = Receipts(self.ledger)
        self.lock = threading.RLock()
        self.ticket = None
        self.cache = None
        self.error = "sync"
        self.profiles = {}
        self.notify = lambda: None
        with closing(self.ledger.connect()) as db, db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS invest_strategy(
                version INTEGER PRIMARY KEY, created TEXT, config TEXT, weights TEXT);
              CREATE TABLE IF NOT EXISTS invest_budget_start(id INTEGER PRIMARY KEY CHECK(id=1), snapshot TEXT);
            """)
            db.execute(
                "INSERT OR IGNORE INTO invest_strategy VALUES (1,?,?,?)",
                (self.clock().isoformat(), digest(seed), encode([g["weight"] for g in self.groups])),
            )
            check(
                db.execute("SELECT config FROM invest_strategy WHERE version=1").fetchone()[0] == digest(seed),
                "binding",
            )
        self.version, self.weights = self.versions()[0]

    def versions(self):
        with closing(self.ledger.connect()) as db:
            versions = list(db.execute("SELECT * FROM invest_strategy ORDER BY version DESC"))
        self.changes = [
            {"version": r["version"], "date": r["created"], "weights": percentages(json.loads(r["weights"]))}
            for r in versions
        ]
        return [(r["version"], json.loads(r["weights"])) for r in versions]

    def read(self, account):
        if account not in self.accounts.values():
            return None
        cache = self.cache
        if not cache:
            return {
                "state": self.error,
                "pending": bool(self.receipts.pending()),
                "lastOrders": self.receipts.latest(account),
            }
        plan = cache["plans"][account]
        stale = (self.clock() - cache["created"]).total_seconds() > 60
        return plan | {
            "state": "stale" if stale else plan["state"],
            "trading": plan["trading"] and not stale,
            "history": self.changes,
            "lastOrders": self.receipts.latest(account),
        }

    def reconcile(self, now):
        with self.lock:
            try:
                self._build(now)
            except FAILURES as e:
                self.error = e.code if isinstance(e, InvestError) else "unverified"
                self.cache = None
                self.ticket = None

    def _ledger(self, details, now):
        year = utc_text(datetime(now.astimezone(MOSCOW).year, 1, 1, tzinfo=MOSCOW).isoformat())
        finish = utc_text(now.isoformat())
        iis = self.accounts["iis"]
        with closing(self.ledger.connect()) as db, db:
            initial = db.execute("SELECT snapshot FROM invest_budget_start").fetchone()
            if not initial:
                cutoffs = {k: utc_text(v["asOf"]) for k, v in details.items()}
                record = {
                    "start": min(finish, *cutoffs.values()),
                    "cutoffs": cutoffs,
                    "cash": {k: str(cash(v)[0]) for k, v in details.items()},
                }
                db.execute("INSERT INTO invest_budget_start VALUES(1,?)", (encode(record),))
            else:
                record = json.loads(initial[0])
            first = utc_text((datetime.fromisoformat(min(year, record["start"])) - timedelta(days=1)).isoformat())
            starts = {
                k: max(first, utc_text(d["openedAt"])) if d.get("openedAt") else first for k, d in details.items()
            }

            def covered(k, begin):
                return db.execute(
                    "SELECT 1 FROM invest_operation_coverage WHERE account=? AND start<=? AND end>=?",
                    (k, begin, finish),
                ).fetchone()

            missing = [k for k in details if not covered(k, starts[k])]
        if missing:
            client = self.history.client_factory()
            check(client, "disconnected")
            for a in self.history._accounts(client, None):
                if a.id not in missing:
                    continue
                begin = starts[a.id]
                with self.history._lock:
                    lock = self.history._account_locks.setdefault(a.id, threading.Lock())
                with lock:
                    self.history._reconcile_account(client, a, datetime.fromisoformat(begin), now)
        with closing(self.ledger.connect()) as db, db:
            db.execute("BEGIN")
            check(all(covered(k, record["start"]) for k in details), "ledger")
            annual = all(covered(k, starts[k]) for k in details)
            records = db.execute(
                """SELECT * FROM invest_operation WHERE account IN (?,?,?)
                AND occurred BETWEEN ? AND ? ORDER BY occurred,id""",
                (
                    *details,
                    first,
                    finish,
                ),
            )
            ops = list(self.ledger._items(db, records))
        info = budgets(details, ops, record, year)
        return info, ops, info[iis]["annual"] if annual else None

    def _quotes(self, details, info, annual):
        client = self.history.client_factory()
        check(client, "disconnected")
        quotes = {}
        held = {r["instrumentUid"]: r for d in details.values() for r in d["positions"] if r.get("instrumentUid")}
        roles = {role for role, k in self.accounts.items() if info[k]["budget"] > 0}
        for g in self.groups:
            kind = g["assets"][0]["kind"]
            if (
                kind == "bond"
                and "iis" not in roles
                and not ("funds" in roles and annual is not None and annual >= CAP)
            ):
                continue
            if kind == "etf" and "funds" not in roles:
                continue
            if kind == "share" and "stocks" not in roles:
                continue
            for a in g["assets"]:
                if not a["buy"]:
                    continue
                uid = a["uid"]
                row = held.get(uid)
                mark = D(row["currentPrice"]["value"]) if row else None
                if row and kind == "bond":
                    mark += D(row["currentNkd"]["value"])
                try:
                    profile = self.profiles.get(uid)
                    if not profile or (self.clock() - profile[0]).total_seconds() > 300:
                        method = {"bond": "BondBy", "share": "ShareBy", "etf": "EtfBy"}[kind]
                        inst = client._post(
                            "InstrumentsService/" + method, {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid}
                        )["instrument"]
                        self.profiles[uid] = profile = (self.clock(), inst)
                    quotes[uid] = offer(client, a, mark, self.clock, profile[1])
                except FAILURES as e:
                    if isinstance(e, InvestError) and e.code in {
                        "rate_limit",
                        "broker_pause_active",
                        "invalid_token",
                    }:
                        raise
        return {k: q for k, q in quotes.items() if (self.clock() - q["stamp"]).total_seconds() <= 30}

    def _plans(self, context, weights):
        plans = {}
        priority = False
        for role in ROLES:
            key = self.accounts[role]
            info = context["info"][key]
            plan = allocate(
                self.groups,
                weights,
                context["total"],
                context["values"],
                role,
                info["budget"],
                context["annual"],
                context["quotes"],
                self.rate,
                priority,
            )
            if role == "iis":
                priority = bool(plan["orders"]) or (
                    info["budget"] > 0 and any(r["reason"] == "quote" for r in plan["rows"])
                )
            plan.update(
                account=key,
                name=context["details"][key]["name"],
                role=role,
                asOf=context["created"].isoformat(),
                version=self.version,
                weights=percentages(weights),
                deposit=rub(info["deposit"]),
                available=rub(info["available"]),
                date=info["date"],
                reserve=str(self.rate * 100),
                priority=priority if role == "funds" else False,
                state="ready" if info["budget"] else ("blocked" if info["available"] else "empty"),
                trading=context["enabled"] and not context["pending"],
                pending=context["pending"],
            )
            plan["id"] = digest([self.version, key, plan["orders"], plan["budget"], context["identity"]])
            plans[key] = plan
        return plans

    def _build(self, now):
        latest = self.sync.store.read()["latest"]
        details = {k: latest["details"][k] for k in self.accounts.values()}
        total, values = observations(self.seed, details)
        self.version, self.weights = self.versions()[0]
        info, ops, annual = self._ledger(details, now)
        trading = self.trading()
        if self.receipts.pending():
            try:
                self.receipts.reconcile(trading, ops)
            except FAILURES:
                # Keep the original durable receipt and the trading lock.
                pass
        identity = digest(
            [
                [
                    k,
                    str(cash(d)),
                    d["total"],
                    sorted(
                        (r.get("instrumentUid") or "", encode([r.get("currentPrice"), r.get("currentNkd")]))
                        for r in d["positions"]
                    ),
                    sorted((r.get("instrumentUid") or "", r.get("quantity")) for r in d["positions"]),
                ]
                for k, d in details.items()
            ]
            + [[r["key"], r["state"], r.get("payment")] for r in ops]
        )
        quotes = self._quotes(details, info, annual)
        created = min(datetime.fromisoformat(d["asOf"]) for d in details.values())
        check(0 <= (self.clock() - created).total_seconds() <= 60, "stale")
        context = {
            "created": created,
            "details": details,
            "info": info,
            "annual": annual,
            "values": values,
            "total": total,
            "identity": identity,
            "quotes": quotes,
            "enabled": trading is not None,
            "pending": bool(self.receipts.pending()),
        }
        context["plans"] = self._plans(context, self.weights)
        self.cache = context

    def _fresh(self, key):
        check(self.sync.refresh_snapshot() in ("updated", "unchanged"), "stale")
        now = self.clock()
        self.history.reconcile_operations(now, now)
        self._build(now)
        return self.cache["plans"][key]

    def _validate(self, plan):
        check(plan["orders"] and plan["trading"] and not self.receipts.pending(), "disabled")
        key = plan["account"]
        client = self.trading()
        check(client, "disabled")
        estimate = client.preflight(key, self.cache["details"][key]["type"], plan["orders"])
        check(
            sum(estimate) <= D(plan["budget"]) and sum(estimate) <= D(plan["cost"]) + D(plan["fee"]), "commission"
        )
        check(
            all(
                (self.clock() - self.cache["quotes"][o["uid"]]["stamp"]).total_seconds() < 30
                for o in plan["orders"]
            ),
            "stale",
        )
        return client, estimate

    def action(self, body):
        with self.lock:
            key = body.get("account")
            check(key in self.accounts.values(), "account")
            action = body.get("action")
            if action in ("preview", "save"):
                check(
                    set(body) == {"action", "account", "version", "weights"} and body["version"] == self.version,
                    "conflict",
                )
                w = body["weights"]
                check(
                    isinstance(w, list)
                    and len(w) == len(self.groups)
                    and all(type(x) is int and 0 <= x <= SCALE for x in w)
                    and sum(w) == SCALE,
                    "weights",
                )
                if action == "preview":
                    check(self.cache, "sync")
                    return self._plans(self.cache, w)[key]
                if w != percentages(self.weights):
                    with closing(self.ledger.connect()) as db, db:
                        db.execute("BEGIN IMMEDIATE")
                        check(
                            db.execute("SELECT max(version) FROM invest_strategy").fetchone()[0] == self.version,
                            "conflict",
                        )
                        db.execute(
                            "INSERT INTO invest_strategy VALUES(?,?,?,?)",
                            (self.version + 1, self.clock().isoformat(), digest(self.seed), encode(w)),
                        )
                    self.version, self.weights = self.versions()[0]
                    self.ticket = None
                    if self.cache:
                        self.cache = self.cache | {"plans": self._plans(self.cache, w)}
                    self.notify()
                return {"version": self.version}
            if action == "prepare":
                self.ticket = None
                check(
                    set(body) == {"action", "account", "plan"}
                    and self.cache
                    and self.cache["plans"][key]["trading"],
                    "disabled",
                )
                plan = self._fresh(key)
                check(plan["id"] == body["plan"], "changed")
                _, estimate = self._validate(plan)
                expires = self.clock() + timedelta(seconds=45)
                token = secrets.token_urlsafe(32)
                self.ticket = (token, key, plan["id"], estimate, expires)
                return {
                    "token": token,
                    "expires": expires.isoformat(),
                    "plan": plan,
                    "estimate": rub(sum(estimate)),
                }
            check(action in ("cancel", "confirm") and set(body) == {"action", "account", "token"}, "invalid")
            ticket = self.ticket
            check(ticket and ticket[1] == key and secrets.compare_digest(ticket[0], body["token"]), "expired")
            self.ticket = None
            if action == "cancel":
                return {"cancelled": True}
            check(self.clock() < ticket[4], "expired")
            try:
                plan = self._fresh(key)
                check(plan["id"] == ticket[2], "changed")
                client, amount = self._validate(plan)
                check(amount == ticket[3] and self.clock() < ticket[4], "changed")
                deadline = min(
                    ticket[4],
                    min(self.cache["quotes"][o["uid"]]["stamp"] for o in plan["orders"]) + timedelta(seconds=30),
                )
                result = self.receipts.execute(
                    client,
                    key,
                    plan["orders"],
                    deadline,
                    self.clock,
                    self.version,
                    self.cache["details"][key]["type"],
                    amount,
                )
                check(result, "expired")
                return {"results": result, "requested": len(plan["orders"])}
            finally:
                self.cache = None
                self.error = "sync"
                self.notify()
