import json
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

from finance_hub import Handler
from invest_client import READ_ONLY, Account, InvestClient, InvestError
from invest_history import InvestHistory
from invest_market import InvestMarket
from invest_streams import InvestStreams, requests, subscribe_reply
from invest_updates import InvestUpdater

START = datetime(2026, 6, 8, 12, tzinfo=UTC)


class UpdateStatusTests(unittest.TestCase):
    def setUp(self):
        self.now = START
        self.snapshot = Mock(return_value=19)
        self.journal = Mock()
        self.updater = InvestUpdater(self.snapshot, self.journal, clock=lambda: self.now)

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    def test_reconnect_reconciles_before_fresh(self):
        self.assertEqual(self.updater.reconcile()["state"], "fresh")
        self.assertEqual(self.updater.status()["mode"], "polling")
        self.updater.stream_ready()
        self.assertEqual(self.updater.status()["state"], "reconciling")
        self.journal.side_effect = InvestError("unavailable")
        self.assertEqual(self.updater.reconcile()["state"], "reconciling")
        self.journal.side_effect = None
        self.updater.reconcile()
        self.assertEqual(self.updater.status()["state"], "fresh")
        self.assertEqual(self.updater.status()["mode"], "stream")
        self.assertEqual(self.updater.status()["snapshotVersion"], 19)

    def test_rate_limit_delays_retry(self):
        self.snapshot.side_effect = InvestError("rate_limit")
        self.assertEqual(self.updater.reconcile()["state"], "paused")
        self.journal.assert_not_called()
        self.updater.stream_ready()
        self.advance(59)
        self.updater.reconcile()
        self.assertEqual(self.snapshot.call_count, 1)
        self.advance(1)
        self.snapshot.side_effect = None
        self.updater.reconcile()
        self.assertEqual(self.snapshot.call_count, 2)
        self.assertEqual(self.updater.status()["state"], "fresh")

    def test_market_closed_is_not_transport_error(self):
        self.updater.stream_ready()
        self.updater.reconcile()
        self.updater.market_state("closed")
        self.assertEqual(self.updater.status()["state"], "market_closed")
        self.assertIsNone(self.updater.status()["reason"])
        self.updater.stream_failure("stream_timeout")
        self.assertEqual(self.updater.status()["mode"], "polling")
        self.assertEqual(self.updater.status()["reason"], "stream_timeout")
        self.advance(300)
        self.assertEqual(self.updater.status()["state"], "stale")

    def test_rest_schedule_uses_confirmed_mode(self):
        self.updater.reconcile()
        self.advance(59)
        self.assertFalse(self.updater.due())
        self.advance(1)
        self.assertTrue(self.updater.due())
        self.updater.stream_ready()
        self.updater.reconcile()
        self.advance(299)
        self.assertFalse(self.updater.due())
        self.advance(1)
        self.assertTrue(self.updater.due())
        self.assertEqual(self.updater.status()["state"], "stale")

    def test_stale_backfill_records_observation_time_and_retries_promptly(self):
        self.updater.stream_ready()
        self.journal.side_effect = lambda *_: self.advance(480)
        result = self.updater.reconcile()
        self.assertEqual(result["state"], "stale")
        self.assertEqual(result["lastSuccessAt"], START.isoformat())
        self.assertTrue(self.updater.due())

    def test_journal_still_updates_when_snapshot_is_partial(self):
        self.snapshot.side_effect = InvestError("partial")
        self.assertNotEqual(self.updater.reconcile()["state"], "fresh")
        self.journal.assert_called_once_with(START, None)

    def test_return_from_offline_completes_archived_account_after_its_close(self):
        client, ledger = Mock(), Mock()
        client.get_accounts.return_value = [Account("demo", "demo", "ACCOUNT_TYPE_TINKOFF", "ACCOUNT_STATUS_CLOSED",
            READ_ONLY, "2026-03-01T00:00:00Z", "2026-05-15T00:00:00Z")]
        ledger.latest_window_end.return_value = "2026-05-01T00:00:00+00:00"
        ledger.merge.return_value.state = "complete"
        history = InvestHistory(ledger, Mock(), lambda: client)
        self.addCleanup(history.close)
        history.reconcile_operations(START, None)
        client.fetch_operations.assert_called_once_with("demo", "2026-04-29T00:00:00+00:00", "2026-05-15T00:00:00+00:00")

    def test_sse_starts_with_status_and_publishes_versions_without_blocking_health(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        server.invest_event_slots = threading.BoundedSemaphore(1)
        server.invest_updates = self.updater
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.updater.close)
        port = server.server_port
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as receiver:
            receiver.request("GET", "/api/invest/updates")
            event = receiver.getresponse()
            self.assertEqual(event.status, 200)
            self.assertEqual(event.headers.get_content_type(), "text/event-stream")
            self.assertTrue(event.readline().startswith(b"retry:"))
            self.assertEqual(event.readline(), b"\n")
            self.assertTrue(event.readline().startswith(b"id:"))
            self.assertEqual(json.loads(event.readline().removeprefix(b"data: "))["state"], "reconciling")
            self.assertEqual(event.readline(), b"\n")
            with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as independent:
                independent.request("GET", "/api/health")
                self.assertEqual(json.load(independent.getresponse()), {"application":"finance-hub"})
            self.updater.data_published(20)
            self.assertTrue(event.readline().startswith(b"id:"))
            self.assertEqual(json.loads(event.readline().removeprefix(b"data: "))["snapshotVersion"], 20)

    def test_subscription_ack_requires_full_scope_and_position_invalidates_snapshot(self):
        sync = Mock()
        reader = InvestStreams(lambda: None, sync, self.updater)
        ids, expected = {"demo"}, {"positions"}
        pending = {"subscriptions"}
        position = {"accountId":"demo"}
        self.assertFalse(reader._message("positions", "position", position, ids, pending, expected))
        self.assertEqual(requests("positions", ["demo"])[0]["withInitialPositions"], True)
        with self.assertRaises(InvestError):
            reader._message("positions", "subscriptions", {"accounts":[]}, ids, pending, expected)
        ack = {"accounts":[{"accountId":"demo", "subscriptionStatus":"POSITIONS_SUBSCRIPTION_STATUS_SUCCESS"}]}
        self.assertTrue(reader._message("positions", "subscriptions", ack, ids, pending, expected))
        self.assertFalse(pending)
        self.assertEqual(self.updater.status()["mode"], "stream")
        self.assertTrue(reader._message("positions", "position", position, ids, pending, expected))
        sync.request_refresh.assert_called_once_with(again=True)

    def test_market_status_and_quotes_are_scoped_to_subscribed_instruments(self):
        sync = Mock()
        reader = InvestStreams(lambda: None, sync, self.updater)
        payload = {"infoSubscriptions":[{"instrumentUid":"asset", "subscriptionStatus":"SUBSCRIPTION_STATUS_SUCCESS"}]}
        self.assertEqual(subscribe_reply("market", "subscribeInfoResponse", payload), {"asset"})
        self.assertFalse(reader._message("market", "lastPrice", {"instrumentUid":"other"}, {"asset"}, set(), {"market"}))
        quote = {"instrumentUid":"asset", "time":START.isoformat(), "price":{"units":"120"}}
        self.assertTrue(reader._message("market", "lastPrice", quote, {"asset"}, set(), {"market"}))
        self.assertEqual(reader.quote("asset")["value"], "120")
        self.assertIsNone(reader.quote("other"))

    def test_delayed_portfolio_frames_invalidate_without_publishing_their_values(self):
        sync = Mock()
        reader = InvestStreams(lambda: None, sync, self.updater)
        for price in (155, 150):
            message = {"accountId":"demo", "totalAmountPortfolio":{"units":str(price), "currency":"rub"}}
            self.assertTrue(reader._message("portfolio", "portfolio", message, {"demo"}, set(), {"portfolio"}))
        self.assertEqual(sync.request_refresh.call_count, 2)
        sync.publish_stream_portfolio.assert_not_called()

    def test_active_pause_is_checked_at_the_http_boundary(self):
        opener = Mock()
        client = InvestClient("synthetic", opener=opener, paused=self.updater.broker_paused)
        self.updater.rate_limited()
        with self.assertRaises(InvestError) as result:
            client.get_accounts()
        self.assertEqual(result.exception.code, "broker_pause_active")
        opener.open.assert_not_called()

    def test_report_429_honors_bank_retry_after_even_when_report_stores_the_error(self):
        opener = Mock()
        opener.open.side_effect = HTTPError("https://example.invalid", 429, "", {"Retry-After":"120"}, BytesIO(b"{}"))
        client = InvestClient("synthetic", opener=opener, paused=self.updater.broker_paused, on_rate_limit=self.updater.rate_limited)
        with tempfile.TemporaryDirectory() as temp:
            market = InvestMarket(Path(temp) / "test.sqlite3")
            result = market.refresh_report(client, "demo", "2026-06-01T00:00:00Z", "2026-06-07T00:00:00Z")
        self.assertEqual(result["reason"], "rate_limit")
        self.advance(119)
        self.assertTrue(self.updater.broker_paused())
        self.advance(1)
        self.assertFalse(self.updater.broker_paused())
