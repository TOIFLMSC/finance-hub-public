"""Collect current investment observations and retain the last complete total."""

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from uuid import uuid4

from invest_client import (
    FULL_ACCESS,
    NO_ACCESS,
    READ_ONLY,
    InvestError,
    decimal_text,
)

SUPPORTED_TYPES = {"ACCOUNT_TYPE_TINKOFF", "ACCOUNT_TYPE_TINKOFF_IIS"}
INACTIVE_STATES = {"closed", "pending", "unsupported"}
WINDOW = timedelta(seconds=60)
PAUSE_REASONS = {"rate_limit", "broker_pause_active"}


def now():
    return datetime.now(UTC)


def money_total(values):
    with localcontext() as context:
        context.prec = 38
        return {"value": decimal_text(sum((Decimal(value["value"]) for value in values), Decimal(0))),
                "currency": "RUB"}


def aggregate_class_values(portfolios):
    if not portfolios:
        return {}
    groups = [portfolio.get("classValues", {}) for portfolio in portfolios]
    shared = set.intersection(*(set(group) for group in groups))
    return {kind: money_total([group[kind] for group in groups]) for kind in sorted(shared)}


def daily_result(portfolios):
    amounts = [portfolio["daily"]["amount"] for portfolio in portfolios]
    amount = (money_total(amounts) if amounts and
              all(value is not None and value["currency"] == "RUB" for value in amounts) else None)
    return {
        "amount": amount,
        "amountReason": None if amount is not None else "daily_amount_unavailable",
        "percent": None,
        "percentReason": "combined_daily_base_unverified",
        "basis": "broker_daily_yield",
    }


def account_summary(account):
    return {"id": account.id, "name": account.name, "type": account.type, "status": account.status,
            "openedAt": account.opened_at, "closedAt": account.closed_at,
            "total": None, "asOf": None, "reason": None}


def empty_result():
    return {"accounts": [], "details": {}, "coverage": {"known": 0, "assessed": 0, "excluded": [],
             "scope": "accounts_visible_to_token"}, "total": None, "asOf": None, "attemptedAt": None,
             "daily": daily_result([]), "classValues": {}, "state": "disconnected", "lastOutcome": None, "error": None}


def stable_details(detail):
    result = {key: value for key, value in detail.items() if key != "asOf"}
    result["positions"] = sorted(detail["positions"], key=lambda row: json.dumps(row, sort_keys=True))
    balances = detail["balances"]
    if balances is not None:
        result["balances"] = balances | {
            key: sorted(balances[key], key=lambda row: (row["currency"], row["value"]))
            for key in ("money", "blocked") if key in balances
        }
    return result


class InvestSync:
    def __init__(self, store, client_factory, *, configured=lambda: True, clock=now):
        self.store = store
        self.client_factory = client_factory
        self.configured = configured
        self.clock = clock
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._active_id = None
        self._worker = None
        self._closed = False
        self._worker_failure = None
        self._refresh_again = False
        self.on_published = None
        self.broker_paused = lambda: False

    def request_refresh(self, *, again=False):
        with self._lock:
            if self._active_id:
                self._refresh_again |= again
                return {"jobId": self._active_id, "state": "loading"}
            if self._closed or not self.configured():
                return {"jobId": None, "state": "disconnected"}
            job_id = uuid4().hex
            worker = threading.Thread(target=self._run_job, name="finance-hub-invest", daemon=True)
            self._active_id = job_id
            self._worker_failure = None
            try:
                worker.start()
            except RuntimeError:
                self._active_id = None
                raise
            self._worker = worker
            return {"jobId": job_id, "state": "loading"}

    def _run_job(self):
        while True:
            error, repeated = None, False
            try:
                self.refresh_snapshot()
            except sqlite3.Error:
                error = "storage_unavailable"
            finally:
                with self._lock:
                    self._worker_failure = error
                    repeated = self._refresh_again and not self._closed and not self.broker_paused()
                    self._refresh_again = False
                    if not repeated:
                        self._active_id = None
            if self.on_published:
                self.on_published()
            if not repeated:
                return

    def close(self):
        with self._lock:
            self._closed = True
            worker = self._worker
        if worker is not None:
            worker.join()

    def overview(self):
        with self._lock:
            job, worker_failure = self._active_id, self._worker_failure
        latest = self.store.read().get("latest", empty_result() | {"version": 0})
        result = {key: value for key, value in latest.items() if key != "details"}
        if job is not None:
            return result | {"state": "loading", "snapshotState": result["state"], "jobId": job}
        if not self.configured():
            return result | {"state": "disconnected", "jobId": None}
        if worker_failure is not None:
            state = "stale" if result["total"] is not None else "error"
            return result | {"state": state, "lastOutcome": "error", "error": worker_failure, "jobId": None}
        return result | {"jobId": None}

    def portfolio(self, account_id):
        latest = self.store.read().get("latest", {})
        detail = latest.get("details", {}).get(account_id)
        return detail | {"version": latest["version"]} if detail is not None else None

    def stream_targets(self):
        result = self.store.read().get("latest") or empty_result()
        if result.get("error") in {"write_access", "no_read_access", "wrong_token"}:
            return (), ()
        ready = [detail for detail in result["details"].values() if detail["state"] == "ready"]
        accounts = tuple(sorted(detail["id"] for detail in ready))
        assets = tuple(sorted({row["instrumentUid"] for detail in ready for row in detail["positions"]
                               if row.get("instrumentUid") and row.get("instrumentType") != "currency"}))
        return accounts, assets

    def refresh_snapshot(self):
        with self._refresh_lock:
            if self.broker_paused():
                return "broker_pause_active"
            previous = self.store.read()
            latest = previous.get("latest") or empty_result()
            complete = previous.get("complete")
            started = self.clock()
            try:
                client = self.client_factory()
                if client is None:
                    return "disconnected"
                result = self._collect(client, latest, started)
            except InvestError as error:
                result = self._failed(latest, error.code)
            result["attemptedAt"] = self.clock().isoformat()
            if result["state"] == "error":
                result["lastOutcome"] = "error"
            if result["state"] in {"partial", "error"} and complete and complete["state"] == "ready":
                result |= {key: complete[key] for key in ("total", "daily", "asOf")}
                result["classValues"] = complete.get("classValues", {})
                result["state"] = "stale"
                result["lastOutcome"] = "stale"
            success = result["state"] in {"ready", "empty"}
            if result["state"] == "ready":
                result["lastOutcome"] = "unchanged" if self._same_values(result, complete) else "updated"
            elif result["lastOutcome"] is None:
                result["lastOutcome"] = result["state"]
            self.store.publish(result, complete=success)
            return result["lastOutcome"]

    @staticmethod
    def _same_values(result, previous):
        if previous is None:
            return False

        def values(snapshot):
            return {account_id: stable_details(details)
                    for account_id, details in snapshot["details"].items()}

        return result["total"] == previous["total"] and values(result) == values(previous)

    @staticmethod
    def _failed(previous, error):
        result = empty_result() | {"state": "error", "error": error}

        def unavailable(account):
            if account["state"] in INACTIVE_STATES:
                return account
            return account | {"state": "stale", "reason": error}

        details = {key: unavailable(detail) for key, detail in previous["details"].items()}
        summaries = [unavailable(account) for account in previous["accounts"]]
        excluded = [{"id": account["id"], "reason": account["reason"]} for account in summaries if account["reason"]]
        result["coverage"] |= {"known": len(summaries), "excluded": excluded}
        return result | {"accounts": summaries, "details": details}

    def _collect(self, client, previous, started):
        accounts = {}
        for account in client.get_accounts():
            prior = accounts.setdefault(account.id, account)
            if account.access == FULL_ACCESS:
                raise InvestError("write_access")
            if prior != account:
                raise InvestError("invalid_response")
        historical = previous["details"]
        details = {}
        pause_reason = None
        for account_id, account in accounts.items():
            try:
                details[account_id] = self._account_detail(client, account, started, historical.get(account_id), paused=pause_reason)
            except InvestError as error:
                if error.code not in PAUSE_REASONS:
                    raise
                pause_reason = error.code
                details[account_id] = self._account_detail(client, account, started, historical.get(account_id), paused=pause_reason)
            balance_error = details[account_id].get("balancesReason")
            if details[account_id]["state"] == "ready" and balance_error in PAUSE_REASONS:
                pause_reason = balance_error
        for account_id, detail in historical.items():
            if account_id in accounts:
                continue
            details[account_id] = detail if detail["state"] in INACTIVE_STATES else detail | {
                "state": "unavailable", "reason": "account_not_visible",
            }
        summaries = [{key: value for key, value in detail.items() if key not in {"positions", "balances"}}
                     for detail in details.values()]
        assessed = [detail for detail in details.values() if detail["state"] == "ready"]
        excluded = [{"id": account["id"], "reason": account["reason"]} for account in summaries if account["reason"]]
        incomplete = pause_reason or any(account["state"] in {"error", "unavailable"} for account in summaries)
        if incomplete:
            state = "partial" if assessed else "error"
        elif assessed:
            state = "ready"
        else:
            pending = any(account["state"] in {"pending", "unsupported"} for account in summaries)
            state = "partial" if pending else "empty"
        return empty_result() | {"accounts": summaries, "details": details, "state": state,
                                 "error": pause_reason,
                                 "total": money_total([detail["total"] for detail in assessed]) if assessed else None,
                                 "asOf": max((detail["asOf"] for detail in assessed), default=None),
                                 "daily": daily_result(assessed),
                                 "classValues": aggregate_class_values(assessed),
                                 "coverage": {"known": len(summaries), "assessed": len(assessed),
                                              "excluded": excluded, "scope": "accounts_visible_to_token"}}

    def _account_detail(self, client, account, started, previous, *, paused=None):
        detail = account_summary(account) | {"positions": [], "balances": None}
        if account.status == "ACCOUNT_STATUS_CLOSED":
            return detail | {"state": "closed", "reason": "closed_account"}
        if account.status == "ACCOUNT_STATUS_NEW":
            return detail | {"state": "pending", "reason": "account_opening"}
        if account.type == "ACCOUNT_TYPE_INVEST_BOX":
            return detail | {"state": "unsupported", "reason": "invest_box_unsupported"}
        if account.access != READ_ONLY:
            reason = "access_denied" if account.access == NO_ACCESS else "unverified_scope"
            return self._unavailable(detail, previous, reason)
        if account.status != "ACCOUNT_STATUS_OPEN" or account.type not in SUPPORTED_TYPES:
            return self._unavailable(detail, previous, "unsupported_account")
        if paused:
            return self._unavailable(detail, previous, paused)
        try:
            if self.broker_paused():
                raise InvestError("broker_pause_active")
            if self.clock() - started > WINDOW:
                raise InvestError("window_elapsed")
            portfolio = client.get_portfolio(account.id, currency="RUB")
            observation = self.clock()
            if observation - started > WINDOW:
                raise InvestError("window_elapsed")
        except InvestError as error:
            if error.code in PAUSE_REASONS:
                raise
            return self._unavailable(detail, previous, error.code)
        balances = None
        balances_reason = None
        try:
            if self.broker_paused():
                raise InvestError("broker_pause_active")
            if self.clock() - started > WINDOW:
                raise InvestError("window_elapsed")
            received_balances = client.get_positions(account.id)
            if self.clock() - started > WINDOW:
                raise InvestError("window_elapsed")
            balances = received_balances
        except InvestError as error:
            balances_reason = error.code
        return detail | {"state": "ready", "total": portfolio.total, "asOf": observation.isoformat(),
                         "positions": portfolio.positions, "balances": balances, "balancesReason": balances_reason,
                         "classValues": portfolio.class_values,
                         "expectedYield": (decimal_text(portfolio.expected_yield)
                                           if portfolio.expected_yield is not None else None),
                         "daily": {"amount": portfolio.daily_amount,
                                   "amountReason": None if portfolio.daily_amount else "daily_amount_unavailable",
                                   "percent": (decimal_text(portfolio.daily_relative)
                                               if portfolio.daily_relative is not None else None),
                                   "percentReason": (None if portfolio.daily_relative is not None
                                                     else "daily_percent_unavailable"),
                                   "basis": "broker_daily_yield"}}

    @staticmethod
    def _unavailable(detail, previous, reason):
        if previous and previous["total"] is not None:
            detail |= {key: value for key, value in previous.items() if key not in detail or
                       key in {"total", "asOf", "positions", "balances"}}
        return detail | {"state": "unavailable", "reason": reason}
