"""Schedule broker history work separately from HTTP reads and valuation refreshes."""

import sqlite3
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from time import monotonic

from invest_client import READ_ONLY, InvestError, read_only_accounts, utc_text
from invest_historical import validate_period
from invest_home import InvestHome, local_date_time, shift_month
from invest_payouts import MOSCOW
from invest_sync import SUPPORTED_TYPES
from invest_workspace import holdings_snapshot, refresh_analysis_profiles


class InvestHistory:
    def __init__(self, ledger, market, client_factory, *, analytics=None, clock=lambda: datetime.now(UTC)):
        self.ledger = ledger
        self.market = market
        self.analytics = analytics
        self.home = InvestHome(ledger)
        self.client_factory = client_factory
        self.clock = clock
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="finance-hub-history")
        self._lock = threading.Lock()
        self._work = OrderedDict()
        self._account_locks = {}
        self._home_returns = OrderedDict()
        self._stop = threading.Event()
        self.broker_paused = lambda: False
        self.broker_retry_at = lambda: None

    def close(self):
        self.stop()
        self._executor.shutdown(wait=True, cancel_futures=True)

    def stop(self):
        self._stop.set()

    def status(self, kind, scope=None, start=None, end=None):
        with self._lock:
            return self._work.get((kind, scope, start, end), {"state": "idle"}).copy()

    def request_operations(self, account):
        return self._submit(("operations", account, None, None), self._load_operations, account)

    def request_market(self, instrument, start, end):
        return self._submit(("market", instrument, start, end), self.market.refresh, instrument, start, end)

    def request_report(self, account, start, end):
        return self._submit(("report", account, start, end), self._load_report, account, start, end)

    def request_analytics(self, account, first, last):
        validate_period(first, last)
        return self._submit(("analytics", account, first, last), self._load_analytics, account, first, last)

    def request_workspace(self, account, first, last):
        validate_period(first,last,limit=1830)
        return self._submit(("workspace",account,first,last),self._load_workspace,account,first,last)

    def workspace(self, account, first, last, today, rate):
        history = self.analytics.read(account,first,last,workspace=True,rate=rate)
        holdings = holdings_snapshot(self.home,account)
        activity = self.home.activity(account,today,market=False)
        if holdings["version"] != activity["snapshotVersion"]:
            activity = None
        return history | {"holdings":holdings,"activity":activity,
                          "refresh":self.status("workspace",account,first,last)}

    def payouts(self, account, first, last, today):
        result=self.analytics.payouts(account,first,last)
        activity=self.home.activity(account,today,market=False)
        return result | {"activity":activity,"refresh":self.status("home-events",account),
                         "historicalRefresh":self.status("payout-history",account,first,last)}

    def request_payout_history(self,account,first,last):
        validate_period(first,last)
        return self._submit(("payout-history",account,first,last),self._load_payout_history,account,first,last)

    def _load_payout_history(self,client,account,first,last):
        self._accounts(client,account)
        return self.analytics.refresh_payouts(client,account,first,last)

    def request_home_events(self, account):
        return self._submit(("home-events", account, None, None), self._load_home_events, account)

    def home_statistics(self, account, today):
        if self.analytics is None:
            return {}
        key = account, today
        with self._lock:
            cached = self._home_returns.get(key)
        if cached and cached[0] > monotonic():
            return cached[1]
        result = self.analytics.home_returns(account, today)
        with self._lock:
            self._home_returns[key] = (monotonic() + 120, result)
            self._home_returns.move_to_end(key)
            if len(self._home_returns) > 16:
                self._home_returns.popitem(last=False)
        return result

    def _submit(self, key, action, *args):
        with self._lock:
            current = self._work.get(key)
            if current and current["state"] == "loading":
                return current.copy()
            if key[0]=="workspace" and any(other[0]=="workspace" and job["state"]=="loading" for other,job in self._work.items()):
                return {"state":"busy","reason":"analytics_already_running"}
            if self._stop.is_set():
                return {"state": "error", "reason": "service_stopping"}
            if sum(item["state"] == "loading" for item in self._work.values()) >= 8:
                return {"state": "busy", "reason": "history_queue_full"}
            if len(self._work) >= 64:
                expired = next(k for k, item in self._work.items() if item["state"] != "loading")
                self._work.pop(expired)
            current = {"state": "loading", "scope": key[1]}
            self._work[key] = current
            self._work.move_to_end(key)
            try:
                self._executor.submit(self._run, key, action, args)
            except RuntimeError:
                current = {"state": "error", "reason": "service_stopping", "scope": key[1]}
                self._work[key] = current
            return current.copy()

    def _run(self, key, action, args):
        kind, scope, _, _ = key
        status = {"state": "error", "reason": "unexpected_error"}
        try:
            if self.broker_paused():
                raise InvestError("broker_pause_active")
            client = self.client_factory()
            if client is None:
                raise InvestError("disconnected")
            result = action(client, *args)
            if kind in {"operations","workspace"}:
                status = result
            else:
                status = {"state": result.get("state", "ready"), "reason": result.get("reason")}
        except InvestError as error:
            status = {"state": "error", "reason": error.code}
        except sqlite3.Error:
            status = {"state": "error", "reason": "storage_unavailable"}
        finally:
            with self._lock:
                self._work[key] = status | {"scope": scope}

    @staticmethod
    def _accounts(client, selected):
        accounts = client.get_accounts()
        read_only_accounts(accounts)
        allowed = {account.id: account for account in accounts if account.access == READ_ONLY
                   and account.type in SUPPORTED_TYPES and account.status in {"ACCOUNT_STATUS_OPEN", "ACCOUNT_STATUS_CLOSED"}}
        if selected is None:
            return allowed.values()
        if selected not in allowed:
            raise InvestError("account_not_available")
        return [allowed[selected]]

    def _load_home_events(self, client, selected, *, allowed=None, progress=lambda _done,_total:None):
        if allowed is None:
            allowed={account.id for account in self._accounts(client,selected)}
        instruments = self.home.held_instruments(selected,allowed)
        now = self.clock()
        today = now.astimezone(MOSCOW).date()
        first, last = local_date_time(today), local_date_time(shift_month(today, 12))
        errors = []
        for i,uid in enumerate(sorted(instruments)):
            progress(i,len(instruments))
            if self._stop.is_set() or self.broker_paused():
                raise InvestError("broker_pause_active")
            try:
                self.market.refresh_issuer_events(client, uid, first, last, now=now)
            except InvestError as error:
                if error.code in {"rate_limit", "broker_pause_active", "invalid_token", "access_denied"}:
                    raise
                errors.append(error.code)
        progress(len(instruments),len(instruments))
        return {"state":"partial" if errors else "ready", "reason":errors[0] if errors else None}

    def _load_operations(self, client, selected):
        accounts = self._accounts(client, selected)
        failures = []
        complete = 0
        for account in accounts:
            try:
                with self._lock:
                    account_lock = self._account_locks.setdefault(account.id, threading.Lock())
                with account_lock:
                    self._load_account_history(client, account)
            except InvestError as error:
                if error.code == "rate_limit":
                    raise
                failures.append({"account": account.id, "reason": error.code})
            else:
                complete += 1
        if failures:
            return {"state": "partial" if complete else "error", "reason": failures[0]["reason"],
                    "failures": failures}
        return {"state": "ready" if complete else "empty", "reason": None}

    def reconcile_operations(self, now, last_success):
        client = self.client_factory()
        if client is None:
            raise InvestError("disconnected")
        default_start = (last_success or now - timedelta(days=7)) - timedelta(days=2)
        for account in self._accounts(client, None):
            if account.status == "ACCOUNT_STATUS_CLOSED":
                if not account.closed_at:
                    raise InvestError("closing_date_unknown")
                finish = min(now, datetime.fromisoformat(utc_text(account.closed_at)))
            else:
                finish = now
            if not account.opened_at:
                raise InvestError("opening_date_unknown")
            with self._lock:
                account_lock = self._account_locks.setdefault(account.id, threading.Lock())
            with account_lock:
                covered = self.ledger.latest_window_end(account.id)
                last_download = datetime.fromisoformat(covered) if covered else None
                if finish < default_start and (last_download is None or last_download >= finish):
                    continue
                start = min(default_start, last_download - timedelta(days=2)) if last_download else default_start
                self._reconcile_account(client, account, start, finish)

    def _reconcile_account(self, client, account, start, finish):
        start = max(start, datetime.fromisoformat(utc_text(account.opened_at)))
        while start < finish and not self._stop.is_set():
            if self.broker_paused():
                raise InvestError("broker_pause_active")
            end = min(start + timedelta(days=30), finish)
            fetched = client.fetch_operations(account.id, start.isoformat(), end.isoformat())
            outcome = self.ledger.merge(account.id, fetched)
            if outcome.state != "complete":
                raise InvestError(outcome.reason)
            start = end
        if self._stop.is_set():
            raise InvestError("service_stopping")

    def _load_account_history(self, client, account):
        if not account.opened_at:
            raise InvestError("opening_date_unknown")
        beginning = datetime.fromisoformat(utc_text(account.opened_at))
        current = self.clock()
        if account.status == "ACCOUNT_STATUS_CLOSED":
            if not account.closed_at:
                raise InvestError("closing_date_unknown")
            current = min(current, datetime.fromisoformat(utc_text(account.closed_at)))
        if current < beginning:
            raise InvestError("invalid_account_period")
        while not self._stop.is_set():
            if self.broker_paused():
                raise InvestError("broker_pause_active")
            start = max(beginning, current - timedelta(days=30))
            fetched = client.fetch_operations(account.id, start.isoformat(), current.isoformat())
            outcome = self.ledger.merge(account.id, fetched)
            if outcome.state != "complete":
                raise InvestError(outcome.reason)
            if start == beginning:
                return
            current = start
            if self._stop.wait(0.35):
                break
        raise InvestError("service_stopping")

    def _load_report(self, client, account, start, end):
        self._accounts(client, account)
        return self.market.refresh_report(client, account, start, end)

    def _load_analytics(self, client, account, first, last):
        self._accounts(client, account)
        return self.analytics.refresh(client, account, first, last)

    def _load_workspace(self, client, account, first, last):
        allowed = {entry.id for entry in self._accounts(client,account)}
        now = self.clock().astimezone(MOSCOW)
        key=("workspace",account,first,last)
        phases, retries = {},1

        def publish(phase,done=0,total=0,retry=None):
            with self._lock:
                self._work[key].update(phase=phase,done=done,total=total,phases=phases.copy(),retryAt=retry)

        def profiles(step):
            failures=refresh_analysis_profiles(self.home,self.analytics.references,client,account,allowed,now,
                                               progress=step, instrument=lambda uid:self.market.instrument(client,uid))
            return {"state":"partial" if failures else "ready","reason":min(failures,default=None)}

        stages=(
            ("payouts",lambda step:self._load_home_events(client,account,allowed=allowed,progress=step)),
            ("history",lambda step:self.analytics.refresh(client,account,first,last,workspace=True,progress=step)),
            ("profiles",profiles),
        )
        for phase,action in stages:
            publish(phase)
            while not self._stop.is_set():
                try:
                    phases[phase]=action(lambda done,total,active=phase:publish(active,done,total))
                    break
                except InvestError as error:
                    phases[phase]={"state":"partial","reason":error.code}
                    if error.code not in {"rate_limit","broker_pause_active"} or not retries:
                        break
                    retry=self.broker_retry_at()
                    if not retry:
                        break
                    seconds=(datetime.fromisoformat(retry)-self.clock()).total_seconds()
                    if not 0<=seconds<=75:
                        break
                    retries-=1
                    publish(phase,retry=retry)
                    self._stop.wait(seconds+.25)
            if self._stop.is_set() or self.broker_paused():
                break
        errors=[stage["reason"] for stage in phases.values() if stage.get("reason")]
        return {"state":"partial" if errors or len(phases)<len(stages) else "ready","reason":next(iter(errors),None),
                "phases":phases,"retryAt":self.broker_retry_at()}
