"""Store complete investment operation windows with stable local row identities."""

import csv
import io
import json
import sqlite3
from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal

from invest_client import InvestError, utc_text

ECONOMIC_FIELDS = ("date", "type", "state", "instrumentUid", "figi", "payment", "price", "quantity",
                   "quantityDone", "quantityRest", "commission", "accruedInt")
FEE_TYPES = {"OPERATION_TYPE_BROKER_FEE", "OPERATION_TYPE_SERVICE_FEE"}
EXECUTED = "OPERATION_STATE_EXECUTED"


@dataclass(frozen=True)
class MergeResult:
    state: str
    inserted: int = 0
    updated: int = 0
    reason: str | None = None


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def economic_key(item):
    key = {field: item.get(field) for field in ECONOMIC_FIELDS}
    trades = [{k: v for k, v in trade.items() if k != "num"} for trade in item.get("trades", [])]
    key["trades"] = sorted(encode(trade) for trade in trades)
    return encode(key)


def trade_numbers(item):
    return tuple(sorted(trade["num"] for trade in item.get("trades", []) if trade.get("num")))


def safe_csv_text(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "@", "-", "\t", "\r", "\n")) else text


class InvestLedger:
    def __init__(self, database):
        self.database = database
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS invest_operation (
                    id INTEGER PRIMARY KEY,
                    account TEXT NOT NULL,
                    occurred TEXT NOT NULL,
                    instrument TEXT,
                    kind TEXT NOT NULL,
                    state TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    parent_source_id TEXT,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS invest_operation_window ON invest_operation(account, occurred, id);
                CREATE INDEX IF NOT EXISTS invest_operation_parent ON invest_operation(account, parent_source_id);
                CREATE TABLE IF NOT EXISTS invest_operation_alias (
                    account TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    row_id INTEGER NOT NULL REFERENCES invest_operation(id),
                    PRIMARY KEY(account, source_id)
                );
                CREATE TABLE IF NOT EXISTS invest_operation_coverage (
                    account TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                    PRIMARY KEY (account, start, end)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def latest_window_end(self, account):
        with closing(self.connect()) as db:
            row = db.execute("SELECT max(end) FROM invest_operation_coverage WHERE account=?", (account,)).fetchone()
        return row[0]

    def merge(self, account_id, window):
        if window.error:
            return MergeResult("incomplete", reason=window.error)
        start, end = utc_text(window.start), utc_text(window.end)
        source_ids = set()
        for item in window.items:
            if (not start <= item["date"] <= end or item.get("brokerAccountId", account_id) != account_id
                    or item["id"] in source_ids):
                return MergeResult("incomplete", reason="invalid_operation_window")
            source_ids.add(item["id"])
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = {row["id"]: row for row in db.execute(
                "SELECT * FROM invest_operation WHERE account=? AND occurred BETWEEN ? AND ? ORDER BY id",
                (account_id, start, end),
            )}
            matched = {}
            used = set()
            pending = []
            incoming_keys = {}
            for item in window.items:
                alias = db.execute("SELECT row_id FROM invest_operation_alias WHERE account=? AND source_id=?",
                                   (account_id, item["id"])).fetchone()
                if alias is None:
                    pending.append(item)
                    continue
                local_id = alias["row_id"]
                if local_id in used:
                    return MergeResult("incomplete", reason="overlapping_operation_aliases")
                used.add(local_id)
                matched[local_id] = item
                incoming_keys[item["id"]] = local_id

            def parent_key(source_id, *, incoming=False):
                if not source_id:
                    return None
                if incoming and source_id in incoming_keys:
                    return incoming_keys[source_id]
                alias = db.execute("SELECT row_id FROM invest_operation_alias WHERE account=? AND source_id=?",
                                   (account_id, source_id)).fetchone()
                return alias["row_id"] if alias else source_id

            new = []
            for dependent in (False, True):
                pools = defaultdict(deque)
                for local_id, row in existing.items():
                    if local_id not in used and bool(row["parent_source_id"]) == dependent:
                        pools[(row["fingerprint"], parent_key(row["parent_source_id"]))].append(local_id)
                for item in pending:
                    if bool(item.get("parentOperationId")) != dependent:
                        continue
                    key = (economic_key(item), parent_key(item.get("parentOperationId"), incoming=True))
                    equivalent = pools[key]
                    if not equivalent:
                        new.append(item)
                        continue
                    number = trade_numbers(item)
                    exact = [candidate for candidate in equivalent
                             if trade_numbers(json.loads(existing[candidate]["payload"])) == number] if number else []
                    if exact:
                        local_id = exact[0]
                        equivalent.remove(local_id)
                    elif len(equivalent) > 1 and any(trade_numbers(json.loads(existing[candidate]["payload"]))
                                                     for candidate in equivalent):
                        return MergeResult("incomplete", reason="ambiguous_execution_match")
                    else:
                        local_id = equivalent.popleft()
                    used.add(local_id)
                    matched[local_id] = item
                    incoming_keys[item["id"]] = local_id
            if existing.keys() - used:
                return MergeResult("incomplete", reason="unreconciled_operations")
            updated = 0
            for local_id, item in matched.items():
                previous = existing.get(local_id)
                if previous is None or previous["payload"] != encode(item):
                    db.execute("""UPDATE invest_operation SET account=?, occurred=?, instrument=?, kind=?,
                        state=?, fingerprint=?, source_id=?, parent_source_id=?, payload=? WHERE id=?""",
                               (*self._fields(account_id, item), local_id))
                    updated += 1
                self._add_alias(db, account_id, item, local_id)
            for item in new:
                cursor = db.execute("""INSERT INTO invest_operation
                    (account, occurred, instrument, kind, state, fingerprint, source_id, parent_source_id, payload)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", self._fields(account_id, item))
                self._add_alias(db, account_id, item, cursor.lastrowid)
            self._cover(db, account_id, start, end)
            return MergeResult("complete", len(new), updated)

    @staticmethod
    def _fields(account_id, item):
        return (account_id, item["date"], item.get("instrumentUid") or item.get("figi"), item["type"],
                item["state"], economic_key(item), item["id"], item.get("parentOperationId"), encode(item))

    @staticmethod
    def _add_alias(db, account_id, item, local_id):
        db.execute("INSERT OR IGNORE INTO invest_operation_alias VALUES (?, ?, ?)",
                   (account_id, item["id"], local_id))

    @staticmethod
    def _cover(db, account_id, start, end):
        overlap = db.execute("""SELECT min(start), max(end) FROM invest_operation_coverage
            WHERE account=? AND start <= ? AND end >= ?""", (account_id, end, start)).fetchone()
        db.execute("DELETE FROM invest_operation_coverage WHERE account=? AND start <= ? AND end >= ?",
                   (account_id, end, start))
        if overlap[0] is not None:
            start, end = min(start, overlap[0]), max(end, overlap[1])
        db.execute("INSERT INTO invest_operation_coverage VALUES (?, ?, ?)", (account_id, start, end))

    @staticmethod
    def _filter(account, start, end, instrument=None, kind=None, state=None):
        start, end = utc_text(start), utc_text(end)
        if start > end:
            raise InvestError("invalid_window")
        conditions = ["occurred BETWEEN ? AND ?"]
        values = [start, end]
        for column, value in (("account", account), ("kind", kind), ("state", state)):
            if value:
                conditions.append(column + "=?")
                values.append(value)
        if instrument:
            conditions.append("(instrument=? OR json_extract(payload,'$.figi')=?)")
            values.extend((instrument, instrument))
        return " AND ".join(conditions), values

    @staticmethod
    def _items(db, rows):
        for row in rows:
            item = json.loads(row["payload"]) | {"key": row["id"], "account": row["account"]}
            if item["type"] in FEE_TYPES and item["state"] == EXECUTED and row["parent_source_id"] and item.get("payment"):
                parent, duplicate = InvestLedger._fee_parent(db, row, item["payment"])
                item["commissionDuplicate"] = duplicate
                if parent is not None:
                    item["feeParentKey"] = parent
            yield item

    @staticmethod
    def _fee_parent(db, row, payment):
        parent = db.execute("""SELECT operation.payload, operation.id
            FROM invest_operation_alias AS alias JOIN invest_operation AS operation ON operation.id=alias.row_id
            WHERE alias.account=? AND alias.source_id=? AND operation.state=?""",
                            (row["account"], row["parent_source_id"], EXECUTED)).fetchone()
        if parent is None:
            return None, False
        value = json.loads(parent["payload"]).get("commission")
        if not value or value["currency"] != payment["currency"]:
            return parent["id"], False
        charge = abs(Decimal(value["value"]))
        if charge == 0 or Decimal(payment["value"]) != -charge:
            return parent["id"], False
        earlier = db.execute("""SELECT fee.payload FROM invest_operation AS fee
            JOIN invest_operation_alias AS alias
              ON fee.account=alias.account AND fee.parent_source_id=alias.source_id
            WHERE alias.account=? AND alias.row_id=? AND fee.id < ? AND fee.state=? AND fee.kind IN (?, ?)""",
                             (row["account"], parent["id"], row["id"], EXECUTED, *sorted(FEE_TYPES)))
        return parent["id"], all(json.loads(entry["payload"]).get("payment") != payment for entry in earlier)

    def get_operations(self, account, start, end, *, instrument=None, kind=None, state=None, page=1, limit=50):
        if page < 1 or page > 100000 or not 1 <= limit <= 250:
            raise InvestError("invalid_page")
        where, args = self._filter(account, start, end, instrument, kind, state)
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            total = db.execute(f"SELECT count(*) FROM invest_operation WHERE {where}", args).fetchone()[0]
            rows = db.execute(f"""SELECT * FROM invest_operation WHERE {where}
                ORDER BY occurred DESC, id DESC LIMIT ? OFFSET ?""", (*args, limit, (page - 1) * limit))
            result = list(self._items(db, rows))
            if account:
                covered = db.execute("SELECT * FROM invest_operation_coverage WHERE account=? ORDER BY start",
                                     (account,))
            else:
                covered = db.execute("SELECT * FROM invest_operation_coverage ORDER BY account, start")
            coverage = [dict(row) for row in covered]
        return {"rows": result, "coverage": coverage, "total": total, "page": page, "limit": limit}

    def operations_csv(self, account, start, end, *, instrument=None, kind=None, state=None):
        where, args = self._filter(account, start, end, instrument, kind, state)
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(("Дата UTC", "Счёт", "ID", "Операция", "Статус", "Актив",
                         "Сумма", "Валюта", "Комиссия учтена в родительской записи"))
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            rows = db.execute(f"SELECT * FROM invest_operation WHERE {where} ORDER BY occurred DESC, id DESC", args)
            for item in self._items(db, rows):
                payment = item.get("payment", {})
                writer.writerow((item["date"], safe_csv_text(item["account"]), safe_csv_text(item["id"]),
                                 safe_csv_text(item["type"]), safe_csv_text(item["state"]),
                                 safe_csv_text(item.get("ticker") or item.get("instrumentUid")),
                                 payment.get("value", ""), payment.get("currency", ""),
                                 "Да" if item.get("commissionDuplicate") else ""))
        return output.getvalue().encode("utf-8-sig")
