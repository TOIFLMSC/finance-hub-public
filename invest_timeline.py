"""Reconstruct confirmed account holdings from the investment journal."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from invest_analytics import (
    ZERO,
    FifoBook,
    IncompleteValuation,
    rates_at,
    value_position,
)
from invest_client import CURRENCY, decimal_text, utc_text
from invest_payouts import MOSCOW, calendar_date

EXECUTED = "OPERATION_STATE_EXECUTED"
BUYS = {"OPERATION_TYPE_BUY", "OPERATION_TYPE_BUY_CARD", "OPERATION_TYPE_BUY_MARGIN"}
SELLS = {"OPERATION_TYPE_SELL", "OPERATION_TYPE_SELL_MARGIN", "OPERATION_TYPE_SELL_CARD"}
INPUTS = {"OPERATION_TYPE_INPUT", "OPERATION_TYPE_INP_MULTI", "OPERATION_TYPE_INPUT_SWIFT", "OPERATION_TYPE_INPUT_ACQUIRING"}
OUTPUTS = {"OPERATION_TYPE_OUTPUT", "OPERATION_TYPE_OUT_MULTI", "OPERATION_TYPE_OUTPUT_SWIFT"}
SECURITY_IN = {"OPERATION_TYPE_INPUT_SECURITIES"}
SECURITY_OUT = {"OPERATION_TYPE_OUTPUT_SECURITIES"}
IIS_TRANSFER = "OPERATION_TYPE_TRANS_IIS_BS"
SECURITY_UNKNOWN = {"OPERATION_TYPE_TRANS_IIS_BS", "OPERATION_TYPE_TRANS_BS_BS", "OPERATION_TYPE_CONVERSION"}
FEES = {"OPERATION_TYPE_BROKER_FEE", "OPERATION_TYPE_SERVICE_FEE", "OPERATION_TYPE_MARGIN_FEE",
        "OPERATION_TYPE_SUCCESS_FEE", "OPERATION_TYPE_TRACK_MFEE", "OPERATION_TYPE_TRACK_PFEE"}
REPAYMENTS = {"OPERATION_TYPE_BOND_REPAYMENT", "OPERATION_TYPE_BOND_REPAYMENT_FULL"}
OTHER_CASH = {"OPERATION_TYPE_COUPON", "OPERATION_TYPE_DIVIDEND", "OPERATION_TYPE_BOND_REPAYMENT",
              "OPERATION_TYPE_BOND_REPAYMENT_FULL", "OPERATION_TYPE_TAX", "OPERATION_TYPE_DIVIDEND_TAX",
              "OPERATION_TYPE_COUPON_TAX", "OPERATION_TYPE_TAX_CORRECTION", "OPERATION_TYPE_BENEFIT_TAX",
              "OPERATION_TYPE_CASH_FEE", "OPERATION_TYPE_OVERNIGHT", "OPERATION_TYPE_OVERNIGHT_INCOME",
              "OPERATION_TYPE_OVERNIGHT_COMMISSION", "OPERATION_TYPE_INPUT_MARGIN", "OPERATION_TYPE_OUTPUT_MARGIN"}


def day_end(day):
    return utc_text(datetime.combine(date.fromisoformat(day), time.max, MOSCOW).isoformat())


def quantity(row):
    return abs(Decimal(row.get("quantityDone") or row.get("quantity") or 0))


def transfer_legs(rows, accounts):
    """Normalize only reciprocal broker entries with an unambiguous date and book value."""
    groups, legs = defaultdict(list), {}
    for row in rows:
        if row["type"]!=IIS_TRANSFER or row["state"]!=EXECUTED or not security_terms(row) or not cash_terms(row):
            continue
        groups[(calendar_date(row["date"]),security_terms(row),cash_terms(row))].append(row)
    for group in groups.values():
        if len(group)!=2:
            continue
        origin, target = sorted(group,key=lambda row:Decimal(row["payment"]["value"]))
        if (accounts.get(origin["account"])!="ACCOUNT_TYPE_TINKOFF_IIS" or accounts.get(target["account"])!="ACCOUNT_TYPE_TINKOFF"
                or origin["date"]>target["date"]
                or not Decimal(origin["payment"]["value"])<0<Decimal(target["payment"]["value"])):
            continue
        parent = f"iis-transfer:{origin['key']}"
        legs[origin["key"]] = origin | {"type":"OPERATION_TYPE_OUTPUT_SECURITIES","parentOperationId":parent}
        legs[target["key"]] = target | {"type":"OPERATION_TYPE_INPUT_SECURITIES","parentOperationId":parent}
    return legs


def uid(row):
    return row.get("instrumentUid") or row.get("figi")


def security_terms(row):
    return (uid(row), quantity(row)) if uid(row) and quantity(row) else None


def cash_terms(row):
    payment = row.get("payment")
    return (payment["currency"], abs(Decimal(payment["value"]))) if payment and Decimal(payment["value"]) else None


def resolve_pairs(operations, outbound, inbound, terms):
    sent = [row for row in operations if row["type"] in outbound and row["state"] == EXECUTED]
    received = [row for row in operations if row["type"] in inbound and row["state"] == EXECUTED]
    candidates = {}
    used = defaultdict(int)
    for origin in sent:
        identity = terms(origin)
        if identity is None:
            continue
        matches = [target for target in received if target["account"] != origin["account"]
                   and origin["date"] <= target["date"] and identity == terms(target)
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


def ordered_transfers(rows, pairs):
    yielded = set()
    for row in rows:
        if row["key"] in yielded:
            continue
        partner = pairs.get(row["key"])
        if row["type"] in SECURITY_IN | INPUTS and partner and partner["date"] == row["date"] and partner["key"] not in yielded:
            yield partner
            yielded.add(partner["key"])
        yield row
        yielded.add(row["key"])


class Reconstruction:
    def __init__(self, accounts, scope, rows, observations, coverage):
        self.accounts = {entry["id"]: entry for entry in accounts}
        self.scope = scope
        self.selected = set(self.accounts) if scope in {"all", None} else {scope}
        self.observations = observations
        self.coverage = coverage
        self.pairs = resolve_pairs(rows, SECURITY_OUT, SECURITY_IN, security_terms)
        self.cash_pairs = resolve_pairs(rows, OUTPUTS, INPUTS, cash_terms)
        self.fifo = FifoBook()
        self.cash = defaultdict(lambda: defaultdict(Decimal))
        self.holdings = defaultdict(lambda: defaultdict(Decimal))
        self.valuation_gaps = defaultdict(set)
        self.fifo_gaps = set()
        self.in_transit = set()
        self.cash_in_transit = set()
        self.flows = []
        self.realized = []
        self.linked_fees = self._fees(rows)
        self.trade_keys = {row["key"] for row in rows if row["type"] in BUYS | SELLS and row["state"] == EXECUTED
                           and row.get("commission")}

    @staticmethod
    def _fees(rows):
        result = defaultdict(list)
        for row in rows:
            if row.get("feeParentKey") is not None:
                result[row["feeParentKey"]].append(row)
        return result

    def apply(self, row):
        if row["state"] != EXECUTED or row["account"] not in self.accounts:
            return
        account, kind, day = row["account"], row["type"], calendar_date(row["date"])
        gaps = self.valuation_gaps[account]
        known_gaps = len(gaps)
        self._apply_operation(row, account, kind, day)
        if account in self.selected and len(gaps) > known_gaps:
            self.flows.append({"date": day, "amount": None, "reason": "unverified_operation"})

    def _apply_operation(self, row, account, kind, day):
        if kind in SECURITY_IN or kind in SECURITY_OUT:
            self._transfer(row, account, kind, day)
            return
        payment = row.get("payment")
        duplicate = row.get("commissionDuplicate") and row.get("feeParentKey") in self.trade_keys
        if payment:
            if not duplicate:
                self.cash[account][payment["currency"]] += Decimal(payment["value"])
        elif kind in BUYS | SELLS | INPUTS | OUTPUTS | OTHER_CASH | FEES:
            self.valuation_gaps[account].add("missing_cash_amount")
        if kind in BUYS or kind in SELLS:
            self._trade(row, account, kind, day)
        elif kind in INPUTS or kind in OUTPUTS:
            if account in self.selected:
                self._cash_transfer(row, payment, day)
        elif kind in SECURITY_UNKNOWN or kind not in OTHER_CASH | FEES:
            self.valuation_gaps[account].add("unclassified_operation")
        if kind in REPAYMENTS:
            self._repayment(row, account, kind, day)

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

    def _cash_transfer(self, row, payment, day):
        counterpart = self.cash_pairs.get(row["key"])
        if counterpart is None or counterpart["account"] not in self.selected:
            self._cash_flow(payment, day)
        elif row["type"] in OUTPUTS:
            self.cash_in_transit.add(row["key"])
        else:
            self.cash_in_transit.discard(counterpart["key"])

    def _trade(self, row, account, kind, day):
        instrument, total = uid(row), quantity(row)
        if not instrument or not total:
            self.valuation_gaps[account].add("missing_trade_quantity")
            return
        metadata = self.observations.get("metadata",{}).get(instrument,{})
        instrument_type = row.get("instrumentType") or metadata.get("kind","")
        if instrument_type.lower()=="currency":
            self._currency_trade(row,account,kind,metadata)
            return
        if instrument_type.lower() in {"futures", "futures_contract"}:
            self.valuation_gaps[account].add("unsupported_trade_units")
            return
        buy = kind in BUYS
        self.holdings[account][instrument] += total if buy else -total
        commission = row.get("commission")
        fees = self.linked_fees[row["key"]]
        if commission:
            self.cash[account][commission["currency"]] -= abs(Decimal(commission["value"]))
        if not self._confirmed_basis(account, instrument, row["date"]):
            return
        try:
            payments = abs(self._convert(row.get("payment"), day))
            fee = -sum((self._convert(item["payment"], calendar_date(item["date"])) for item in fees
                        if not item["commissionDuplicate"]), ZERO)
            if commission:
                fee += abs(self._convert(commission, day))
            if buy:
                self.fifo.buy(account, instrument, total, payments + fee, day)
            else:
                result = self.fifo.sell(account, instrument, total, payments, fee)
                self.realized.append({"account": account, "instrument": instrument, "date": day, "value": decimal_text(result)})
        except IncompleteValuation:
            self.fifo_gaps.add((account, instrument))

    def _currency_trade(self,row,account,kind,metadata):
        base = metadata.get("isoCurrencyName", "")
        settlement = metadata.get("currency")
        payment, fee = row.get("payment"),row.get("commission")
        raw = row.get("quantityDone")
        executed = Decimal(raw) if raw is not None else sum((Decimal(trade.get("quantity",0)) for trade in row.get("trades",[])),ZERO)
        direction = 1 if kind in BUYS else -1
        if (not CURRENCY.fullmatch(base) or not payment or payment["currency"]!=settlement or base==settlement
                or executed<=0 or Decimal(payment["value"])*direction>=0):
            self.valuation_gaps[account].add("currency_trade_unverified")
            return
        self.cash[account][base] += direction*executed
        if fee:
            self.cash[account][fee["currency"]] -= abs(Decimal(fee["value"]))

    def _repayment(self, row, account, kind, day):
        instrument = uid(row)
        if not instrument:
            self.valuation_gaps[account].add("missing_instrument")
            return
        full = kind == "OPERATION_TYPE_BOND_REPAYMENT_FULL"
        units = self.holdings[account][instrument]
        if full:
            self.holdings[account][instrument] = ZERO
        if not self._confirmed_basis(account, instrument, row["date"]):
            return
        try:
            payment = self._convert(row.get("payment"), day)
            if full:
                result = self.fifo.sell(account, instrument, units, payment)
            else:
                result = self.fifo.return_principal(account, instrument, payment)
            if full or result:
                self.realized.append({"account": account, "instrument": instrument, "date": day,
                                      "value": decimal_text(result)})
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
            if outgoing:
                if self._confirmed_basis(account, instrument, row["date"]):
                    try:
                        self.fifo.withdraw(account, instrument, total)
                    except IncompleteValuation:
                        self.fifo_gaps.add((account, instrument))
            else:
                self.fifo_gaps.add((account, instrument))
            if account in self.selected:
                if self.scope in (None, "all"):
                    self.flows.append({"date": day, "amount": None, "reason": "unverified_security_transfer"})
                else:
                    self._security_flow(instrument, -total if outgoing else total, day)
            return
        origin, destination = (row, partner) if outgoing else (partner, row)
        transit = f"transfer:{origin['key']}"
        try:
            if not self._confirmed_basis(origin["account"], instrument, origin["date"]) or (
                not outgoing and not self._confirmed_basis(destination["account"], instrument, destination["date"])
            ):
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
            self._security_flow(instrument, -total if outgoing else total, day)

    def _security_flow(self, instrument, units, day):
        current = date.fromisoformat(day)
        for offset in range(1, 11):
            prior = (current - timedelta(days=offset)).isoformat()
            quote = self.observations["quotes"].get((instrument, prior))
            if quote:
                try:
                    amount = value_position(self.observations, instrument, units, day, quote=quote)
                except IncompleteValuation:
                    break
                self.flows.append({"date": day, "amount": decimal_text(amount)})
                return
        self.flows.append({"date": day, "amount": None, "reason": "transfer_market_value_unconfirmed"})

    def _confirmed_basis(self, account, instrument, timestamp):
        if not confirmed_to(self.accounts[account], timestamp, self.coverage.get(account, ())):
            self.fifo_gaps.add((account, instrument))
        return (account, instrument) not in self.fifo_gaps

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
        if self.cash_in_transit:
            return {"reason": "cash_in_transit"}
        return {"cash": {key: decimal_text(value) for key, value in cash.items() if value},
                "holdings": {key: decimal_text(value) for key, value in holdings.items() if value},
                "carry": calendar.get(day, {}).get("open") is False}


def active_on(account, day):
    opened, closed = account.get("openedAt"), account.get("closedAt")
    if not opened or calendar_date(opened) > day:
        return False
    return account.get("status") != "ACCOUNT_STATUS_CLOSED" or not closed or calendar_date(closed) >= day


def confirmed_through(account, day, ranges):
    return confirmed_to(account, day_end(day), ranges)


def confirmed_to(account, target, ranges):
    opened = account.get("openedAt")
    if not opened:
        return False
    start = utc_text(opened)
    if account.get("status") == "ACCOUNT_STATUS_CLOSED" and account.get("closedAt"):
        target = min(target, utc_text(account["closedAt"]))
    covered = start
    for first, last in sorted(ranges):
        if first <= covered <= last:
            covered = max(covered, last)
        if covered >= target:
            return True
    return False


def reconstruct(scope, period, data, observations, *, extra_days=()):
    legs = transfer_legs(data["operations"],{account["id"]:account["type"] for account in data["accounts"]})
    rows = [legs.get(row["key"],row) for row in data["operations"]]
    state = Reconstruction(data["accounts"], scope, rows, observations, data["coverage"])
    first, last = map(date.fromisoformat, period)
    requested_days = {(first + timedelta(days=offset)).isoformat() for offset in range((last - first).days + 1)}
    pending = iter(ordered_transfers(rows, state.pairs | state.cash_pairs))
    next_row = next(pending, None)
    days = {}
    for day in sorted(requested_days.union(extra_days)):
        until = day_end(day)
        while next_row and next_row["date"] <= until:
            state.apply(next_row)
            next_row = next(pending, None)
        days[day] = state.capture(day, data["coverage"], observations.get("calendar", {}))
    return {"days": days, "flows": [flow for flow in state.flows if period[0] <= flow["date"] <= period[1]],
            "realized": [row for row in state.realized if row["account"] in state.selected
                         and period[0] <= row["date"] <= period[1]],
            "pairedIisTransfers": legs.keys(),
            "incompleteBasis": sorted(pair for pair in state.fifo_gaps if pair[0] in state.selected)}
