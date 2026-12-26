"""Synthetic order transport, actual SQLite ledger and plan service."""

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock

from invest_client import FULL_ACCESS, InvestError, OperationWindow, utc_text
from invest_ledger import InvestLedger
from invest_orders import OrderClient, Receipts, number, status
from invest_plan import allocate, budgets, percentages, permitted
from invest_replenish import Planner


def rub(n):
    return {"currency": "RUB", "value": str(n)}


def cash_detail(key, amount, now):
    return {
        "state": "ready",
        "id": key,
        "name": "Учебный " + key,
        "type": "ACCOUNT_TYPE_TINKOFF" + ("_IIS" if key == "A" else ""),
        "asOf": now.isoformat(),
        "status": "ACCOUNT_STATUS_OPEN",
        "total": rub(amount),
        "positions": [
            {
                "ticker": "RUB000UTSTOM",
                "quantity": str(amount),
                "currentPrice": rub(1),
                "instrumentType": "currency",
            }
        ],
        "balances": {"state": "ready", "money": [rub(amount)], "blocked": []},
    }


def operation(n, key, when, amt):
    return {
        "id": str(n),
        "key": n,
        "account": key,
        "date": utc_text(when.isoformat()),
        "payment": rub(amt),
        "type": "OPERATION_TYPE_INPUT" if amt > 0 else "OPERATION_TYPE_OUTPUT",
        "state": "OPERATION_STATE_EXECUTED",
    }


def group(name, kind, *symbols):
    return {
        "name": name,
        "weight": 10,
        "assets": [{"uid": s, "ticker": s, "kind": kind, "board": "TEST", "buy": s != "OLD"} for s in symbols],
    }


def price(n):
    return number(n) | {"currency": "rub"}


class Broker(OrderClient):
    def __init__(self):
        self.posts = []
        self.active = {}
        self.report = "FILL"
        self.estimate = None

    def _send(self, method, p):
        if method == "UsersService/GetAccounts":
            return {
                "accounts": [
                    {
                        "id": "A",
                        "type": "ACCOUNT_TYPE_TINKOFF_IIS",
                        "status": "ACCOUNT_STATUS_OPEN",
                        "accessLevel": FULL_ACCESS,
                    }
                ]
            }
        if method.endswith("/GetOrders"):
            return self.active
        if method.endswith("/GetMaxLots"):
            return {"currency": "rub", "buyLimits": {"buyMaxLots": "100", "buyMoneyAmount": number(100000)}}
        if method.endswith("/GetOrderPrice"):
            n = int(p["quantity"])
            return {
                "initialOrderAmount": price(900 * n),
                "totalOrderAmount": price(910 * n + 1),
                "executedCommission": price(1),
                "lotsRequested": self.estimate or str(n),
            }
        if method.endswith("/PostOrder"):
            self.posts.append(p)
            if self.report == "timeout":
                raise TimeoutError
        elif method.endswith("/GetOrderState"):
            p = next(row for row in self.posts if row["orderId"] == p["orderId"])
        else:
            raise AssertionError(method)
        return {
            "totalOrderAmount": price(910 * int(p["quantity"]) + 1),
            "executedCommission": price(1),
            "orderRequestId": p["orderId"],
            "direction": p["direction"],
            "orderType": p["orderType"],
            "instrumentUid": p["instrumentId"],
            "lotsRequested": p["quantity"],
            "lotsExecuted": p["quantity"] if self.report == "FILL" else "1",
            "executionReportStatus": "EXECUTION_REPORT_STATUS_" + self.report,
            "stages": [{"tradeId": "mine", "quantity": p["quantity"]}],
        }


class PlanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = datetime(2026, 3, 3, 12, tzinfo=UTC)
        self.seed = {
            "accounts": {"iis": "A", "funds": "B", "stocks": "C"},
            "groups": [
                group("Займ 01", "bond", "B01"),
                group("Займ 02", "bond", "B02"),
                group("Фонд", "etf", "NEW", "OLD"),
                group("Акции", "share", "ORD", "PREF"),
            ],
        }
        self.details = {k: cash_detail(k, 10000, self.now) for k in "ABC"}
        self.sync = Mock()
        self.sync.store.read.return_value = {"latest": {"details": self.details}}
        self.sync.refresh_snapshot.return_value = "unchanged"
        self.ledger = InvestLedger(Path(tmp.name) / "test.db")
        self.history = Mock(ledger=self.ledger)
        self.history.client_factory.return_value._post.side_effect = self.quote
        self.broker = Broker()
        self.ask = 90
        for k in self.details:
            self.window(k)
        self.p = self.restart()
        self.assertEqual(self.p.read("A")["state"], "empty")
        self.now += timedelta(seconds=1)
        self.deposit = operation(1, "A", self.now, 5000)
        self.window("A", self.deposit)
        self.details["A"] = cash_detail("A", 15000, self.now)
        self.p.reconcile(self.now)

    def window(self, k, *items):
        self.ledger.merge(k, OperationWindow("2025-12-01T00:00:00Z", "2026-04-01T00:00:00Z", items))

    def restart(self):
        p = Planner(self.seed, self.sync, self.history, lambda: self.broker, lambda: self.now)
        p.reconcile(self.now)
        return p

    def quote(self, method, params):
        if method.endswith("BondBy"):
            uid = params["id"]
            return {
                "instrument": {
                    "uid": uid,
                    "ticker": uid,
                    "currency": "rub",
                    "classCode": "TEST",
                    "lot": 1,
                    "buyAvailableFlag": True,
                    "apiTradeAvailableFlag": True,
                    "nominal": price(1000),
                    "aciValue": price(10),
                    "minPriceIncrement": number(1),
                }
            }
        if method.endswith("GetTradingStatus"):
            return {
                "instrumentUid": params["instrumentId"],
                "tradingStatus": "SECURITY_TRADING_STATUS_NORMAL_TRADING",
                "apiTradeAvailableFlag": True,
                "limitOrderAvailableFlag": True,
            }
        if method.endswith("GetOrderBook"):
            return {
                "instrumentUid": params["instrumentId"],
                "orderbookTs": self.now.isoformat(),
                "asks": [{"price": number(self.ask), "quantity": "100"}],
            }
        raise AssertionError(method)

    def prepare(self):
        p = self.p.read("A")
        return self.p.action({"account": "A", "action": "prepare", "plan": p["id"]})["token"]

    def confirm(self, token, action="confirm"):
        return self.p.action({"account": "A", "action": action, "token": token})

    def test_confirm_only_once(self):
        plan = self.p.read("A")
        self.assertEqual(D(plan["budget"]), 5000)
        self.assertEqual(D(plan["cost"]), 4550)
        self.assertEqual([r["lots"] for r in plan["orders"]], [3, 2])
        self.assertIsNone(self.p.read("excluded"))
        token = self.prepare()
        self.assertFalse(self.broker.posts)
        self.confirm(token)
        self.assertEqual(len(self.broker.posts), 2)
        for order in self.broker.posts:
            self.assertEqual(order["priceType"], "PRICE_TYPE_POINT")
            self.assertEqual(order["price"], number(90))
            self.assertEqual(order["direction"], "ORDER_DIRECTION_BUY")
            self.assertEqual(order["orderType"], "ORDER_TYPE_LIMIT")
            self.assertFalse(order["confirmMarginTrade"])
        with self.assertRaisesRegex(InvestError, "expired"):
            self.confirm(token)
        self.assertEqual(len(self.broker.posts), 2)

    def test_cancel_expire_change(self):
        token = self.prepare()
        self.confirm(token, "cancel")
        with self.assertRaisesRegex(InvestError, "expired"):
            self.confirm(token)
        token = self.prepare()
        self.now += timedelta(seconds=46)
        with self.assertRaisesRegex(InvestError, "expired"):
            self.confirm(token)
        token = self.prepare()
        self.ask = 91
        with self.assertRaisesRegex(InvestError, "changed"):
            self.confirm(token)
        self.assertFalse(self.broker.posts)

    def test_history_and_read_only(self):
        token = self.prepare()
        data = {"account": "A", "weights": [100000, 200000, 300000, 400000], "version": 1}
        self.p.action(data | {"action": "preview"})
        self.assertEqual(self.p.version, 1)
        self.p.action(data | {"action": "save"})
        with self.assertRaisesRegex(InvestError, "expired"):
            self.confirm(token)
        self.p = self.restart()
        self.assertEqual(self.p.version, 2)
        with self.assertRaisesRegex(InvestError, "conflict"):
            self.p.action(data | {"action": "save"})
        self.p.trading = lambda: None
        self.p.reconcile(self.now)
        with self.assertRaisesRegex(InvestError, "disabled"):
            self.prepare()
        self.assertFalse(self.broker.posts)

    def test_partial_unknown_and_settlement(self):
        self.broker.report = "timeout"
        self.confirm(self.prepare())
        self.assertEqual(len(self.broker.posts), 1)
        self.broker.report = "PARTIALLYFILL"
        self.p = self.restart()
        self.assertTrue(self.p.read("A")["pending"])
        self.assertEqual(self.p.read("A")["lastOrders"][0]["done"], 1)
        self.broker.report = "FILL"
        r = Receipts(self.ledger)
        op = self.deposit | {
            "type": "OPERATION_TYPE_BUY",
            "instrumentUid": "B01",
            "quantity": "3",
            "trades": [{"num": "other", "quantity": "3"}],
        }
        r.reconcile(self.broker, [op])
        self.assertTrue(r.pending())
        op["trades"][0]["num"] = "mine"
        r.reconcile(self.broker, [op])
        self.assertFalse(r.pending())

    def test_broker_validation(self):
        self.broker.active = {"bad": True}
        with self.assertRaisesRegex(InvestError, "active"):
            self.prepare()
        self.broker.active = {}
        self.broker.estimate = "7"
        with self.assertRaisesRegex(InvestError, "price"):
            self.prepare()
        with self.assertRaisesRegex(InvestError, "unknown"):
            status({"executionReportStatus": "FILL"}, "request", {})
        self.assertFalse(self.broker.posts)

    def test_internal_transfer(self):
        rows = [
            operation(1, "A", self.now.replace(hour=23, minute=59, second=59), -100),
            operation(2, "B", self.now.replace(hour=0, minute=0, second=1) + timedelta(days=1), 100),
        ]
        details = {k: cash_detail(k, 1000 + amt, self.now) for k, amt in [("A", -100), ("B", 100)]}
        start = {"cash": {"A": "1000", "B": "1000"}, "start": "2026-02"}
        with self.assertRaisesRegex(InvestError, "ambiguous"):
            budgets(details, rows, start, "2026")
        for op in rows:
            op["parentOperationId"] = "shared"
        info = budgets(details, rows, start, "2026")
        self.assertEqual(info["B"]["annual"], 0)
        self.assertEqual(info["B"]["budget"], 0)

    def test_group_limits(self):
        self.assertEqual(sum(percentages([97, 1, 2, 3])), 1000000)
        self.assertFalse(permitted("bond", "funds", 399999, False))
        self.assertTrue(permitted("bond", "funds", 400000, False))
        self.assertFalse(permitted("bond", "funds", 500000, True))
        q = {
            "lot": 1,
            "cost": D(100),
            "mark": D(100),
            "volume": 200,
            "limit": D(100),
            "clean": D(100),
            "nkd": D(0),
        }

        def plan(i, role, values):
            return allocate(
                [self.seed["groups"][i]],
                [100],
                D(10000),
                values,
                role,
                D(11000),
                D(0),
                dict.fromkeys(["NEW", "ORD", "PREF", "B01"], q),
                D(".005"),
            )["orders"]

        self.assertFalse(plan(0, "iis", {"B01": {"iis": D(2000), "funds": D(8000)}}))
        self.assertEqual(
            [(o["ticker"], o["lots"]) for o in plan(2, "funds", {"OLD": {"stocks": D(9000)}})], [("NEW", 10)]
        )
        self.assertEqual([o["lots"] for o in plan(3, "stocks", {"ORD": {"iis": D(1200)}})], [38, 50])

    def test_concurrent_submissions_blocked(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        lines = self.p.read("A")["orders"]
        barrier = Barrier(2)
        self.broker.report = "timeout"

        def run(_):
            receipt = Receipts(self.ledger)
            barrier.wait(timeout=5)
            try:
                receipt.execute(
                    self.broker,
                    "A",
                    lines,
                    self.now + timedelta(seconds=30),
                    lambda: self.now,
                    1,
                    self.details["A"]["type"],
                    (D(2731), D(1821)),
                )
            except InvestError as err:
                return err.code
            return "sent"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(run, (1, 2)), ["sent", "pending"])
        self.assertEqual(len(self.broker.posts), 1)

    def test_bad_balance_and_duplicates(self):
        self.window("A", self.deposit)
        self.assertEqual(D(self.restart().read("A")["budget"]), 5000)
        self.details["A"]["balances"]["blocked"] = [rub(14000)]
        self.assertEqual(D(self.restart().read("A")["budget"]), 1000)
        self.details["A"]["balances"]["money"] = [rub(1)]
        self.assertEqual(self.restart().read("A")["state"], "balance")

    def test_coupons_sales_fees_and_spending(self):
        rows = [self.deposit]
        for i, (kind, amount) in enumerate(
            [("COUPON", 30), ("BUY", -1000), ("BROKER_FEE", -2), ("SELL", 1200), ("OUTPUT", -200)], 2
        ):
            rows.append(operation(i, "A", self.now, amount) | {"type": "OPERATION_TYPE_" + kind})
        rows[2]["commission"] = rub(-2)
        rows[3]["commissionDuplicate"] = True
        info = budgets(
            {"A": cash_detail("A", 15028, self.now)}, rows, {"start": "2026-01", "cash": {"A": "10000"}}, "2026"
        )["A"]
        self.assertEqual(info["annual"], 5000)
        self.assertEqual(info["budget"], 3798)

    def test_intrusion_does_not_submit(self):
        token = self.prepare()
        for account, payload in [("B", {}), ("A", {"lots": 20}), ("A", {"price": 10})]:
            with self.assertRaises(InvestError):
                self.p.action({"account": account, "action": "confirm", "token": token} | payload)
        self.assertFalse(self.broker.posts)

    def test_sync_failure_does_not_hide_unknown_receipt(self):
        self.broker.report = "timeout"
        self.confirm(self.prepare())
        self.details["A"]["state"] = "stale"
        self.p.reconcile(self.now)
        self.assertEqual(self.p.read("A")["lastOrders"][0]["state"], "UNKNOWN")
        self.assertTrue(self.p.read("A")["pending"])

    def test_snapshot_cutoff_handles_deposit_inside_first_cycle(self):
        info = budgets(
            {"A": self.details["A"]},
            [self.deposit],
            {"start": "2026-01", "cutoffs": {"A": self.deposit["date"]}, "cash": {"A": "15000"}},
            "2026",
        )
        self.assertEqual(info["A"]["budget"], 0)
        self.assertEqual(info["A"]["annual"], 5000)

    def test_reprice_other_account_invalidates_confirmation(self):
        row = {
            "instrumentType": "etf",
            "instrumentUid": "OLD",
            "classCode": "TEST",
            "ticker": "OLD",
            "quantity": "1",
            "currentPrice": rub(100),
        }
        detail = self.details["B"]
        detail["positions"].append(row)
        detail["total"] = rub(10100)
        self.p.reconcile(self.now)
        token = self.prepare()
        detail["total"] = rub(19900)
        row["currentPrice"] = rub(9900)
        with self.assertRaisesRegex(InvestError, "changed"):
            self.confirm(token)
        self.assertFalse(self.broker.posts)

    def test_later_commission_increase_stops_batch(self):
        token = self.prepare()
        original = self.broker.preflight

        def changed(*args):
            amounts = original(*args)
            return (amounts[0] + 1,) if self.broker.posts else amounts

        self.broker.preflight = changed
        self.confirm(token)
        self.assertEqual(len(self.broker.posts), 1)

    def test_rounding_does_not_mask_missing_position(self):
        detail = self.details["B"]
        detail["positions"] += [
            {"instrumentType": "share", "quantity": "1", "ticker": f"EX{i}", "currentPrice": rub(10)}
            for i in range(7)
        ]
        detail["total"] = rub("10070.033")
        self.assertEqual(self.restart().read("A")["state"], "ready")
        detail["total"] = rub("10071")
        self.assertEqual(self.restart().read("A")["state"], "valuation")
