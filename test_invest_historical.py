import json
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from finance_hub import Handler
from invest_client import InvestClient
from invest_historical import InvestHistorical
from invest_history import InvestHistory
from invest_ledger import InvestLedger
from invest_market import InvestMarket
from invest_references import InvestReferences
from invest_store import InvestStore
from test_invest_ledger import operation

START = "2026-06-01T00:00:00Z"
END = "2026-06-08T23:59:59Z"
ARCHIVE_END = "2026-06-04T16:00:00Z"


class HistoricalEndpointsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Path(directory.name) / "finance.sqlite3"
        self.ledger = InvestLedger(database)
        self.market = InvestMarket(database)
        self.references = InvestReferences(database)
        self.analytics = InvestHistorical(self.ledger, self.market, self.references)
        self.add_account = InvestStore(database).publish
        self.client = InvestClient("synthetic", opener=Mock())
        self.add_account({"accounts": [
            {"id":"archive", "name":"Archive", "type":"ACCOUNT_TYPE_TINKOFF", "status":"ACCOUNT_STATUS_CLOSED",
             "openedAt":START, "closedAt":ARCHIVE_END},
            {"id":"active", "name":"Active", "type":"ACCOUNT_TYPE_TINKOFF", "status":"ACCOUNT_STATUS_OPEN",
             "openedAt":START},
        ]})

    def add_operations(self, account, end, rows):
        self.client._post = Mock(return_value={"items":[row | {"brokerAccountId":account} for row in rows]})
        outcome = self.ledger.merge(account, self.client.fetch_operations(account, START, end))
        self.assertEqual(outcome.state, "complete")

    def quote(self, day, close):
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO invest_candle VALUES (?,?,?)", ("asset", day + "T09:00:00.000000Z",
                       json.dumps({"close":close, "currency":"RUB", "unit":"money"})))

    def seed_transfer(self):
        self.add_operations("archive", ARCHIVE_END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="102", timestamp="2026-06-01T10:00:00Z"),
            operation("buy", commission="-2", timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("fee", kind="OPERATION_TYPE_BROKER_FEE", payment="-2", parent="buy", timestamp="2026-06-01T10:01:01Z"),
            operation("transfer-out", kind="OPERATION_TYPE_OUTPUT_SECURITIES", payment="0",
                      parent="transfer-pair", timestamp=ARCHIVE_END) | {"quantityDone":"1"},
        ])
        self.add_operations("active", END, [
            operation("transfer-in", kind="OPERATION_TYPE_INPUT_SECURITIES", payment="0",
                      parent="transfer-pair", timestamp="2026-06-04T16:01:00Z") | {"quantityDone":"1"},
            operation("sell", kind="OPERATION_TYPE_SELL", payment="150", commission="-3",
                      timestamp="2026-06-05T10:00:00Z") | {"quantityDone":"1"},
            operation("coupon", kind="OPERATION_TYPE_COUPON", payment="5", timestamp="2026-06-05T10:01:00Z"),
        ])
        for day in ("2026-06-02", "2026-06-03", "2026-06-04"):
            self.quote(day, "110")

    def test_transfer_keeps_cost_of_archived_lot_and_only_view_has_unknown_flow(self):
        self.seed_transfer()
        result = self.analytics.read(None, "2026-06-02", "2026-06-05")
        self.assertEqual([row["value"] for row in result["series"]["points"]], ["110", "110", "110", "152"])
        self.assertEqual(result["returns"]["profit"], "42")
        self.assertEqual(result["realized"], [{"account":"active", "instrument":"asset", "date":"2026-06-05", "value":"45"}])
        detail = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual(detail["returns"]["profitReason"], "unverified_flow")
        self.assertEqual(detail["payouts"]["regularTotals"], {"RUB":"5"})

    def test_http_reads_cached_analytics_and_limits_period(self):
        self.seed_transfer()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        factory = Mock(return_value=None)
        server.invest_history = InvestHistory(self.ledger, self.market, factory, analytics=self.analytics)
        self.addCleanup(server.invest_history.close)
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as connection:
            params = "?account=active&from=2026-06-02&to=2026-06-05"
            for path in ("analytics", "payouts"):
                connection.request("GET", "/api/invest/" + path + params)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response)["refresh"], {"state":"idle"})
            connection.request("GET", "/api/invest/analytics?from=2020-01-01&to=2026-06-02")
            response = connection.getresponse()
            self.assertEqual(response.status, 400)
            self.assertEqual(json.load(response)["error"], "invalid_analytics_period")
        factory.assert_not_called()
