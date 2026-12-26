"""Exercise catalog and structure changes with a synthetic broker and real ledger."""

import unittest
from contextlib import closing
from datetime import timedelta
from decimal import Decimal as D

import test_invest_plan as fixture
from invest_client import InvestError
from invest_strategy import editable


class StrategyTest(unittest.TestCase):
    def setUp(self):
        self.t = t = fixture.PlanTest()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.p = t.p
        self.item = {
            "uid": "FRESH",
            "ticker": "FRESH@",
            "instrumentKind": "INSTRUMENT_TYPE_SHARE",
            "classCode": "TEST",
            "name": "Новая бумага",
            "isin": "TEST123",
            "buyAvailableFlag": True,
            "apiTradeAvailableFlag": True,
            "lot": 10,
            "currency": "rub",
        }

        def dispatch(method, params):
            if method.endswith("/FindInstrument"):
                return {"instruments": [self.item, self.item, {"uid": "f", "instrumentType": "future"}]}
            if method.endswith("/GetInstrumentBy"):
                if params["id"] == "B01":
                    return {
                        "instrument": self.item
                        | {"uid": "B01", "ticker": "B01", "instrumentKind": "INSTRUMENT_TYPE_BOND"}
                    }
                return {"instrument": self.item}
            return t.quote(method, params)

        t.history.client_factory.return_value._post.side_effect = dispatch
        self.draft = editable(self.p.seed)
        self.weights = self.p.read("A")["weights"]

    def call(self, action, **data):
        return self.p.action({"action": action, "account": "A", **data})

    def apply(self, action="apply"):
        return self.call(action, definition=self.draft, version=self.p.version, weights=self.weights)

    def holding(self):
        d = self.t.details["C"]
        d["positions"].append(
            {
                "instrumentType": "share",
                "instrumentUid": "FRESH",
                "classCode": "TEST",
                "ticker": "FRESH@",
                "quantity": "2",
                "currentPrice": fixture.rub(125),
            }
        )
        d["total"] = fixture.rub(10250)
        self.p.reconcile(self.t.now)

    def test_discovery_ignore_add_and_restart(self):
        self.holding()
        found = self.p.read("A")["candidates"]
        self.assertEqual(found[0]["holdings"][0]["account"], "C")
        self.assertEqual(found[0]["url"], "https://www.tbank.ru/invest/stocks/FRESH%40/")
        self.assertEqual(self.call("search", query="FRESH")["items"][0]["uid"], "FRESH")
        self.assertEqual(self.call("inspect", uid="FRESH")["lot"], 10)
        self.draft["ignored"] = ["FRESH"]
        self.apply()
        self.p = self.t.restart()
        self.assertFalse(self.p.read("A")["candidates"])
        self.draft["ignored"] = []
        self.draft["groups"].append({"name": "Пятая", "route": "", "assets": [{"uid": "FRESH", "buy": True}]})
        self.weights = [200000] * 5
        preview = self.apply("propose")
        row = next(r for r in preview["rows"] if r["index"] == 4)
        self.assertEqual(D(row["value"]), 250)
        self.assertEqual(self.p.version, 2)
        self.apply()
        self.p = self.t.restart()
        self.assertEqual(self.p.version, 3)
        self.assertEqual(len(self.call("manage", version=1)["definition"]["groups"]), 4)
        self.assertEqual(len(self.call("manage")["definition"]["groups"]), 5)
        self.assertFalse(self.p.read("A")["candidates"])
        self.assertFalse(self.t.broker.posts)

    def test_bad_identity_or_untrusted_fields(self):
        self.draft["groups"][3]["assets"].append({"uid": "FRESH", "buy": True})
        self.item["uid"] = "OTHER"
        with self.assertRaisesRegex(InvestError, "identity"):
            self.apply()
        self.item["uid"] = "FRESH"
        self.item["currency"] = "usd"
        with self.assertRaisesRegex(InvestError, "unsupported"):
            self.apply()
        self.draft["groups"][3]["assets"][-1]["ticker"] = "FORGED"
        with self.assertRaisesRegex(InvestError, "invalid"):
            self.apply()
        self.assertEqual(self.p.version, 1)

    def test_duplicate_and_mixed_group(self):
        self.draft["groups"][2]["assets"].append({"uid": "ORD", "buy": True})
        with self.assertRaises(InvestError):
            self.apply()
        self.draft["groups"][3]["assets"].pop(0)
        with self.assertRaises(InvestError):
            self.apply()
        self.assertEqual(self.p.version, 1)

    def test_route_invalidates_ticket_and_prevents_overlap(self):
        token = self.t.prepare()
        self.draft["groups"][0]["route"] = "B"
        self.apply()
        with self.assertRaisesRegex(InvestError, "expired"):
            self.t.confirm(token)
        with self.assertRaisesRegex(InvestError, "conflict"):
            self.call("apply", version=1, definition=self.draft, weights=self.weights)
        self.t.window("B", fixture.operation(3, "B", self.t.now, 4000))
        self.t.details["B"] = fixture.cash_detail("B", 14000, self.t.now)
        self.t.history.client_factory.return_value._post.side_effect = lambda method, params: (
            {} if method.endswith("/EtfBy") else self.t.quote(method, params)
        )
        self.p = self.t.restart()
        self.assertEqual({o["ticker"] for o in self.p.read("A")["orders"]}, {"B02"})
        self.assertEqual({o["ticker"] for o in self.p.read("B")["orders"]}, {"B01"})

    def test_extra_account_own_cutoff_and_detach(self):
        t = self.t
        t.details["X"] = fixture.cash_detail("X", 1000, t.now)
        original = fixture.operation(4, "X", t.now, 1000)
        t.window("X", original)
        self.draft["extra"] = ["X"]
        self.draft["groups"][0]["route"] = "X"
        self.apply()
        self.p = t.restart()
        self.assertEqual(D(self.p.read("X")["budget"]), 0)
        self.assertEqual(D(self.p.read("A")["budget"]), 5000)
        t.now += timedelta(seconds=1)
        t.details["X"] = fixture.cash_detail("X", 3000, t.now)
        t.window("X", original, fixture.operation(5, "X", t.now, 2000))
        self.p.reconcile(t.now)
        self.assertEqual(D(self.p.read("X")["budget"]), 2000)
        self.assertEqual(self.p.read("X")["orders"][0]["ticker"], "B01")
        self.draft["extra"] = []
        with self.assertRaisesRegex(InvestError, "invalid"):
            self.apply()
        self.draft["groups"][0]["route"] = ""
        self.apply()
        self.p = t.restart()
        self.assertIsNone(self.p.read("X"))
        self.assertEqual(D(self.p.read("A")["budget"]), 5000)

    def test_detach_after_first_baseline_keeps_internal_transfer(self):
        t = self.t
        with closing(t.ledger.connect()) as db, db:
            db.execute("DELETE FROM invest_budget_start")
        t.details["X"] = fixture.cash_detail("X", 3000, t.now)
        t.window("X")
        self.draft["extra"] = ["X"]
        self.apply()
        self.p = t.restart()
        t.now += timedelta(seconds=1)
        t.details["X"] = fixture.cash_detail("X", 1000, t.now)
        t.details["A"] = fixture.cash_detail("A", 17000, t.now)
        pair = {"parentOperationId": "transfer"}
        t.window("X", fixture.operation(2, "X", t.now, -2000) | pair)
        t.window("A", t.deposit, fixture.operation(3, "A", t.now, 2000) | pair)
        self.p.reconcile(t.now)
        self.assertEqual(D(self.p.read("A")["budget"]), 0)
        self.draft["extra"] = []
        self.apply()
        self.p = t.restart()
        self.assertEqual(D(self.p.read("A")["budget"]), 0)
        self.assertEqual(self.p.cache["annual"], 5000)

    def test_quick_toggle_preserves_closed_membership(self):
        t = self.t
        t.details["X"] = fixture.cash_detail("X", 3000, t.now)
        t.window("X")
        self.draft["extra"] = ["X"]
        self.apply()
        self.p = t.restart()
        self.draft["extra"] = []
        self.apply()
        t.now += timedelta(seconds=1)
        t.details["X"] = fixture.cash_detail("X", 1000, t.now)
        t.details["A"] = fixture.cash_detail("A", 17000, t.now)
        pair = {"parentOperationId": "external"}
        t.window("X", fixture.operation(2, "X", t.now, -2000) | pair)
        t.window("A", t.deposit, fixture.operation(3, "A", t.now, 2000) | pair)
        self.p = t.restart()
        self.assertEqual(D(self.p.read("A")["budget"]), 7000)
        self.draft["extra"] = ["X"]
        self.apply()
        self.draft["extra"] = []
        self.apply()
        self.p = t.restart()
        self.assertEqual(D(self.p.read("A")["budget"]), 7000)

    def test_detach_despite_failed_valuation(self):
        t = self.t
        t.details["X"] = fixture.cash_detail("X", 1000, t.now)
        t.window("X")
        self.draft["extra"] = ["X"]
        self.apply()
        t.details["X"]["positions"].append(
            {"instrumentUid": "BROKEN", "instrumentType": "bond", "quantity": "1", "ticker": "BROKEN"}
        )
        self.p = t.restart()
        self.assertEqual(self.p.read("A")["state"], "valuation")
        self.assertTrue(self.call("manage")["incomplete"])
        with self.assertRaises(InvestError):
            self.apply("propose")
        self.draft["extra"] = []
        self.apply()
        self.p = t.restart()
        self.assertEqual(self.p.read("A")["state"], "ready")

    def test_missing_explicit_share_quote_does_not_block_bonds(self):
        self.draft["groups"][3]["route"] = "A"
        ctx = self.p.cache
        ctx["info"]["A"]["budget"] = D(500)
        ctx["info"]["B"]["budget"] = D(2000)
        ctx["annual"] = D(400000)
        seed = self.p.seed
        seed["groups"][3]["route"] = "A"
        plans = self.p._plans(ctx, self.weights, seed)
        self.assertEqual({o["ticker"] for o in plans["B"]["orders"]}, {"B01", "B02"})

    def test_structure_save_blocked_by_unknown_order(self):
        self.t.broker.report = "timeout"
        self.t.confirm(self.t.prepare())
        self.draft["groups"][0]["name"] = "Обновлено"
        with self.assertRaisesRegex(InvestError, "pending"):
            self.apply()
        self.assertEqual(self.p.version, 1)

    def test_reject_inactive_and_unsupported_accounts(self):
        self.t.details["X"] = fixture.cash_detail("X", 1000, self.t.now) | {"status": "ACCOUNT_STATUS_CLOSED"}
        self.draft["extra"] = ["X"]
        with self.assertRaisesRegex(InvestError, "account"):
            self.apply()
        self.assertNotIn("X", [a["id"] for a in self.call("manage")["accounts"]])

    def test_remove_and_restore_without_mixing_weights(self):
        self.draft["groups"].pop(0)
        self.weights = [200000, 300000, 500000]
        self.apply()
        self.p = self.t.restart()
        self.assertEqual(self.p.read("A")["weights"], self.weights)
        self.assertEqual(self.p.groups[0]["name"], "Займ 02")
        old = self.call("manage", version=1)
        self.weights = old["weights"]
        self.draft = editable(self.t.seed)
        self.apply()
        self.assertEqual(self.p.groups[0]["name"], "Займ 01")
        self.assertEqual(self.p.version, 3)
