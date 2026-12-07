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
from invest_historical import InvestHistorical, benchmark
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

    def add_operations(self, account, end, rows, *, start=START):
        self.client._post = Mock(return_value={"items":[row | {"brokerAccountId":account} for row in rows]})
        outcome = self.ledger.merge(account, self.client.fetch_operations(account, start, end))
        self.assertEqual(outcome.state, "complete")

    def quote(self, day, close):
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO invest_candle VALUES (?,?,?)", ("asset", day + "T09:00:00.000000Z",
                       json.dumps({"close":close, "currency":"RUB", "unit":"money"})))

    def test_workspace_can_report_returns_without_one_unpriced_unchanged_position(self):
        self.add_operations("active", END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="1000", timestamp="2026-06-01T10:00:00Z"),
            operation("buy", timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("contribution", kind="OPERATION_TYPE_INPUT", payment="100", timestamp="2026-06-03T10:00:00Z")
            | {"instrumentUid":""},
            operation("income", kind="OPERATION_TYPE_COUPON", payment="15", timestamp="2026-06-03T10:01:00Z")
            | {"instrumentUid":"other", "figi":"other-figi"},
        ])
        scoped = self.analytics.read("active", "2026-06-02", "2026-06-05", workspace=True)
        self.assertIsNone(scoped["returns"]["profit"])
        reduced = scoped["returnsWithoutPositions"]
        self.assertEqual([row["instrument"] for row in reduced["positions"]], ["asset"])
        self.assertEqual(reduced["positions"][0]["missingDates"], ["2026-06-01", "2026-06-05"])
        self.assertEqual(reduced["profit"], "15")
        self.assertIsNotNone(reduced["xirr"]["value"])
        self.assertEqual(scoped["flows"], [{"date":"2026-06-03", "amount":"100"}])
        self.assertEqual(scoped["series"]["points"][-1]["unpriced"], {"asset":"missing_quote"})

    def test_workspace_does_not_exclude_a_position_with_activity_in_the_period(self):
        self.add_operations("active", END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="1000", timestamp="2026-06-01T10:00:00Z"),
            operation("buy", timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("income", kind="OPERATION_TYPE_DIVIDEND", payment="15", timestamp="2026-06-03T10:01:00Z"),
        ])
        scoped = self.analytics.read("active", "2026-06-02", "2026-06-05", workspace=True)
        reduced = scoped["returnsWithoutPositions"]
        self.assertIsNone(reduced["profit"])
        self.assertEqual(reduced["reason"], "unpriced_position_activity")

    def test_workspace_excludes_multiple_positions_from_both_endpoints(self):
        self.add_operations("active", END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="1000", timestamp="2026-06-01T10:00:00Z"),
            operation("buy", timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("buy-other", timestamp="2026-06-01T10:02:00Z")
            | {"quantityDone":"1", "instrumentUid":"other", "name":"Legacy security", "ticker":"LEGACY"},
        ])
        # The first asset has a price only at the end, while the second has no price at either endpoint.
        self.quote("2026-06-05", "150")
        scoped = self.analytics.read("active", "2026-06-02", "2026-06-05", workspace=True)
        reduced = scoped["returnsWithoutPositions"]
        self.assertEqual([row["missingDates"] for row in reduced["positions"]],
                         [["2026-06-01"], ["2026-06-01", "2026-06-05"]])
        self.assertEqual(reduced["positions"][1]["name"], "Legacy security")
        self.assertEqual(reduced["positions"][1]["ticker"], "LEGACY")
        self.assertEqual(reduced["profit"], "0")
        self.assertIsNone(scoped["returns"]["profit"])
        self.assertEqual(scoped["series"]["points"][-1]["positions"]["asset"], "150")

    def seed_transfer(self, *, same_time=False):
        existing = [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="102", timestamp="2026-06-01T10:00:00Z"),
            operation("buy", commission="-2", timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("fee", kind="OPERATION_TYPE_BROKER_FEE", payment="-2", parent="buy", timestamp="2026-06-01T10:01:01Z"),
            operation("transfer-out", kind="OPERATION_TYPE_OUTPUT_SECURITIES", payment="0",
                      parent="transfer-pair", timestamp=ARCHIVE_END) | {"quantityDone":"1"},
        ]
        receiving = [
            operation("transfer-in", kind="OPERATION_TYPE_INPUT_SECURITIES", payment="0",
                      parent="transfer-pair", timestamp=ARCHIVE_END if same_time else "2026-06-04T16:01:00Z") | {"quantityDone":"1"},
            operation("sell", kind="OPERATION_TYPE_SELL", payment="150", commission="-3",
                      timestamp="2026-06-05T10:00:00Z") | {"quantityDone":"1"},
            operation("coupon", kind="OPERATION_TYPE_COUPON", payment="5", timestamp="2026-06-05T10:01:00Z"),
        ]
        if same_time:
            self.add_operations("active", END, receiving)
            self.add_operations("archive", ARCHIVE_END, existing)
        else:
            self.add_operations("archive", ARCHIVE_END, existing)
            self.add_operations("active", END, receiving)
        for day in ("2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"):
            self.quote(day, "110")

    def test_transfer_keeps_cost_of_archived_lot_and_values_single_account_flow(self):
        self.seed_transfer()
        result = self.analytics.read(None, "2026-06-02", "2026-06-05")
        self.assertEqual([row["value"] for row in result["series"]["points"]], ["110", "110", "110", "152"])
        self.assertEqual(result["returns"]["profit"], "42")
        self.assertEqual(result["realized"], [{"account":"active", "instrument":"asset", "date":"2026-06-05", "value":"45"}])
        detail = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual(detail["returns"]["profit"], "42")
        self.assertEqual(detail["flows"], [{"date":"2026-06-04", "amount":"110"}])
        self.assertEqual(detail["payouts"]["regularTotals"], {"RUB":"5"})

    def test_simultaneous_transfer_processes_sender_before_earlier_imported_recipient(self):
        self.seed_transfer(same_time=True)
        result = self.analytics.read(None, "2026-06-02", "2026-06-05")
        self.assertEqual(result["returns"]["profit"], "42")
        self.assertEqual([row["value"] for row in result["realized"]], ["45"])
        self.assertEqual(result["incompleteBasis"], [])

    def test_iis_transfer_pairs_by_broker_book_value_without_moving_cash(self):
        self.add_account({"accounts":[{"id":"archive","type":"ACCOUNT_TYPE_TINKOFF_IIS","status":"ACCOUNT_STATUS_CLOSED",
            "openedAt":START,"closedAt":ARCHIVE_END},{"id":"active","type":"ACCOUNT_TYPE_TINKOFF",
            "status":"ACCOUNT_STATUS_OPEN","openedAt":START}]})
        self.add_operations("archive", ARCHIVE_END, [
            operation("cash",kind="OPERATION_TYPE_INPUT",payment="100",timestamp="2026-06-01T10:00:00Z"),
            operation("buy",timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("iis-out",kind="OPERATION_TYPE_TRANS_IIS_BS",payment="-120",timestamp=ARCHIVE_END) | {"quantityDone":"1"},
        ])
        self.add_operations("active", END, [
            operation("iis-in",kind="OPERATION_TYPE_TRANS_IIS_BS",payment="120",timestamp=ARCHIVE_END) | {"quantityDone":"1"},
            operation("sale",kind="OPERATION_TYPE_SELL",payment="150",timestamp="2026-06-05T10:00:00Z") | {"quantityDone":"1"},
        ])
        for day in ("2026-06-01","2026-06-02","2026-06-03","2026-06-04"):
            self.quote(day,"110")
        combined=self.analytics.read(None,"2026-06-02","2026-06-05")
        self.assertEqual(combined["series"]["points"][-1]["value"],"150")
        self.assertEqual(combined["flows"],[])
        self.assertEqual(combined["realized"][0]["value"],"50")
        scoped=self.analytics.read("active","2026-06-02","2026-06-04",workspace=True)
        self.assertIsNone(scoped["assetGrowth"][0]["value"])

    def test_unmatched_iis_transfer_in_closed_account_is_not_a_loss(self):
        self.add_account({"accounts":[{"id":"archive","type":"ACCOUNT_TYPE_TINKOFF_IIS","status":"ACCOUNT_STATUS_CLOSED",
            "openedAt":START,"closedAt":ARCHIVE_END},{"id":"active","type":"ACCOUNT_TYPE_TINKOFF",
            "status":"ACCOUNT_STATUS_OPEN","openedAt":START}]})
        self.add_operations("archive", ARCHIVE_END, [
            operation("cash",kind="OPERATION_TYPE_INPUT",payment="100",timestamp="2026-06-01T10:00:00Z"),
            operation("buy",timestamp="2026-06-01T10:01:00Z") | {"quantityDone":"1"},
            operation("iis-out",kind="OPERATION_TYPE_TRANS_IIS_BS",payment="-100",timestamp=ARCHIVE_END) | {"quantityDone":"1"},
        ])
        self.add_operations("active", END, [
            operation("other-cash",kind="OPERATION_TYPE_INPUT",payment="100",timestamp="2026-06-01T10:00:00Z"),
        ])
        for day in ("2026-06-01","2026-06-02","2026-06-03"):
            self.quote(day,"100")
        result=self.analytics.read(None,"2026-06-02","2026-06-05",workspace=True)
        self.assertEqual(result["series"]["opening"]["value"],"200")
        self.assertEqual(result["series"]["points"][-1]["value"],"100")
        self.assertIsNone(result["returns"]["profit"])
        self.assertEqual(result["returns"]["xirr"]["reason"],"unverified_flow")
        self.assertIsNone(result["growth"]["profit"][-1]["value"])
        self.assertIsNone(result["growth"]["monthly"][-1]["value"])
        self.assertIsNone(result["assetGrowth"][0]["value"])

    def test_currency_trade_books_two_cash_legs_and_fee_once(self):
        self.add_operations("active", END, [
            operation("input",kind="OPERATION_TYPE_INPUT",payment="1000",timestamp="2026-06-01T10:00:00Z"),
            operation("fx",payment="-900",commission="-2",timestamp="2026-06-02T10:00:00Z")
                | {"instrumentType":"currency","quantityDone":"10"},
            operation("fee",kind="OPERATION_TYPE_BROKER_FEE",payment="-2",parent="fx",timestamp="2026-06-02T10:00:01Z"),
        ])
        first,last="2026-06-01","2026-06-03"
        self.references.store("fx","USD",first,last,{first:{"value":"90","nominal":"1"}})
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO invest_instrument VALUES (?,?)",("asset",json.dumps({"kind":"currency","currency":"RUB","isoCurrencyName":"USD"})))
        result=self.analytics.read("active","2026-06-02",last,workspace=True)
        self.assertEqual(result["series"]["points"][-1]["value"],"998")
        self.assertEqual(result["assetGrowth"],[])

    def test_benchmark_reports_missing_portfolio_separately_from_index(self):
        day="2026-06-02"
        self.assertEqual(benchmark({"points":[{"date":day,"value":None}]},[],{day:{"value":"1000"}})["reason"],
                         "benchmark_portfolio_unavailable")

    def test_calendar_coverage_requires_actual_days_even_with_an_old_marker(self):
        first,last="2026-06-01","2026-06-02"
        self.references.store("calendar","MOEX_STOCK",first,last,{first:{"open":True}})
        self.assertFalse(self.references.covers("calendar","MOEX_STOCK",first,last))
        self.references._json=Mock(side_effect=[{"off_days":{"columns":["tradedate","is_traded"],"data":[[first,1]]}},
                                                  {"off_days":{"columns":["tradedate","is_traded"],"data":[[last,0]]}}])
        self.references.refresh_calendar(first,last)
        self.assertTrue(self.references.covers("calendar","MOEX_STOCK",first,last))
        self.assertEqual(self.references._json.call_args.args[1]["start"],1)

    def test_moex_equity_closes_require_same_public_instrument_board_and_currency(self):
        def table(columns,rows):
            return {"columns":columns,"data":rows}
        info={"ticker":"FUND","classCode":"TQTF","isin":"RUTEST000001","currency":"RUB"}
        first,last="2026-06-01","2026-06-02"
        descriptor={"description":table(["name","value"],[["ISIN","RUTEST000001"]]),
                    "boards":table(["boardid","currencyid"],[["TQTF","SUR"]])}
        history={"history":table(["BOARDID","SECID","TRADEDATE","CLOSE"],[["TQTF","FUND",first,24.5]]),
                 "history.cursor":table(["INDEX","PAGESIZE","TOTAL"],[[0,100,1]])}
        self.references._json=Mock(side_effect=[descriptor,history])
        closes=self.references.equity_closes(info,first,last)
        self.assertEqual(closes[first]["close"],"24.5")
        self.references._json=Mock(return_value=descriptor)
        self.assertEqual(self.references.equity_closes(info|{"isin":"OTHER"},first,last),{})
        descriptor["boards"]=table(["boardid","currencyid","is_primary","is_traded"],
                                   [["TQTF","RUB",0,0],["TQBR","RUB",1,1]])
        history["history"]["data"][0][0]="TQBR"
        self.references._json=Mock(side_effect=[descriptor,history])
        self.assertEqual(self.references.equity_closes(info,first,last)[first]["close"],"24.5")
        self.assertIn("/boards/TQBR/",self.references._json.call_args.args[0])

    def test_first_selected_day_includes_activity_since_previous_close(self):
        self.add_operations("active", END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="1200", timestamp="2026-06-02T09:00:00Z"),
            operation("buy", payment="-900", timestamp="2026-06-02T10:01:00Z") | {"quantityDone":"10"},
        ])
        self.quote("2026-06-02", "100")
        self.quote("2026-06-03", "100")
        result = self.analytics.read("active", "2026-06-02", "2026-06-03")
        self.assertEqual(result["returns"]["profit"], "100")
        self.assertEqual(result["flows"], [{"date":"2026-06-02", "amount":"1200"}])

    def test_outgoing_security_uses_known_basis_without_recipient_account(self):
        self.add_operations("active", END, [
            operation("first", payment="-100", timestamp="2026-06-02T10:01:00Z") | {"quantityDone":"1"},
            operation("second", payment="-120", timestamp="2026-06-02T10:02:00Z") | {"quantityDone":"1"},
            operation("move", kind="OPERATION_TYPE_OUTPUT_SECURITIES", payment="0",
                      timestamp="2026-06-03T10:00:00Z") | {"quantityDone":"1"},
            operation("sell", kind="OPERATION_TYPE_SELL", payment="150", timestamp="2026-06-04T10:00:00Z") | {"quantityDone":"1"},
        ])
        self.quote("2026-06-02", "120")
        self.quote("2026-06-03", "125")
        result = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual(result["flows"], [{"date":"2026-06-03", "amount":"-120"}])
        self.assertEqual([row["value"] for row in result["realized"]], ["30"])
        self.assertEqual(result["incompleteBasis"], [])

    def test_linked_cash_transfer_is_internal_only_for_combined_scope(self):
        self.add_operations("archive", ARCHIVE_END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="120", timestamp="2026-06-01T10:00:00Z"),
            operation("sent", kind="OPERATION_TYPE_OUTPUT", payment="-120", parent="paired-cash", timestamp="2026-06-02T10:00:00Z"),
        ])
        self.add_operations("active", END, [
            operation("received", kind="OPERATION_TYPE_INPUT", payment="120", parent="paired-cash", timestamp="2026-06-03T10:00:00Z"),
        ])
        combined = self.analytics.read(None, "2026-06-02", "2026-06-05")
        self.assertEqual(combined["flows"], [])
        self.assertEqual(combined["series"]["points"][0]["reason"], "cash_in_transit")
        self.assertEqual(combined["series"]["points"][-1]["value"], "120")
        shorter = self.analytics.read(None, "2026-06-02", "2026-06-02")
        self.assertEqual(shorter["series"]["points"][0], combined["series"]["points"][0])
        single = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual(single["flows"], [{"date":"2026-06-03", "amount":"120"}])

    def test_fifo_includes_separate_linked_fee(self):
        self.add_operations("active", END, [
            operation("buy", timestamp="2026-06-02T10:01:00Z") | {"quantityDone":"1"},
            operation("sell", kind="OPERATION_TYPE_SELL", payment="150", timestamp="2026-06-03T10:00:00Z") | {"quantityDone":"1"},
            operation("fee", kind="OPERATION_TYPE_BROKER_FEE", payment="-2", parent="sell", timestamp="2026-06-03T10:01:00Z"),
        ])
        result = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual([row["value"] for row in result["realized"]], ["48"])
        shorter = self.analytics.read("active", "2026-06-02", "2026-06-03")
        self.assertEqual(shorter["realized"], result["realized"])

    def test_duplicate_fee_later_than_trade_does_not_depend_on_period_end(self):
        self.add_operations("active", END, [
            operation("cash", kind="OPERATION_TYPE_INPUT", payment="102", timestamp="2026-06-01T09:00:00Z"),
            operation("buy", commission="-2", timestamp="2026-06-02T10:01:00Z") | {"quantityDone":"1"},
            operation("fee", kind="OPERATION_TYPE_BROKER_FEE", payment="-2", parent="buy", timestamp="2026-06-03T10:01:00Z"),
        ])
        self.quote("2026-06-02", "100")
        self.quote("2026-06-03", "100")
        short = self.analytics.read("active", "2026-06-02", "2026-06-02")["series"]["points"]
        long = self.analytics.read("active", "2026-06-02", "2026-06-03")["series"]["points"]
        self.assertEqual(short[0], long[0])
        self.assertEqual([point["value"] for point in long], ["100", "100"])

    def test_partial_redemption_reduces_fifo_cost(self):
        self.add_operations("active", END, [
            operation("buy", payment="-1000", timestamp="2026-06-02T10:01:00Z") | {"quantityDone":"1"},
            operation("repay", kind="OPERATION_TYPE_BOND_REPAYMENT", payment="250", timestamp="2026-06-03T10:00:00Z"),
            operation("sell", kind="OPERATION_TYPE_SELL", payment="750", timestamp="2026-06-04T10:00:00Z") | {"quantityDone":"1"},
        ])
        result = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual([row["value"] for row in result["realized"]], ["0"])

    def test_incomplete_history_blocks_confirmation_of_fifo(self):
        self.add_operations("active", END, [
            operation("buy", timestamp="2026-06-02T10:01:00Z") | {"quantityDone":"1"},
            operation("sell", kind="OPERATION_TYPE_SELL", payment="150", timestamp="2026-06-03T10:00:00Z") | {"quantityDone":"1"},
        ], start="2026-06-02T00:00:00Z")
        result = self.analytics.read("active", "2026-06-02", "2026-06-05")
        self.assertEqual(result["realized"], [])
        self.assertEqual(result["incompleteBasis"], [("active", "asset")])

    def test_benchmark_keeps_points_before_unconfirmed_flow(self):
        days = ["2026-06-02", "2026-06-03", "2026-06-04", "2026-06-05"]
        series = {"points":[{"date":day, "value":"100"} for day in days]}
        indices = {day:{"value":"1000"} for day in days}
        result = benchmark(series, [{"date":days[2], "amount":None}], indices)
        self.assertEqual([row["value"] for row in result["points"]], ["100", "100", None, None])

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
