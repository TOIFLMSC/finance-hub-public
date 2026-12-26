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
    ROLES,
    SCALE,
    allocate,
    budgets,
    cash,
    check,
    observations,
    percentages,
    permitted,
    rub,
    validate,
)
from invest_strategy import (
    Catalog,
    build_definition,
    candidates,
    definition,
    editable,
    instruments,
    usable,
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
        self.original = seed
        self.catalog = Catalog(history.client_factory, clock)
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
                (self.clock().isoformat(), digest(seed), encode([g["weight"] for g in seed["groups"]])),
            )
            check(
                db.execute("SELECT config FROM invest_strategy WHERE version=1").fetchone()[0] == digest(seed),
                "binding",
            )
        self._load()

    def _load(self):
        with closing(self.ledger.connect()) as db:
            row = db.execute("SELECT * FROM invest_strategy ORDER BY version DESC LIMIT 1").fetchone()
        if getattr(self, "version", None) != row["version"]:
            self.cache = None
            self.ticket = None
        self.version = row["version"]
        self.weights = json.loads(row["weights"])
        self.seed = self._decode(row)
        self.groups = self.seed["groups"]
        self.accounts = self.seed["accounts"]

    def _decode(self, row):
        # Legacy versions store only the verified hash and a positional weight vector.
        if row["config"] == digest(self.original):
            return self.original
        seed = json.loads(row["config"])
        validate(seed)
        return seed

    def _manage(self, version):
        with closing(self.ledger.connect()) as db:
            row = db.execute("SELECT * FROM invest_strategy WHERE version=?", (version,)).fetchone()
            check(row, "conflict")
            versions = [
                {"version": r[0], "date": r[1]}
                for r in db.execute("SELECT version,created FROM invest_strategy ORDER BY version DESC")
            ]
        latest = self.sync.store.read()["latest"]["details"]
        seed = self._decode(row)
        selected = {k: latest[k] for k in seed["accounts"].values() if k in latest and usable(latest[k])}
        # Keep account management accessible when an optional account cannot be valued.
        incomplete = len(selected) != len(seed["accounts"])
        try:
            positions = list(instruments(selected).values())
        except FAILURES:
            incomplete = True
            positions = []
        accounts = [
            {"id": k, "name": d["name"], "core": k in self.original["accounts"].values(), "type": d["type"]}
            for k, d in latest.items()
            if usable(d)
        ]
        return {
            "version": self.version,
            "source": version,
            "history": versions,
            "definition": definition(seed),
            "weights": percentages(json.loads(row["weights"])),
            "accounts": accounts,
            "roles": self.original["accounts"],
            "positions": positions,
            "incomplete": incomplete,
        }

    def _persist(self, seed, w):
        if editable(seed) == editable(self.seed) and w == percentages(self.weights):
            return
        with closing(self.ledger.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            check(db.execute("SELECT max(version) FROM invest_strategy").fetchone()[0] == self.version, "conflict")
            check(not db.execute("SELECT 1 FROM invest_order_intent WHERE settled=0").fetchone(), "pending")
            baseline = db.execute("SELECT snapshot FROM invest_budget_start").fetchone()
            if baseline:
                data = json.loads(baseline[0])
                for k in set(self.accounts.values()) - set(seed["accounts"].values()):
                    data["cash"].pop(k, None)
                    data.get("cutoffs", {}).pop(k, None)
                    periods = data.get("membership", {}).get(k)
                    if periods and periods[-1][1] is None:
                        periods[-1][1] = utc_text(self.clock().isoformat())
                db.execute("UPDATE invest_budget_start SET snapshot=?", (encode(data),))
            db.execute(
                "INSERT INTO invest_strategy VALUES(?,?,?,?)",
                (self.version + 1, self.clock().isoformat(), encode(seed), encode(w)),
            )
        self.ticket = None
        self.cache = None
        self.error = "sync"
        self._load()
        self.notify()

    def _draft(self, key, body):
        check(
            body.keys() == {"account", "version", "action", "definition", "weights"}
            and body["version"] == self.version,
            "conflict",
        )
        latest = self.sync.store.read()["latest"]["details"]
        weights = body["weights"]
        seed = build_definition(self.original, self.seed, body["definition"], weights, latest, self.catalog)
        details = {k: latest[k] for k in seed["accounts"].values()}
        total, values = observations(seed, details)
        if body["action"] == "apply":
            self._persist(seed, weights)
            return {"version": self.version}
        # The preview never authorizes orders or establishes a cash baseline.
        ctx = self.cache
        same = bool(
            ctx
            and set(details) == set(ctx["details"])
            and ctx["details"] == details
            and (self.clock() - ctx["created"]).total_seconds() <= 60
        )
        if same:
            view = ctx | {"total": total, "values": values, "enabled": False}
            if editable(seed) != editable(self.seed):
                view["quotes"] = self._quotes(details, ctx["info"], ctx["annual"], seed, ctx["quotes"])
            plan = self._plans(view, weights, seed)[key]
        else:
            plan = allocate(
                seed["groups"], weights, total, values, "iis", D(0), None, {}, self.rate, accounts=seed["accounts"]
            )
        return {
            "rows": plan["rows"],
            "total": plan["total"],
            "cost": plan["cost"],
            "fee": plan["fee"],
            "left": plan["left"],
            "budget": plan["budget"],
            "synced": same,
            "positions": list(instruments(details).values()),
        }

    def read(self, account):
        if account not in self.accounts.values():
            return None
        cache = self.cache
        if not cache or account not in cache["plans"]:
            return {
                "account": account,
                "version": self.version,
                "state": self.error,
                "pending": bool(self.receipts.pending()),
                "lastOrders": self.receipts.latest(account),
            }
        plan = cache["plans"][account]
        stale = (self.clock() - cache["created"]).total_seconds() > 60
        return plan | {
            "state": "stale" if stale else plan["state"],
            "trading": plan["trading"] and not stale,
            "candidates": cache["candidates"],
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
            db.execute("BEGIN IMMEDIATE")
            check(db.execute("SELECT max(version) FROM invest_strategy").fetchone()[0] == self.version, "conflict")
            initial = db.execute("SELECT snapshot FROM invest_budget_start").fetchone()
            if not initial:
                cutoffs = {k: utc_text(v["asOf"]) for k, v in details.items()}
                record = {
                    "start": min(finish, *cutoffs.values()),
                    "cutoffs": cutoffs,
                    "membership": {
                        k: [[cutoffs[k], None]] for k in details if k not in self.original["accounts"].values()
                    },
                    "cash": {k: str(cash(v)[0]) for k, v in details.items()},
                }
                db.execute("INSERT INTO invest_budget_start VALUES(1,?)", (encode(record),))
            else:
                record = json.loads(initial[0])
            added = details.keys() - record["cash"].keys()
            for k in added:
                d = details[k]
                record["cash"][k] = str(cash(d)[0])
                record["cutoffs"][k] = utc_text(d["asOf"])
                record.setdefault("membership", {}).setdefault(k, []).append([record["cutoffs"][k], None])
            if added:
                db.execute("UPDATE invest_budget_start SET snapshot=?", (encode(record),))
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
            check(all(covered(k, max(starts[k], record["start"])) for k in details), "ledger")
            annual = all(covered(k, starts[k]) for k in details)
            members = set(details) | set(record.get("membership", {}))
            slots = ",".join("?" for _ in members)
            records = db.execute(
                "SELECT * FROM invest_operation WHERE account IN ("
                + slots
                + ") AND occurred BETWEEN ? AND ? ORDER BY occurred,id",
                (*members, first, finish),
            )
            ops = [
                r
                for r in self.ledger._items(db, records)
                if r["account"] in details
                or any(start < r["date"] <= end for start, end in record["membership"][r["account"]] if end)
            ]
        info = budgets(details, ops, record, year)
        return info, ops, info[iis]["annual"] if annual else None

    def _quotes(self, details, info, annual, seed, reuse=None):
        client = self.history.client_factory()
        check(client, "disconnected")
        quotes = {}
        held = {r["instrumentUid"]: r for d in details.values() for r in d["positions"] if r.get("instrumentUid")}
        roles = {role for role, k in seed["accounts"].items() if info[k]["budget"] > 0}
        for g in seed["groups"]:
            kind = g["assets"][0]["kind"]
            if g.get("route"):
                if not info[g["route"]]["budget"]:
                    continue
            elif not any(permitted(kind, role, annual, False) for role in roles):
                continue
            for a in g["assets"]:
                if not a["buy"]:
                    continue
                uid = a["uid"]
                if reuse and uid in reuse and 0 <= (self.clock() - reuse[uid]["stamp"]).total_seconds() <= 30:
                    quotes[uid] = reuse[uid]
                    continue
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

    def _plans(self, context, weights, seed=None):
        seed = seed or self.seed
        accounts = {r: seed["accounts"][r] for r in ROLES} | seed["accounts"]
        plans = {}
        priority = False
        for role, key in accounts.items():
            info = context["info"][key]
            plan = allocate(
                seed["groups"],
                weights,
                context["total"],
                context["values"],
                role,
                info["budget"],
                context["annual"],
                context["quotes"],
                self.rate,
                priority,
                accounts,
            )
            if role == "iis":
                priority = info["budget"] > 0 and any(
                    (r["orders"] or r["reason"] == "quote")
                    and not seed["groups"][r["index"]].get("route")
                    and seed["groups"][r["index"]]["assets"][0]["kind"] == "bond"
                    for r in plan["rows"]
                )
            plan.update(
                account=key,
                accountNames=[context["details"][k]["name"] for k in accounts.values()],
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
        self._load()
        latest = self.sync.store.read()["latest"]
        details = {k: latest["details"][k] for k in self.accounts.values()}
        total, values = observations(self.seed, details)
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
        quotes = self._quotes(details, info, annual, self.seed)
        created = min(datetime.fromisoformat(d["asOf"]) for d in details.values())
        check(0 <= (self.clock() - created).total_seconds() <= 60, "stale")
        context = {
            "created": created,
            "candidates": candidates(self.seed, details),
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
        check(key in self.cache["plans"], "changed")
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
            if action == "manage":
                return self._manage(body.get("version", self.version))
            if action == "search":
                return {"items": self.catalog.search(body["query"])}
            if action == "inspect":
                return self.catalog.resolve(body["uid"])
            if action in ("propose", "apply"):
                return self._draft(key, body)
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
                self._persist(self.seed, w)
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
