import json
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from invest_client import InvestError
from invest_home import InvestHome, allocation_metrics, local_date_time
from invest_ledger import InvestLedger
from invest_market import InvestMarket
from invest_store import InvestStore


class InvestHomeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        database = Path(folder.name) / "sample.sqlite3"
        self.ledger = InvestLedger(database)
        self.market = InvestMarket(database)
        self.store = InvestStore(database)
        accounts = [{"id":key, "type":"ACCOUNT_TYPE_TINKOFF", "status":"ACCOUNT_STATUS_OPEN",
                     "openedAt":"2026-10-01T00:00:00+03:00"} for key in ("alpha", "beta")]
        self.store.publish({"accounts":accounts, "details":{
            key:{"state":"ready","positions":[{"instrumentUid":"demo","quantity":quantity}]}
            for key,quantity in (("alpha","2"),("beta","3"))}, "state":"ready","asOf":"2026-12-04T15:00:00+00:00"}, complete=True)
        self.today = date(2026,12,5)

    def test_posted_activity_groups_moscow_months_and_checks_coverage_per_scope(self):
        operation_type = "OPERATION_TYPE_DIVIDEND"
        stamp = "2026-10-31T22:30:00.000000+00:00"
        executed = "OPERATION_STATE_EXECUTED"
        payload = {"type":operation_type,"state":executed,"date":stamp,"instrumentUid":"demo",
                   "payment":{"value":"125.10","currency":"RUB"}}
        with closing(self.ledger.connect()) as db, db:
            db.execute("""INSERT INTO invest_operation(account,occurred,instrument,kind,state,fingerprint,source_id,payload)
                VALUES (?,?,?,?,?,?,?,?)""", ("alpha",stamp,"demo",operation_type,executed,"one","id",json.dumps(payload)))
            db.execute("INSERT INTO invest_operation_coverage VALUES (?,?,?)",
                       ("alpha","2026-11-01T00:00:00+03:00","2026-12-01T00:00:00+03:00"))
            db.execute("UPDATE invest_operation_coverage SET start='2026-10-31T21:00:00.000000+00:00',end='2026-11-30T21:00:00.000000+00:00'")
        local = InvestHome(self.ledger).activity("alpha",self.today)
        combined = InvestHome(self.ledger).activity(None,self.today)
        one = next(row for row in local["months"] if row["month"]=="2026-11")
        all_ = next(row for row in combined["months"] if row["month"]=="2026-11")
        self.assertEqual(one["totals"], {"dividend":{"RUB":"125.1"}})
        self.assertEqual((one["coverage"],all_["coverage"]),("complete","partial"))
        self.assertEqual(local["posted"][0]["date"],"2026-11-01")

    def test_future_estimates_use_same_scope_and_preserve_amount_per_unit(self):
        stamp = "2026-12-20T00:00:00.000000+00:00"
        entry = {"time":stamp,"sourceTime":stamp,"kind":"coupon","status":"announced",
                 "amount":{"value":"14.1","currency":"RUB"}}
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO invest_instrument VALUES (?,?)",("demo",json.dumps({"ticker":"DEMO"})))
            db.execute("INSERT INTO invest_issuer_event(uid,occurred,source_time,payload) VALUES (?,?,?,?)",
                       ("demo",stamp,stamp,json.dumps(entry)))
        all_, one = (InvestHome(self.ledger).activity(scope,self.today) for scope in (None,"alpha"))
        self.assertEqual(all_["upcoming"][0]["amount"]["value"],"14.1")
        self.assertEqual(all_["upcoming"][0]["snapshotEstimate"],{"value":"70.5","currency":"RUB"})
        self.assertEqual(one["upcoming"][0]["snapshotEstimate"]["value"],"28.2")

    def test_no_ruble_receipts_can_be_a_verified_zero(self):
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO invest_operation_coverage VALUES (?,?,?)",
                       ("alpha",local_date_time(date(2026,10,1)),local_date_time(self.today)))
        result = InvestHome(self.ledger).activity("alpha",self.today)
        self.assertEqual(result["receivedYtd"], {"value":"0","complete":True,"active":True})
        stamp = local_date_time(date(2026,11,5))
        kind, state = "OPERATION_TYPE_COUPON", "OPERATION_STATE_EXECUTED"
        payload = json.dumps({"type":kind,"state":state,"date":stamp,"payment":None})
        with closing(self.ledger.connect()) as db, db:
            db.execute("""INSERT INTO invest_operation(account,occurred,instrument,kind,state,fingerprint,source_id,payload)
                VALUES (?,?,?,?,?,?,?,?)""", ("alpha",stamp,"demo",kind,state,"two","id",payload))
        result = InvestHome(self.ledger).activity("alpha",self.today)
        november = next(row for row in result["months"] if row["month"] == "2026-11")
        self.assertEqual(november["unknownKinds"], ["coupon"])
        self.assertEqual(result["receivedYtd"], {"value":None,"complete":False,"active":True})

    def test_issuer_refresh_reuses_fresh_results_and_retains_events_after_failure(self):
        stamp = local_date_time(date(2026,12,20))
        start, end = local_date_time(self.today), local_date_time(date(2027,1,3))
        now = datetime(2026,12,5,tzinfo=UTC)

        class Broker:
            requests = 0
            fail = False

            def get_instrument(self, uid):
                return {"id":uid, "kind":"share"}

            def get_issuer_events(self, instrument, first, last):
                self.requests += 1
                if self.fail:
                    raise InvestError("rate_limit")
                return [{"time":stamp,"sourceTime":stamp,"kind":"dividend","status":"announced",
                         "amount":{"value":"4","currency":"RUB"}}] if first <= stamp <= last else []

        broker = Broker()
        self.market.refresh_issuer_events(broker,"demo",start,end,now=now)
        self.assertEqual(broker.requests,2)
        self.market.refresh_issuer_events(broker,"demo",start,end,now=now+timedelta(minutes=10))
        self.assertEqual(broker.requests,2)
        broker.fail = True
        with self.assertRaises(InvestError):
            self.market.refresh_issuer_events(broker,"demo",start,end,now=now+timedelta(hours=2))
        result = InvestHome(self.ledger).activity("alpha",self.today)
        self.assertEqual(result["upcoming"][0]["snapshotEstimate"]["value"],"8")

    def test_sector_bond_value_requires_ruble_accrued_interest(self):
        bond = {"instrumentType":"bond", "quantity":"10", "currentPrice":{"value":"970","currency":"RUB"}}
        metadata = {"demo":{"name":"Учебная облигация","sector":"government"}}
        uncertain = allocation_metrics({"demo":[bond]},metadata)["sectors"]["Государство"]
        self.assertIsNone(uncertain["valuation"])
        bond["currentNkd"] = {"value":"30","currency":"RUB"}
        complete = allocation_metrics({"demo":[bond]},metadata)["sectors"]["Государство"]
        self.assertEqual(complete["valuation"],"10000")
