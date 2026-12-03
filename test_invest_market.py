import sqlite3
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

from invest_client import InvestClient, InvestError
from invest_market import InvestMarket

START = "2026-06-01T00:00:00Z"
END = "2026-06-30T23:59:59Z"


class InvestmentMarketTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.market = InvestMarket(Path(directory.name) / "market.sqlite3")
        self.client = InvestClient("synthetic", opener=Mock())

    def test_generic_grpc_code_with_documented_pending_message_is_retryable(self):
        body = b'{"code":3,"message":"Task not completed yet, please try again later"}'
        self.client.opener.open.side_effect = HTTPError("https://example.invalid", 400, "", {}, BytesIO(body))
        with self.assertRaises(InvestError) as result:
            self.client.read_report("synthetic")
        self.assertEqual(result.exception.code, "report_pending")

    def test_closed_candles_and_dated_events_are_saved_with_units(self):
        self.client._post = Mock(side_effect=[
            {"instrument":{"uid":"asset", "ticker":"DEMO", "name":"Synthetic", "instrumentType":"bond",
                           "currency":"rub", "nominal":{"units":"1000", "currency":"rub"}}},
            {"priceCurrency":"rub","candles":[
                {"time":"2026-06-10T00:00:00Z","close":{"units":"102","nano":100000000},"isComplete":True},
                {"time":"2026-06-11T00:00:00Z","close":{"units":"103"},"isComplete":False},
            ]},
            {"events":[{"couponDate":"2026-06-16T00:00:00Z","payOneBond":{"units":"50","currency":"rub"}}]},
        ])
        result = self.market.refresh(self.client, "asset", START, END)
        self.assertEqual(result["instrument"]["id"], "asset")
        self.assertEqual(result["candles"][0]["close"], "102.1")
        self.assertEqual(result["candles"][0]["unit"], "points")
        self.assertEqual(len(result["candles"]), 1)
        self.assertEqual(result["events"][0]["amount"]["value"], "50")
        self.assertEqual(self.market.get_market_data("asset", START, END), result)

    def test_report_keeps_task_when_bank_is_pending_and_verifies_pages(self):
        self.client._post = Mock(side_effect=[
            {"generateBrokerReportResponse":{"taskId":"synthetic-task"}},
            InvestError("report_pending"),
            {"getBrokerReportResponse":{"taskId":"synthetic-task","page":0,"pagesCount":2,"itemsCount":2,
                                        "brokerReport":[{"tradeId":"first"}]}},
            {"getBrokerReportResponse":{"taskId":"synthetic-task","page":1,"pagesCount":2,"itemsCount":2,
                                        "brokerReport":[{"tradeId":"second"}]}},
        ])
        first = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual(first["state"], "pending")
        second = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual(second["state"], "ready")
        self.assertEqual([request.args[1].keys() for request in self.client._post.call_args_list],
                         [{"generateBrokerReportRequest"}, {"getBrokerReportRequest"},
                          {"getBrokerReportRequest"}, {"getBrokerReportRequest"}])
        self.assertEqual([row["tradeId"] for row in second["rows"]], ["first", "second"])

    def test_report_rejects_repeated_response_page(self):
        page = {"getBrokerReportResponse":{"page":1,"pagesCount":2,"itemsCount":2,
                                           "brokerReport":[{"tradeId":"first"}]}}
        self.client._post = Mock(side_effect=[{"generateBrokerReportResponse":{"taskId":"task"}}, page, page])
        result = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual(result["state"], "error")
        self.assertEqual(result["reason"], "report_page_mismatch")
        self.assertEqual(result["rows"], [])

    def test_explicit_second_report_can_observe_new_rows(self):
        def response(task, trade):
            return [{"generateBrokerReportResponse":{"taskId":task}},
                    {"getBrokerReportResponse":{"taskId":task,"page":1,"pagesCount":1,"itemsCount":1,
                                                "brokerReport":[{"tradeId":trade}]}}]

        self.client._post = Mock(side_effect=response("older", "first") + response("newer", "second"))
        first = self.market.refresh_report(self.client, "demo", START, END)
        second = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual(first["rows"], [{"tradeId":"first"}])
        self.assertEqual(second["rows"], [{"tradeId":"second"}])
        self.assertEqual(self.client._post.call_count, 4)

    def test_report_failure_keeps_last_ready_rows_and_expired_task_can_restart(self):
        self.client.generate_report = Mock(side_effect=["initial", "expired", "replacement"])
        row = [{"tradeId":"verified-row"}]
        self.client.read_report = Mock(side_effect=[row, InvestError("report_pending"),
            InvestError("report_task_missing"), [{"tradeId":"newly-verified"}]])
        self.assertEqual(self.market.refresh_report(self.client, "demo", START, END)["state"], "ready")
        pending = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual((pending["state"], pending["rows"]), ("pending", row))
        missing = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual((missing["taskId"], missing["rows"]), (None, row))
        recovered = self.market.refresh_report(self.client, "demo", START, END)
        self.assertEqual(recovered["rows"], [{"tradeId":"newly-verified"}])

    def test_dividend_is_indexed_by_payment_date_but_refreshed_by_record_date(self):
        self.client.get_instrument = Mock(return_value={"id":"asset","kind":"share"})
        self.client.get_daily_candles = Mock(return_value=[])
        self.client._post = Mock(return_value={"dividends":[{"recordDate":"2026-06-30T00:00:00Z",
            "paymentDate":"2026-07-10T00:00:00Z", "dividendType":"Cancelled",
            "dividendNet":{"units":"15","currency":"rub"}}]})
        july = "2026-07-01T00:00:00Z", "2026-07-31T23:59:59Z"
        june_result = self.market.refresh(self.client, "asset", START, END)
        self.assertEqual(june_result["events"], [])
        self.assertEqual(len(self.market.get_market_data("asset", *july)["events"]), 1)
        july_result = self.market.refresh(self.client, "asset", *july)
        self.assertEqual(len(july_result["events"]), 1)
        self.assertEqual(july_result["events"][0]["amount"]["value"], "15")
        self.assertEqual(july_result["events"][0]["status"], "canceled")
        self.assertLess(self.client._post.call_args.args[1]["from"], july[0])

    def test_refreshed_event_replaces_legacy_payment_dated_cache(self):
        database = self.market.database.with_name("legacy.sqlite3")
        with sqlite3.connect(database) as db:
            db.execute("""CREATE TABLE invest_issuer_event (uid TEXT, occurred TEXT, payload TEXT,
                PRIMARY KEY(uid,occurred,payload))""")
            db.execute("INSERT INTO invest_issuer_event VALUES (?,?,?)", (
                "asset","2026-07-10T00:00:00.000000+00:00",
                '{"time":"2026-07-10T00:00:00+00:00","kind":"dividend","amount":{"value":"12","currency":"RUB"}}',
            ))
        db.close()
        market = InvestMarket(database)
        self.client.get_instrument = Mock(return_value={"id":"asset","kind":"share"})
        self.client.get_daily_candles = Mock(return_value=[])
        self.client._post = Mock(return_value={"dividends":[]})
        market.refresh(self.client, "asset","2026-09-01T00:00:00Z","2026-09-30T23:59:59Z")
        old = market.get_market_data("asset","2026-07-01T00:00:00Z","2026-07-31T23:59:59Z")["events"]
        self.assertEqual(len(old), 1)
        self.client._post = Mock(return_value={"dividends":[
            {"recordDate":"2026-06-30T00:00:00Z","paymentDate":"2026-07-10T00:00:00Z","dividendType":"Cancelled"},
            {"paymentDate":"2026-07-10T00:00:00Z","dividendNet":{"units":"12","currency":"rub"}},
        ]})
        market.refresh(self.client, "asset", START, END)
        events = market.get_market_data("asset","2026-07-01T00:00:00Z","2026-07-31T23:59:59Z")["events"]
        self.assertEqual([event["status"] for event in events], ["canceled"])
