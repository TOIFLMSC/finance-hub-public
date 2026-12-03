"""Reconstruct confirmed account holdings from the investment journal."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from invest_analytics import ZERO, FifoBook, IncompleteValuation, rates_at
from invest_client import decimal_text, utc_text
from invest_payouts import MOSCOW, calendar_date

EXECUTED = "OPERATION_STATE_EXECUTED"
BUYS = {"OPERATION_TYPE_BUY", "OPERATION_TYPE_BUY_CARD", "OPERATION_TYPE_BUY_MARGIN"}
SELLS = {"OPERATION_TYPE_SELL", "OPERATION_TYPE_SELL_MARGIN", "OPERATION_TYPE_SELL_CARD"}
INPUTS = {"OPERATION_TYPE_INPUT", "OPERATION_TYPE_INP_MULTI", "OPERATION_TYPE_INPUT_SWIFT", "OPERATION_TYPE_INPUT_ACQUIRING"}
OUTPUTS = {"OPERATION_TYPE_OUTPUT", "OPERATION_TYPE_OUT_MULTI", "OPERATION_TYPE_OUTPUT_SWIFT"}
SECURITY_IN = {"OPERATION_TYPE_INPUT_SECURITIES"}
SECURITY_OUT = {"OPERATION_TYPE_OUTPUT_SECURITIES"}
SECURITY_UNKNOWN = {"OPERATION_TYPE_TRANS_IIS_BS", "OPERATION_TYPE_TRANS_BS_BS", "OPERATION_TYPE_CONVERSION"}
FEES = {"OPERATION_TYPE_BROKER_FEE", "OPERATION_TYPE_SERVICE_FEE", "OPERATION_TYPE_MARGIN_FEE",
        "OPERATION_TYPE_SUCCESS_FEE", "OPERATION_TYPE_TRACK_MFEE", "OPERATION_TYPE_TRACK_PFEE"}
OTHER_CASH = {"OPERATION_TYPE_COUPON", "OPERATION_TYPE_DIVIDEND", "OPERATION_TYPE_BOND_REPAYMENT",
              "OPERATION_TYPE_BOND_REPAYMENT_FULL", "OPERATION_TYPE_TAX", "OPERATION_TYPE_DIVIDEND_TAX",
              "OPERATION_TYPE_COUPON_TAX", "OPERATION_TYPE_TAX_CORRECTION", "OPERATION_TYPE_BENEFIT_TAX",
              "OPERATION_TYPE_CASH_FEE", "OPERATION_TYPE_OVERNIGHT", "OPERATION_TYPE_OVERNIGHT_INCOME",
              "OPERATION_TYPE_OVERNIGHT_COMMISSION", "OPERATION_TYPE_INPUT_MARGIN", "OPERATION_TYPE_OUTPUT_MARGIN"}


def day_end(day):
    return utc_text(datetime.combine(date.fromisoformat(day), time.max, MOSCOW).isoformat())


def quantity(row):
    return abs(Decimal(row.get("quantityDone") or row.get("quantity") or 0))


def uid(row):
    return row.get("instrumentUid") or row.get("figi")


def resolve_pairs(operations):
    sent = [row for row in operations if row["type"] in SECURITY_OUT and row["state"] == EXECUTED]
    received = [row for row in operations if row["type"] in SECURITY_IN and row["state"] == EXECUTED]
    candidates = {}
    used = defaultdict(int)
    for origin in sent:
        if not uid(origin) or not quantity(origin):
            continue
        matches = [target for target in received if target["account"] != origin["account"]
                   and origin["date"] <= target["date"] and uid(origin) == uid(target)
                   and quantity(origin) == quantity(target)
                   and linked(origin, target)]
        if len(matches) != 1:
            continue
        candidates[origin["key"]] = matches[0]
        used[matches[0]["key"]] += 1
    pairs = {}
    for origin in sent:
        target = candidates.get(origin["key"])
        if target is not None and used[target["key"]] == 1:
            pairs[origin["key"]] = target
            pairs[target["key"]] = origin
    return pairs


def linked(origin, target):
    parent_out = origin.get("parentOperationId")
    parent_in = target.get("parentOperationId")
    return bool(parent_out and parent_out in {target["id"], parent_in}
                or parent_in and parent_in == origin["id"])


class Reconstruction:
    def __init__(self, accounts, scope, rows, observations):
        self.accounts = {entry["id"]: entry for entry in accounts}
        self.selected = set(self.accounts) if scope in {"all", None} else {scope}
        self.observations = observations
        self.pairs = resolve_pairs(rows)
        self.fifo = FifoBook()
        self.cash = defaultdict(lambda: defaultdict(Decimal))
        self.holdings = defaultdict(lambda: defaultdict(Decimal))
        self.valuation_gaps = defaultdict(set)
        self.fifo_gaps = set()
        self.in_transit = set()
        self.flows = []
        self.realized = []
        self.embedded_fees_with_cash_entry = self._fees(rows)

    @staticmethod
    def _fees(rows):
        return {row["commissionParentKey"] for row in rows if row.get("commissionParentKey") is not None}

    def apply(self, row):
        if row["state"] != EXECUTED or row["account"] not in self.accounts:
            return
        account, kind, day = row["account"], row["type"], calendar_date(row["date"])
        if kind in SECURITY_IN or kind in SECURITY_OUT:
            self._transfer(row, account, kind, day)
            return
        payment = row.get("payment")
        if payment:
            self.cash[account][payment["currency"]] += Decimal(payment["value"])
        elif kind in BUYS | SELLS | INPUTS | OUTPUTS | OTHER_CASH | FEES:
            self.valuation_gaps[account].add("missing_cash_amount")
        if kind in BUYS or kind in SELLS:
            self._trade(row, account, kind, day)
        elif kind in INPUTS or kind in OUTPUTS:
            if account in self.selected:
                self._cash_flow(payment, day)
        elif kind in SECURITY_UNKNOWN or kind not in OTHER_CASH | FEES:
            self.valuation_gaps[account].add("unclassified_operation")
        if kind in {"OPERATION_TYPE_BOND_REPAYMENT_FULL"}:
            instrument = uid(row)
            if instrument:
                self.holdings[account][instrument] = ZERO
            else:
                self.valuation_gaps[account].add("missing_instrument")

    def _convert(self, payment, day):
        if not payment:
            raise IncompleteValuation("missing_cash_amount")
        return Decimal(payment["value"]) * rates_at(self.observations, payment["currency"], day)

    def _cash_flow(self, payment, day):
        try:
            value = decimal_text(self._convert(payment, day))
        except IncompleteValuation:
            value = None
        self.flows.append({"date": day, "amount": value})

    def _trade(self, row, account, kind, day):
        instrument, total = uid(row), quantity(row)
        if not instrument or not total:
            self.valuation_gaps[account].add("missing_trade_quantity")
            return
        if row.get("instrumentType", "").lower() in {"currency", "futures", "futures_contract"}:
            self.valuation_gaps[account].add("unsupported_trade_units")
            return
        buy = kind in BUYS
        self.holdings[account][instrument] += total if buy else -total
        commission = row.get("commission")
        if commission and row["key"] not in self.embedded_fees_with_cash_entry:
            self.cash[account][commission["currency"]] -= abs(Decimal(commission["value"]))
        if (account, instrument) in self.fifo_gaps:
            return
        try:
            payments = abs(self._convert(row.get("payment"), day))
            fee = abs(self._convert(commission, day)) if commission else ZERO
            if buy:
                self.fifo.buy(account, instrument, total, payments + fee, day)
            else:
                result = self.fifo.sell(account, instrument, total, payments, fee)
                self.realized.append({"account": account, "instrument": instrument, "date": day, "value": decimal_text(result)})
        except IncompleteValuation:
            self.fifo_gaps.add((account, instrument))

    def _transfer(self, row, account, kind, day):
        instrument, total = uid(row), quantity(row)
        if not instrument or not total:
            self.valuation_gaps[account].add("missing_transfer_quantity")
            return
        outgoing = kind in SECURITY_OUT
        self.holdings[account][instrument] += -total if outgoing else total
        partner = self.pairs.get(row["key"])
        if partner is None:
            self.fifo_gaps.add((account, instrument))
            if account in self.selected:
                self.flows.append({"date": day, "amount": None, "reason": "unverified_security_transfer"})
            return
        origin, destination = (row, partner) if outgoing else (partner, row)
        transit = f"transfer:{origin['key']}"
        try:
            if (origin["account"], instrument) in self.fifo_gaps:
                raise IncompleteValuation("incomplete_cost_basis")
            if outgoing:
                self.fifo.transfer(origin["account"], transit, instrument, total)
            else:
                self.fifo.transfer(transit, destination["account"], instrument, total)
        except IncompleteValuation:
            self.fifo_gaps.update(((origin["account"], instrument), (destination["account"], instrument)))
        if origin["account"] in self.selected and destination["account"] in self.selected:
            if outgoing:
                self.in_transit.add(origin["key"])
            else:
                self.in_transit.discard(origin["key"])
        elif account in self.selected:
            self.flows.append({"date": day, "amount": None, "reason": "transfer_market_value_unconfirmed"})

    def capture(self, day, coverage, calendar):
        if any(not self.accounts[key].get("openedAt") for key in self.selected if key in self.accounts):
            return {"reason": "opening_date_unknown"}
        active = [self.accounts[key] for key in self.selected if key in self.accounts
                  and active_on(self.accounts[key], day)]
        if not active:
            return {"reason": "no_account_in_period"}
        cash, holdings = defaultdict(Decimal), defaultdict(Decimal)
        for account in active:
            account_id = account["id"]
            if not confirmed_through(account, day, coverage.get(account_id, [])):
                return {"reason": "journal_coverage_missing"}
            if self.valuation_gaps[account_id]:
                return {"reason": min(self.valuation_gaps[account_id])}
            for currency, value in self.cash[account_id].items():
                cash[currency] += value
            for instrument, value in self.holdings[account_id].items():
                holdings[instrument] += value
        if self.in_transit:
            return {"reason": "securities_in_transit"}
        return {"cash": {key: decimal_text(value) for key, value in cash.items() if value},
                "holdings": {key: decimal_text(value) for key, value in holdings.items() if value},
                "carry": calendar.get(day, {}).get("open") is False}


def active_on(account, day):
    opened, closed = account.get("openedAt"), account.get("closedAt")
    if not opened or calendar_date(opened) > day:
        return False
    return account.get("status") != "ACCOUNT_STATUS_CLOSED" or not closed or calendar_date(closed) >= day


def confirmed_through(account, day, ranges):
    opened = account.get("openedAt")
    if not opened:
        return False
    start, target = utc_text(opened), day_end(day)
    if account.get("status") == "ACCOUNT_STATUS_CLOSED" and account.get("closedAt"):
        target = min(target, utc_text(account["closedAt"]))
    covered = start
    for first, last in sorted(ranges):
        if first <= covered <= last:
            covered = max(covered, last)
        if covered >= target:
            return True
    return False


def reconstruct(scope, period, data, observations):
    rows = data["operations"]
    state = Reconstruction(data["accounts"], scope, rows, observations)
    first, last = map(date.fromisoformat, period)
    pending = iter(rows)
    next_row = next(pending, None)
    days = {}
    for offset in range((last - first).days + 1):
        day = (first + timedelta(days=offset)).isoformat()
        until = day_end(day)
        while next_row and next_row["date"] <= until:
            state.apply(next_row)
            next_row = next(pending, None)
        days[day] = state.capture(day, data["coverage"], observations.get("calendar", {}))
    return {"days": days, "flows": [flow for flow in state.flows if period[0] <= flow["date"] <= period[1]],
            "realized": [row for row in state.realized if row["account"] in state.selected
                         and period[0] <= row["date"] <= period[1]],
            "incompleteBasis": sorted(state.fifo_gaps)}
