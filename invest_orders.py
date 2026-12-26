"""Strictly bounded T-Invest order transport and one-use confirmation journal."""

import json
from contextlib import closing
from datetime import datetime
from decimal import Decimal as D
from uuid import uuid4

from invest_client import FULL_ACCESS, InvestClient, InvestError, money, quotation, rows
from invest_plan import PENNY, check

BUY = "ORDER_DIRECTION_BUY"
LIMIT = "ORDER_TYPE_LIMIT"
FINAL = {"FILL", "CANCELLED", "REJECTED"}


def number(value):
    value = D(value)
    check(value > 0 and value == value.quantize(D(".000000001")), "price")
    return {"units": str(int(value)), "nano": int(value % 1 * 10**9)}


def read_rub(value):
    amount = money(value)
    check(amount["currency"] == "RUB", "price")
    return D(amount["value"])


def offer(client, asset, mark, now, profile=None):
    uid = asset["uid"]
    instrument = (
        profile
        or client._post(
            "InstrumentsService/" + {"bond": "BondBy", "etf": "EtfBy", "share": "ShareBy"}[asset["kind"]],
            {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid},
        )["instrument"]
    )
    check(
        instrument["uid"] == uid
        and instrument["ticker"] == asset["ticker"]
        and instrument["classCode"] == asset["board"]
        and instrument["currency"].upper() == "RUB"
        and instrument.get("buyAvailableFlag") is True
        and instrument.get("apiTradeAvailableFlag") is True,
        "identity",
    )
    lot = instrument["lot"]
    check(type(lot) is int and lot > 0, "price")
    status = client._post("MarketDataService/GetTradingStatus", {"instrumentId": uid})
    check(
        status.get("instrumentUid", uid) == uid
        and status.get("apiTradeAvailableFlag") is True
        and status.get("limitOrderAvailableFlag") is True
        and not status.get("onlyBestPrice")
        and status.get("tradingStatus") == "SECURITY_TRADING_STATUS_NORMAL_TRADING",
        "closed",
    )
    book = client._post("MarketDataService/GetOrderBook", {"instrumentId": uid, "depth": 1})
    check(book.get("instrumentUid") == uid and book.get("asks"), "quote")
    stamp = datetime.fromisoformat(book["orderbookTs"])
    check(0 <= (now() - stamp).total_seconds() <= 30, "quote")
    ask = book["asks"][0]
    price = quotation(ask["price"])
    volume = int(ask["quantity"])
    step = quotation(instrument["minPriceIncrement"])
    check(volume > 0 and step > 0 and price > 0 and price % step == 0, "price")
    clean, nkd = price, D(0)
    if asset["kind"] == "bond":
        clean = price * read_rub(instrument["nominal"]) / 100
        nkd = read_rub(instrument["aciValue"])
        check(clean > 0 and nkd >= 0, "price")
    previous = quotation(book["closePrice"]) if book.get("closePrice") else None
    return {
        "lot": lot,
        "cost": (clean + nkd) * lot,
        "mark": (mark or clean + nkd) * lot,
        "nkd": nkd,
        "limit": price,
        "clean": clean,
        "volume": volume,
        "stamp": stamp,
        "change": 100 * (price / previous - 1) if previous and previous > 0 else None,
    }


class OrderClient(InvestClient):
    # A different credential. No market orders, transfers, sells or retries.
    allowed_methods = frozenset(
        {
            "UsersService/GetAccounts",
            "OrdersService/GetOrders",
            "OrdersService/GetOrderPrice",
            "OrdersService/GetMaxLots",
            "OrdersService/GetOrderState",
            "OrdersService/PostOrder",
        }
    )

    def preflight(self, account, account_type, orders):
        check(
            any(
                a.id == account
                and a.type == account_type
                and a.status == "ACCOUNT_STATUS_OPEN"
                and a.access == FULL_ACCESS
                for a in self.get_accounts()
            ),
            "trade_access",
        )
        active = self._send("OrdersService/GetOrders", {"accountId": account})
        check((not active or "orders" in active) and not rows(active, "orders"), "active")
        estimates = []
        available = []
        for line in orders:
            args = {"accountId": account, "instrumentId": line["uid"], "price": number(line["clean"])}
            power = self._send("OrdersService/GetMaxLots", args)
            check(power["currency"].upper() == "RUB", "buying_power")
            limits = power["buyLimits"]
            available.append(quotation(limits["buyMoneyAmount"]))
            check(int(limits["buyMaxLots"]) >= line["lots"], "buying_power")
            clean = D(line["clean"]) * line["quantity"]
            estimate = self._send(
                "OrdersService/GetOrderPrice", args | {"direction": BUY, "quantity": str(line["lots"])}
            )
            check(int(estimate["lotsRequested"]) == line["lots"], "price")
            check(abs(read_rub(estimate["initialOrderAmount"]) - clean) < PENNY, "price")
            amount = read_rub(estimate["totalOrderAmount"])
            fee = read_rub(estimate["executedCommission"])
            check(fee >= 0 and abs(amount - D(line["amount"]) - fee) < PENNY, "price")
            estimates.append(amount)
        check(sum(estimates) <= min(available), "buying_power")
        return tuple(estimates)

    def submit(self, account, line, request_id):
        return self._send(
            "OrdersService/PostOrder",
            {
                "accountId": account,
                "instrumentId": line["uid"],
                "orderId": request_id,
                "direction": BUY,
                "orderType": LIMIT,
                "quantity": str(line["lots"]),
                "confirmMarginTrade": False,
                "timeInForce": "TIME_IN_FORCE_DAY",
                "price": number(line["limit"]),
                "priceType": "PRICE_TYPE_POINT" if line["kind"] == "bond" else "PRICE_TYPE_CURRENCY",
            },
        )

    def lookup(self, account, request_id):
        return self._send(
            "OrdersService/GetOrderState",
            {
                "accountId": account,
                "orderId": request_id,
                "orderIdType": "ORDER_ID_TYPE_REQUEST",
            },
        )


def status(result, request_id, line):
    state = result["executionReportStatus"].removeprefix("EXECUTION_REPORT_STATUS_")
    done = int(result.get("lotsExecuted", 0))
    check(
        result["executionReportStatus"] == "EXECUTION_REPORT_STATUS_" + state
        and state in FINAL | {"NEW", "PARTIALLYFILL"}
        and result.get("orderRequestId") == request_id
        and result.get("instrumentUid") == line["uid"]
        and result["direction"] == BUY
        and result["orderType"] == LIMIT
        and int(result["lotsRequested"]) == line["lots"]
        and 0 <= done <= line["lots"]
        and (state != "FILL" or done == line["lots"])
        and (state != "REJECTED" or done == 0),
        "unknown",
    )
    return state, done


class Receipts:
    """Persist intent before IO. No network failure can cause a second submission."""

    def __init__(self, ledger):
        self.ledger = ledger
        with closing(ledger.connect()) as db, db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS invest_order_intent(
                request TEXT PRIMARY KEY, batch TEXT, account TEXT, created TEXT, line TEXT,
                state TEXT, done INTEGER, settled INTEGER DEFAULT 0);
              CREATE INDEX IF NOT EXISTS order_pending ON invest_order_intent(settled);
            """)

    def pending(self):
        with closing(self.ledger.connect()) as db:
            return list(db.execute("SELECT * FROM invest_order_intent WHERE settled=0"))

    def latest(self, account):
        with closing(self.ledger.connect()) as db:
            batch = db.execute(
                "SELECT batch FROM invest_order_intent WHERE account=? ORDER BY rowid DESC LIMIT 1", (account,)
            ).fetchone()
            if not batch:
                return []
            return [
                {
                    "ticker": json.loads(r["line"])["ticker"],
                    "lots": json.loads(r["line"])["lots"],
                    "state": r["state"],
                    "done": r["done"],
                    "created": r["created"],
                    "settled": bool(r["settled"]),
                }
                for r in db.execute("SELECT * FROM invest_order_intent WHERE batch=? ORDER BY rowid", tuple(batch))
            ]

    def update(self, request_id, state, done):
        with closing(self.ledger.connect()) as db, db:
            db.execute(
                "UPDATE invest_order_intent SET state=?,done=?,settled=? WHERE request=?",
                (state, done, int((state in FINAL or state == "EXPIRED") and done == 0), request_id),
            )

    def execute(self, client, account, lines, deadline, clock, version, account_type, estimate):
        batch = str(uuid4())
        for i, line in enumerate(lines):
            if i:
                try:
                    remaining = client.preflight(account, account_type, [line])
                    if remaining != (estimate[i],):
                        break
                except (InvestError, ValueError, TypeError, KeyError, AttributeError, OSError, ArithmeticError):
                    break
            if clock() >= deadline:
                break
            request_id = str(uuid4())
            with closing(self.ledger.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                check(
                    not db.execute(
                        "SELECT 1 FROM invest_order_intent WHERE settled=0 AND batch<>?", (batch,)
                    ).fetchone(),
                    "pending",
                )
                check(db.execute("SELECT max(version) FROM invest_strategy").fetchone()[0] == version, "conflict")
                if clock() >= deadline:
                    break
                db.execute(
                    "INSERT INTO invest_order_intent(request,batch,account,created,line,state,done) VALUES(?,?,?,?,?,?,0)",
                    (request_id, batch, account, clock().isoformat(), json.dumps(line), "UNKNOWN"),
                )
            if clock() >= deadline:
                self.update(request_id, "EXPIRED", 0)
                break
            try:
                result = client.submit(account, line, request_id)
                state, done = status(result, request_id, line)
            except (InvestError, ValueError, TypeError, KeyError, AttributeError, OSError):
                break
            self.update(request_id, state, done)
            if state != "FILL":
                break
            try:
                billed = read_rub(result["totalOrderAmount"])
                commission = read_rub(result["executedCommission"])
                if not (0 < billed <= estimate[i] and 0 <= commission <= estimate[i]-D(line["amount"])):
                    break
            except (InvestError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                break
        return self.latest(account) if self.latest_batch(account) == batch else []

    def latest_batch(self, account):
        with closing(self.ledger.connect()) as db:
            row = db.execute(
                "SELECT batch FROM invest_order_intent WHERE account=? ORDER BY rowid DESC LIMIT 1", (account,)
            ).fetchone()
            return row[0] if row else None

    def reconcile(self, client, operations):
        for row in self.pending():
            line = json.loads(row["line"])
            if not client:
                continue
            result = client.lookup(row["account"], row["request"])
            state, done = status(result, row["request"], line)
            check(done >= row["done"] and (row["state"] not in FINAL or state == row["state"]), "unknown")
            self.update(row["request"], state, done)
            if state not in FINAL or not done:
                continue
            # Order stages are lots, journal trades are securities. Never infer a
            # match from the instrument and an approximate timestamp alone.
            stages = result.get("stages", [])
            expected = {s["tradeId"]: int(s["quantity"]) * line["lot"] for s in stages}
            if (
                not expected
                or not all(expected)
                or len(expected) != len(stages)
                or sum(expected.values()) != done * line["lot"]
            ):
                continue
            trades = [
                t
                for op in operations
                if op["account"] == row["account"]
                and op["state"] == "OPERATION_STATE_EXECUTED"
                and op["type"] == "OPERATION_TYPE_BUY"
                and op.get("instrumentUid") == line["uid"]
                for t in op.get("trades", [])
                if t.get("num") in expected
            ]
            if len(trades) == len(expected) and {t["num"]: D(t["quantity"]) for t in trades} == expected:
                with closing(self.ledger.connect()) as db, db:
                    db.execute("UPDATE invest_order_intent SET settled=1 WHERE request=?", (row["request"],))
