import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from finance_hub import Handler, connect
from invest_client import Account, InvestError, Portfolio
from invest_store import InvestStore
from invest_sync import InvestSync

READ_ONLY = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"


def account(account_id, status="ACCOUNT_STATUS_OPEN", kind="ACCOUNT_TYPE_TINKOFF"):
    return Account(account_id, account_id, kind, status, READ_ONLY)


def portfolio(value):
    return Portfolio({"value": str(value), "currency": "RUB"}, None, None, None, [])


@contextmanager
def local_server(sync):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.invest = sync
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "ledger.sqlite3"
        with connect(self.path) as db:
            db.execute("INSERT INTO decision VALUES ('old-series', 'confirmed')")
            db.commit()
        self.clock = datetime(2025, 11, 5, 10, tzinfo=UTC)
        self.client = Mock()
        self.client.get_accounts.return_value = [account("alpha"), account("beta"), account("alpha")]
        self.data = {"alpha": portfolio(100), "beta": portfolio(200)}
        self.client.get_portfolio.side_effect = lambda account_id, currency: self.data[account_id]
        self.client.get_positions.return_value = {"money": [{"value": "99", "currency": "RUB"}], "blocked": []}
        self.sync = InvestSync(InvestStore(self.path), lambda: self.client, clock=lambda: self.clock)

    def test_snapshot_keeps_last_complete_total(self):
        result = self.sync.refresh_snapshot()
        self.assertEqual(result, "updated")
        overview = self.sync.overview()
        self.assertEqual(overview["total"], {"value": "300", "currency": "RUB"})
        self.assertEqual(overview["coverage"]["assessed"], 2)
        self.assertEqual(len(overview["accounts"]), 2)
        self.assertEqual(self.client.get_portfolio.call_count, 2)
        old_time = overview["asOf"]
        old_version = overview["version"]
        self.clock += timedelta(minutes=2)
        self.assertEqual(self.sync.refresh_snapshot(), "unchanged")
        self.assertGreater(self.sync.overview()["version"], old_version)
        self.assertNotEqual(self.sync.overview()["asOf"], old_time)
        complete_time = self.sync.overview()["asOf"]
        self.client.get_portfolio.side_effect = [portfolio(110), InvestError("rate_limit")]
        self.clock += timedelta(minutes=2)
        self.assertEqual(self.sync.refresh_snapshot(), "stale")
        overview = self.sync.overview()
        self.assertEqual((overview["state"], overview["asOf"], overview["total"]["value"]),
                         ("stale", complete_time, "300"))
        self.assertEqual(overview["coverage"]["assessed"], 1)
        self.assertEqual(overview["coverage"]["excluded"], [{"id": "beta", "reason": "rate_limit"}])
        reopened = InvestSync(InvestStore(self.path), lambda: self.client)
        self.assertEqual(reopened.overview(), overview)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM decision").fetchone()[0], "confirmed")

    def test_class_valuation_follows_the_same_scope_and_snapshot_as_the_total(self):
        def rub(value):
            return {"value": str(value), "currency": "RUB"}

        self.data["alpha"] = replace(portfolio(100), class_values={"share": rub(80), "etf": rub(20)})
        self.data["beta"] = replace(portfolio(200), class_values={"share": rub(170)})
        self.assertEqual(self.sync.refresh_snapshot(), "updated")
        overview = self.sync.overview()
        self.assertEqual(overview["classValues"], {"share": rub(250)})
        self.assertEqual(self.sync.portfolio("alpha")["classValues"], {"share": rub(80), "etf": rub(20)})
        self.client.get_portfolio.side_effect = [
            replace(portfolio(110), class_values={"share": rub(90)}), InvestError("rate_limit"),
        ]
        self.clock += timedelta(minutes=2)
        self.assertEqual(self.sync.refresh_snapshot(), "stale")
        stale = self.sync.overview()
        self.assertEqual((stale["asOf"], stale["total"], stale["classValues"]),
                         (overview["asOf"], rub(300), {"share": rub(250)}))

    def test_partial_empty_and_excluded_accounts(self):
        self.client.get_accounts.return_value += [
            account("old", "ACCOUNT_STATUS_CLOSED"), account("box", kind="ACCOUNT_TYPE_INVEST_BOX"),
        ]
        self.client.get_portfolio.side_effect = [portfolio(100), InvestError("unavailable")]
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.assertEqual(self.sync.overview()["total"]["value"], "100")
        self.assertEqual(self.sync.portfolio("old")["state"], "closed")
        self.assertEqual(self.sync.portfolio("box")["state"], "unsupported")
        self.client.get_accounts.return_value = []
        self.assertEqual(self.sync.refresh_snapshot(), "error")
        self.assertEqual(self.sync.portfolio("alpha")["reason"], "account_not_visible")
        empty = InvestSync(InvestStore(self.path.with_name("empty.sqlite3")), lambda: self.client)
        self.assertEqual(empty.refresh_snapshot(), "empty")
        self.assertIsNone(empty.overview()["total"])
        self.assertIsNone(empty.portfolio("alpha"))

    def test_complete_requires_a_single_observation_window(self):
        def slow_portfolio(account_id, currency):
            if account_id == "beta":
                self.clock += timedelta(seconds=61)
            return self.data[account_id]

        self.client.get_portfolio.side_effect = slow_portfolio
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.assertEqual(self.sync.overview()["total"]["value"], "100")
        self.assertEqual(self.sync.overview()["coverage"]["excluded"], [{"id": "beta", "reason": "window_elapsed"}])

    def test_positions_rate_limit_pauses_before_requesting_another_account(self):
        self.client.get_positions.side_effect = InvestError("rate_limit")
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.assertEqual(self.sync.overview()["error"], "rate_limit")
        self.assertEqual(self.sync.overview()["total"]["value"], "100")
        self.assertIsNone(self.sync.portfolio("alpha")["balances"])
        self.client.get_portfolio.assert_called_once_with("alpha", currency="RUB")

    def test_global_pause_blocks_the_rest_calls_after_in_flight_portfolio(self):
        pause = threading.Event()
        self.sync.broker_paused = pause.is_set

        def first_portfolio(account_id, currency):
            pause.set()
            return self.data[account_id]

        self.client.get_portfolio.side_effect = first_portfolio
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.assertEqual(self.sync.overview()["error"], "broker_pause_active")
        self.assertEqual(self.sync.portfolio("alpha")["total"]["value"], "100")
        self.client.get_portfolio.assert_called_once_with("alpha", currency="RUB")
        self.client.get_positions.assert_not_called()

    def test_previous_balance_limit_does_not_hide_another_account_on_next_read(self):
        self.client.get_positions.side_effect = InvestError("rate_limit")
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.client.get_portfolio.side_effect = [InvestError("unavailable"), self.data["beta"]]
        self.client.get_positions.side_effect = None
        self.clock += timedelta(minutes=2)
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.assertIsNone(self.sync.overview()["error"])
        self.assertEqual(self.sync.portfolio("beta")["total"]["value"], "200")

    def test_position_event_during_refresh_schedules_one_more_read(self):
        entered, released = threading.Event(), threading.Event()

        def positions(account_id):
            if account_id == "beta" and not entered.is_set():
                entered.set()
                released.wait(2)
            return {"money":[], "blocked":[]}

        self.client.get_positions.side_effect = positions
        self.sync.request_refresh()
        self.addCleanup(self.sync.close)
        self.assertTrue(entered.wait(2))
        self.sync.request_refresh(again=True)
        self.sync.request_refresh(again=True)
        released.set()
        self.sync._worker.join(3)
        self.assertEqual([item.args[0] for item in self.client.get_positions.call_args_list], ["alpha", "beta", "alpha", "beta"])

    def test_unsupported_invest_box_is_not_a_confirmed_empty_portfolio(self):
        self.client.get_accounts.return_value = [account("box", kind="ACCOUNT_TYPE_INVEST_BOX")]
        self.assertEqual(self.sync.refresh_snapshot(), "partial")
        self.assertEqual(self.sync.overview()["coverage"]["known"], 1)
        self.assertIsNone(self.sync.overview()["total"])
        self.assertNotIn("complete", self.sync.store.read())

    def test_late_balances_are_not_published_with_earlier_valuation(self):
        self.client.get_accounts.return_value = [account("alpha")]

        def slow_balances(account_id):
            self.clock += timedelta(seconds=61)
            return {"money": [{"value": "99", "currency": "RUB"}]}

        self.client.get_positions.side_effect = slow_balances
        self.sync.refresh_snapshot()
        self.assertEqual(self.sync.overview()["total"]["value"], "100")
        self.assertIsNone(self.sync.portfolio("alpha")["balances"])
        self.assertEqual(self.sync.portfolio("alpha")["balancesReason"], "window_elapsed")

    def test_unchanged_when_broker_reorders_positions_or_balances(self):
        self.client.get_accounts.return_value = [account("alpha")]
        positions = [{"instrumentUid": "one"}, {"instrumentUid": "two"}]
        cash = [{"value": "5", "currency": "USD"}, {"value": "6", "currency": "RUB"}]
        self.data["alpha"] = Portfolio(self.data["alpha"].total, None, None, None, positions)
        self.client.get_positions.return_value = {"money": cash, "blocked": []}
        self.assertEqual(self.sync.refresh_snapshot(), "updated")
        self.data["alpha"] = Portfolio(self.data["alpha"].total, None, None, None, positions[::-1])
        self.client.get_positions.return_value = {"money": cash[::-1], "blocked": []}
        self.assertEqual(self.sync.refresh_snapshot(), "unchanged")

    def test_visible_scope_does_not_silently_drop_a_previously_assessed_account(self):
        self.sync.refresh_snapshot()
        self.client.get_accounts.return_value = [account("alpha")]
        self.assertEqual(self.sync.refresh_snapshot(), "stale")
        overview = self.sync.overview()
        self.assertEqual(overview["total"]["value"], "300")
        self.assertEqual(overview["coverage"]["excluded"], [{"id": "beta", "reason": "account_not_visible"}])

    def test_disconnected_never_requests_data(self):
        sync = InvestSync(InvestStore(self.path), lambda: self.client, configured=lambda: False)
        self.assertEqual(sync.request_refresh(), {"jobId": None, "state": "disconnected"})
        self.assertEqual(sync.overview()["version"], 0)
        self.client.get_accounts.assert_not_called()

    def test_http_jobs_are_joined_and_reads_use_sqlite(self):
        entered, release = threading.Event(), threading.Event()

        def slow_accounts():
            entered.set()
            release.wait(3)
            return [account("alpha")]

        self.client.get_accounts.side_effect = slow_accounts
        with local_server(self.sync) as server:
            def request(method, path, headers=None):
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                try:
                    connection.request(method, path, headers=headers or {})
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()

            origin = {"Origin": f"http://127.0.0.1:{server.server_port}"}
            self.assertEqual(request("POST", "/api/invest/refresh")[0], 403)
            self.assertEqual(request("GET", "/api/invest/overview", {"Host": "example.invalid"})[0], 403)
            try:
                code, first = request("POST", "/api/invest/refresh", origin)
                self.assertEqual(code, 202)
                self.assertTrue(entered.wait(2))
                self.assertEqual(request("POST", "/api/invest/refresh", origin), (202, first))
                self.assertEqual(request("GET", "/api/invest/overview")[1]["state"], "loading")
            finally:
                release.set()
                self.sync.close()
            self.assertEqual(request("GET", "/api/invest/overview")[1]["total"]["value"], "100")
            self.assertEqual(request("GET", "/api/invest/portfolio?account=alpha")[1]["balances"]["money"][0]["value"],
                             "99")
            self.assertEqual(request("GET", "/api/invest/portfolio?account=alpha&account=beta")[0], 400)
            self.assertEqual(request("GET", "/api/invest/portfolio?account=missing")[0], 404)
            self.client.get_accounts.assert_called_once()
