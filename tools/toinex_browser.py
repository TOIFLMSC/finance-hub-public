"""Local-only browser smoke test. The temporary listener and all data die with the run."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

import pyotp

from finance_hub import Handler as AppHandler
from finance_hub import connect, open_runtime_stores
from invest_client import OperationWindow
from invest_historical import InvestHistorical
from invest_history import InvestHistory
from invest_streams import InvestStreams
from invest_sync import InvestSync
from invest_updates import InvestUpdater
from ledger_sync import import_csv
from spending import record_spending_receipt
from subscription_forecast import save_subscription_review
from test_invest_ledger import operation
from test_invest_plan import PlanTest
from test_invest_sync import account, portfolio
from test_spending import bank_csv, bank_row
from test_toinex import HOST, LOGIN, NOW, owner_fixture
from toinex.cli import load
from toinex.portal import Handler, Portal

ROOT = Path(__file__).resolve().parents[1]


class LocalProxy(Handler):
    """Simulate the loopback gateway for a disposable browser using HTTP on localhost."""
    def validate(self):
        local = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get_all("Host") == [local]:
            self.headers.replace_header("Host", self.server.host)
        if self.headers.get_all("Origin") == ["http://" + local]:
            self.headers.replace_header("Origin", self.server.origin)
        self.headers["X-Forwarded-Host"] = self.server.host
        self.headers["X-Forwarded-Proto"] = "https"
        self.headers["X-Forwarded-For"] = self.client_address[0]
        super().validate()


@contextmanager
def app(database, now):
    """Run the real HTTP handlers against a disposable ledger and a synthetic broker."""
    sync, store, ledger, market, refs = open_runtime_stores(database, downloads=database.parent)
    first = now.date().replace(day=1)
    day = now.strftime("%d.%m.%Y")
    with connect(database) as db, db:
        import_csv(db, bank_csv(bank_row(day, "Кофейня", "-350"), bank_row(day, "Книжный магазин", "-1300")),
                   first.isoformat(), now.date().isoformat())
        db.execute("INSERT INTO export_receipt VALUES (?,?,?,?,?,?)",
                   ("demo", int(now.timestamp()), first.isoformat(), now.date().isoformat(), "demo", "{}"))
        record_spending_receipt(db, "demo", first.isoformat(), now.date().isoformat())
        db.commit()
        save_subscription_review(db, {"action": "create", "label": "Кинотеатр", "kind": "subscription",
                                     "amount": 39000, "currency": "RUB", "cadence": "месяц",
                                     "nextDate": (now.date() + timedelta(days=10)).isoformat()})
    broker = Mock()
    broker.get_accounts.return_value = [account(key) for key in ("demo", "A", "B", "C")]
    broker.get_positions.return_value = {"money": [{"value": "8000", "currency": "RUB"}], "blocked": []}
    position = {"instrumentUid": "asset", "ticker": "DEMO", "instrumentType": "share",
                "quantity": "10", "currentPrice": {"value": "100", "currency": "RUB"},
                "marketValue": {"value": "1000", "currency": "RUB"}}
    broker.get_portfolio.return_value = replace(portfolio(245000), positions=[position])
    invest = InvestSync(store, lambda: broker, clock=lambda: now)
    invest.refresh_snapshot()
    item = operation("demo-1", timestamp=now.isoformat(), payment="-100")
    ledger.merge("demo", OperationWindow(first.isoformat() + "T00:00:00Z", now.isoformat(), (item,)))
    history = InvestHistory(ledger, market, lambda: broker, analytics=InvestHistorical(ledger, market, refs))
    updates = InvestUpdater(invest.refresh_snapshot, history.reconcile_operations)
    strategy = PlanTest()
    strategy.setUp()
    with ThreadingHTTPServer(("127.0.0.1", 0), AppHandler) as server:
        server.planner = strategy.p
        server.test_broker = strategy.broker
        server.database = database
        server.sync = sync
        server.invest = invest
        server.invest_history = history
        server.invest_updates = updates
        server.invest_streams = InvestStreams(lambda: broker, invest, updates)
        server.invest_streams.quote = Mock(side_effect=lambda instrument: {
            "value": str(100 + server.invest_streams.quote.call_count), "at": now.isoformat()})
        server.invest_event_slots = threading.BoundedSemaphore(8)
        stopped = threading.Event()

        def pulse():
            while not stopped.wait(2):
                updates.data_published()

        ticker = threading.Thread(target=pulse, daemon=True)
        ticker.start()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server
        finally:
            stopped.set()
            ticker.join()
            server.invest_streams.close()
            updates.close()
            server.shutdown()
            history.close()
            invest.close()
            strategy.doCleanups()



def persisted(server):
    with closing(sqlite3.connect(server.database)) as db:
        categories = db.execute("SELECT operation,category,refund_of FROM spending_operation_edit ORDER BY operation").fetchall()
        subscriptions = db.execute("""SELECT title,amount,kind,category,currency,cadence,next_date,cancel_date,version
                                    FROM subscription_review ORDER BY title""").fetchall()
    with closing(server.planner.ledger.connect()) as db:
        strategy = db.execute("SELECT version,config,weights FROM invest_strategy ORDER BY version").fetchall()
        orders = db.execute("SELECT account,line,state,done FROM invest_order_intent ORDER BY rowid").fetchall()
    return categories, subscriptions, strategy, orders


def main():
    (ROOT / ".tools").mkdir(exist_ok=True)
    orders = "--orders" in sys.argv
    for width in ([820] if orders else [390, 820, 1366]):
        run_pair(width, orders)


def run_pair(width, orders):
    # A manual subscription gets a random ID. Each viewport needs a fresh
    # pair of ledgers so the previous run cannot change the next selection.
    with tempfile.TemporaryDirectory(dir=ROOT / ".tools") as folder:
        root = Path(folder)
        database = root / "finance.sqlite3"
        now = datetime.now(UTC).replace(microsecond=0)
        owner = load(root, create=True)
        owner.clock = lambda: NOW
        otp = pyotp.TOTP(pyotp.random_base32())
        codes = owner.enroll(*LOGIN.values(), otp.secret, otp.at(NOW))
        policy = "read,operations,subscriptions,statement,quote,investment-refresh,plan,strategy-read,strategy-market,strategy-save"
        if orders:
            policy += ",orders"
        with (app(root / "reference.sqlite3", now) as local, app(database, now) as remote,
              owner_fixture(remote, policy), Portal(owner, database, port=0, host=HOST, orders=orders) as server):
            server.RequestHandlerClass = LocalProxy
            local_url = f"http://127.0.0.1:{server.server_port}"
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                env = os.environ | {"FINANCE_TEST_WIDTH": str(width), "FINANCE_TEST_ORDERS": str(int(orders)),
                                    "FINANCE_LOCAL": f"http://127.0.0.1:{local.server_port}",
                                    "TMP": folder, "TEMP": folder, "TMPDIR": folder}
                subprocess.run(["node", ROOT / "tools/toinex_browser.mjs", local_url],
                               input="\n".join(codes), text=True, check=True, env=env, timeout=300)
                reference, actual = persisted(local), persisted(remote)
                assert reference == actual, "Different persisted results"
                assert len(local.test_broker.posts) == len(remote.test_broker.posts) == (2 if orders else 0)
                if orders:
                    assert len(actual[3]) == 2
                else:
                    assert actual[0] and len(actual[1]) == 2 and len(actual[2]) == (2 if width == 1366 else 1)
                print("Paired persistent state verified")
            finally:
                server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
