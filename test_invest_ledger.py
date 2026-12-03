import tempfile
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

from invest_client import READ_ONLY, Account, InvestClient, OperationWindow
from invest_history import InvestHistory
from invest_ledger import InvestLedger

START = "2026-06-01T00:00:00Z"
END = "2026-06-30T23:59:59Z"
WHEN = "2026-06-12T09:30:12Z"


def operation(remote_id, *, kind="OPERATION_TYPE_BUY", state="OPERATION_STATE_EXECUTED",
              parent=None, payment="-100", commission=None, timestamp=WHEN):
    result = {"id":remote_id, "brokerAccountId":"demo", "type":kind, "state":state,
              "date":timestamp, "instrumentUid":"asset", "payment":{"units":payment, "currency":"rub"}}
    if parent is not None:
        result["parentOperationId"] = parent
    if commission is not None:
        result["commission"] = {"units":commission, "currency":"rub"}
    return result


class InvestmentJournalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = InvestLedger(Path(directory.name) / "journal.sqlite3")
        self.client = InvestClient("synthetic", opener=Mock())

    def read_window(self, pages, *, limit=3):
        self.client._post = Mock(side_effect=pages)
        return self.client.fetch_operations("demo", START, END, limit=limit)

    def test_cursor_replay_preserves_economic_multiplicity(self):
        initial = self.read_window([
            {"items":[operation("first")], "hasNext":True, "nextCursor":"opaque-2"},
            {"items":[operation("second")], "hasNext":False, "nextCursor":"unused"},
        ])
        self.assertEqual(self.client._post.call_args_list[-1].args[1]["cursor"], "opaque-2")
        self.assertEqual(self.ledger.merge("demo", initial).inserted, 2)
        before = self.ledger.get_operations("demo", START, END)["rows"]
        replay = self.read_window([{"items":[operation("second"), operation("reissued")]}], limit=71)
        self.assertEqual(self.ledger.merge("demo", replay).inserted, 0)
        after = self.ledger.get_operations("demo", START, END)["rows"]
        self.assertEqual(sorted(row["key"] for row in after), sorted(row["key"] for row in before))
        self.assertEqual(sorted(row["id"] for row in after), ["reissued", "second"])

    def test_incomplete_window_keeps_history(self):
        initial = self.read_window([{"items":[operation("first")]}])
        self.ledger.merge("demo", initial)
        incomplete = self.read_window([
            {"items":[operation("new")], "hasNext":True, "nextCursor":"same"},
            {"items":[], "hasNext":True, "nextCursor":"same"},
        ])
        self.assertEqual(incomplete.error, "repeated_cursor")
        self.assertEqual(self.ledger.merge("demo", incomplete).state, "incomplete")
        self.assertEqual([row["id"] for row in self.ledger.get_operations("demo", START, END)["rows"]], ["first"])
        self.assertEqual(len(self.ledger.get_operations("demo", START, END)["coverage"]), 1)
        missing_old = OperationWindow(START, END, ())
        self.assertEqual(self.ledger.merge("demo", missing_old).state, "incomplete")
        self.assertEqual(len(self.ledger.get_operations("demo", START, END)["rows"]), 1)

    def test_closed_account_has_journal_and_commission_is_not_counted_twice(self):
        rows = [
            operation("buy", commission="-3"),
            operation("canceled-fee", kind="OPERATION_TYPE_BROKER_FEE", state="OPERATION_STATE_CANCELED",
                      payment="-3", parent="buy"),
            operation("fee", kind="OPERATION_TYPE_BROKER_FEE", payment="-3", parent="buy"),
            operation("canceled", state="OPERATION_STATE_CANCELED", payment="0"),
        ]
        self.ledger.merge("demo", self.read_window([{"items":rows}]))
        result = self.ledger.get_operations("demo", START, END)
        self.assertEqual(result["total"], 4)
        fee = next(row for row in result["rows"] if row["id"] == "fee")
        self.assertTrue(fee["commissionDuplicate"])
        canceled = self.ledger.get_operations("demo", START, END, state="OPERATION_STATE_CANCELED",
                                             kind="OPERATION_TYPE_BUY")
        self.assertEqual([row["id"] for row in canceled["rows"]], ["canceled"])
        csv = self.ledger.operations_csv("demo", START, END, state="OPERATION_STATE_CANCELED",
                                        kind="OPERATION_TYPE_BUY").decode("utf-8-sig")
        self.assertIn("canceled", csv)
        self.assertNotIn("OPERATION_TYPE_BROKER_FEE", csv)

    def test_archived_history_uses_dates_of_the_closed_account(self):
        self.client.get_accounts = Mock(return_value=[
            Account("demo", "Synthetic archive", "ACCOUNT_TYPE_TINKOFF_IIS", "ACCOUNT_STATUS_CLOSED",
                    READ_ONLY, START, END),
        ])
        self.client._post = Mock(return_value={"items":[operation("archived")]})
        service = InvestHistory(self.ledger, Mock(), lambda: self.client,
                                clock=lambda: datetime(2026, 7, 5, tzinfo=UTC))
        self.addCleanup(service.close)
        self.assertEqual(service._load_operations(self.client, "demo")["state"], "ready")
        sent = self.client._post.call_args.args[1]
        self.assertEqual(sent["to"], "2026-06-30T23:59:59.000000+00:00")
        self.assertEqual(sent["from"], "2026-06-01T00:00:00.000000+00:00")
        self.assertEqual(self.ledger.get_operations("demo", START, END)["total"], 1)

    def test_figi_filters_alongside_uid(self):
        row = operation("dual-identifier") | {"figi":"SYNTHETIC-FIGI"}
        self.ledger.merge("demo", self.read_window([{"items":[row]}]))
        for identifier in ("asset", "SYNTHETIC-FIGI"):
            self.assertEqual(self.ledger.get_operations("demo", START, END, instrument=identifier)["total"], 1)
            self.assertIn(b"dual-identifier", self.ledger.operations_csv("demo", START, END, instrument=identifier))

    def test_history_queue_distinguishes_scope_and_period(self):
        service = InvestHistory(self.ledger, Mock(), lambda: self.client)
        self.addCleanup(service.close)
        service._executor.submit = Mock()
        first = service.request_report("demo", START, END)
        self.assertEqual(service.request_report("demo", START, END), first)
        service.request_report("demo", START, "2026-06-24T23:59:59Z")
        service.request_report("another", START, END)
        self.assertEqual(service._executor.submit.call_count, 3)
        self.assertEqual(service.status("report", "another", START, END)["scope"], "another")
        self.assertEqual(service.status("report", "missing", START, END)["state"], "idle")

    def test_reissued_equal_fees_keep_their_local_parent(self):
        first = [operation("parent-a", payment="-100"), operation("parent-b", payment="-200"),
                 operation("fee-a", kind="OPERATION_TYPE_BROKER_FEE", payment="-1", parent="parent-a"),
                 operation("fee-b", kind="OPERATION_TYPE_BROKER_FEE", payment="-1", parent="parent-b")]
        self.ledger.merge("demo", self.read_window([{"items":first}]))
        def keys():
            return {row["parentOperationId"]:row["key"] for row in self.ledger.get_operations(
                "demo", START, END, kind="OPERATION_TYPE_BROKER_FEE")["rows"]}
        previous = keys()
        replay = first[:2] + [first[3] | {"id":"fee-b-new"}, first[2] | {"id":"fee-a-new"}]
        outcome = self.ledger.merge("demo", self.read_window([{"items":replay}]))
        self.assertEqual(outcome.state, "complete")
        self.assertEqual(keys(), previous)

    def test_global_and_scoped_refresh_never_fetch_same_account_concurrently(self):
        entitled = Account("demo", "Synthetic", "ACCOUNT_TYPE_TINKOFF", "ACCOUNT_STATUS_OPEN",
                           READ_ONLY, START)
        entered, unblock, second_started = threading.Event(), threading.Event(), threading.Event()
        client_a, client_b = (Mock(get_accounts=Mock(return_value=[entitled])) for _ in range(2))
        finished = []
        closing = datetime.fromisoformat(END)

        def fetch(client_started, state, wait=False):
            def load(account, start, end):
                client_started.set()
                if wait:
                    unblock.wait(2)
                return self.read_window([{"items":[operation("scoped", state=state)]}])
            return load

        client_a.fetch_operations.side_effect = fetch(entered, "OPERATION_STATE_PROGRESS", wait=True)
        client_b.fetch_operations.side_effect = fetch(second_started, "OPERATION_STATE_EXECUTED")
        service = InvestHistory(self.ledger, Mock(), lambda: None, clock=lambda: closing)
        self.addCleanup(service.close)
        one = threading.Thread(target=lambda: finished.append(service._load_operations(client_a, None)))
        two = threading.Thread(target=lambda: finished.append(service._load_operations(client_b, "demo")))
        one.start()
        self.assertTrue(entered.wait(1))
        two.start()
        try:
            self.assertFalse(second_started.wait(0.1))
        finally:
            unblock.set()
            one.join(2)
            two.join(2)
        self.assertEqual(len(finished), 2)
        self.assertEqual(self.ledger.get_operations("demo", START, END)["rows"][0]["state"], "OPERATION_STATE_EXECUTED")
