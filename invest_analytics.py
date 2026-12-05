"""Deterministic investment valuations, cost basis, and returns."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from functools import reduce
from math import gcd

from invest_client import decimal_text

ZERO = Decimal(0)
ONE = Decimal(1)
RATE_PRECISION = Decimal("0.0000000001")
ROOT_PRECISION = Decimal("1e-32")


class IncompleteValuation(Exception):
    pass


def tagged(value=None, reason=None):
    return {"value": decimal_text(value) if value is not None else None, "reason": reason}


def rates_at(observations, currency, day):
    if currency == "RUB":
        return ONE
    rate = observations.get("fx", {}).get((currency, day))
    if rate and Decimal(rate["nominal"]) > 0 and Decimal(rate["value"]) > 0:
        return Decimal(rate["value"]) / Decimal(rate["nominal"])
    raise IncompleteValuation("missing_fx")


def value_position(observations, uid, quantity, day, *, quote=None):
    if quote is None:
        quote = observations["quotes"].get((uid, day))
    if quote is None:
        raise IncompleteValuation("missing_quote")
    value = Decimal(quote["close"])
    currency = quote.get("currency")
    if quote.get("unit") == "points":
        bond = observations.get("bonds", {}).get((uid, day))
        if not bond or not bond.get("nominal") or not bond.get("aci"):
            raise IncompleteValuation("missing_bond_terms")
        if bond["nominal"]["currency"] != bond["aci"]["currency"]:
            raise IncompleteValuation("incompatible_bond_currency")
        value = value / 100 * Decimal(bond["nominal"]["value"]) + Decimal(bond["aci"]["value"])
        currency = bond["nominal"]["currency"]
    elif quote.get("unit") != "money":
        raise IncompleteValuation("undefined_quote_unit")
    if not currency:
        raise IncompleteValuation("unknown_quote_currency")
    return Decimal(quantity) * value * rates_at(observations, currency, day)


def build_valuation_series(scope, period, observations):
    start, end = map(date.fromisoformat, period)
    points = []
    for offset in range((end - start).days + 1):
        day = (start + timedelta(days=offset)).isoformat()
        source = observations["days"].get(day)
        if source is None or source.get("reason"):
            points.append({"date": day, "value": None, "reason": source.get("reason") if source else "missing_history"})
            continue
        carried = False
        cash, holdings, unknown_cash, unpriced = {},{},{},{}
        for currency,value in source["cash"].items():
            if not Decimal(value):
                continue
            try:
                cash[currency]=Decimal(value)*rates_at(observations,currency,day)
            except IncompleteValuation as error:
                unknown_cash[currency]=str(error)
        for uid,value in source["holdings"].items():
            if not Decimal(value):
                continue
            try:
                quote, prior = closing_quote(observations, uid, day)
                if quote is None:
                    raise IncompleteValuation("missing_quote")
                carried |= prior
                holdings[uid] = value_position(observations, uid, value, day, quote=quote)
            except IncompleteValuation as error:
                unpriced[uid]=str(error)
        total_cash = sum(cash.values(), ZERO)
        total=decimal_text(total_cash+sum(holdings.values(),ZERO))
        first_gap=next(iter([*unknown_cash.values(),*unpriced.values()]),None)
        point={"date":day,"value":None if first_gap else total,"cash":decimal_text(total_cash),
               "cashByCurrency":{key:decimal_text(v) for key,v in cash.items()},
               "positions":{uid:decimal_text(v) for uid,v in holdings.items()},"reason":first_gap,
               "state":"partial" if first_gap else "closed_session" if carried else "observed"}
        if first_gap:
            point.update(confirmedSubtotal=total if cash or holdings else None,unpriced=unpriced,unknownCash=unknown_cash)
        points.append(point)
    first = next((point["date"] for point in points if point["value"] is not None), None)
    return {"scope": scope, "points": points, "firstReliable": first}


def closing_quote(observations, uid, day):
    quote = observations["quotes"].get((uid, day))
    if quote is not None or uid not in observations.get("moexAssets", ()):
        return quote, False
    current = date.fromisoformat(day)
    calendar = observations.get("calendar", {})
    for _ in range(10):
        if calendar.get(current.isoformat(), {}).get("open") is not False:
            break
        current -= timedelta(days=1)
        quote = observations["quotes"].get((uid, current.isoformat()))
        if quote is not None:
            return quote, True
    return None, False


def _evaluate(terms, value):
    return sum((coefficient * value**exponent if exponent else coefficient
                for exponent, coefficient in terms), ZERO)


def _normalize(terms):
    first = terms[0][0]
    scale = max(abs(coefficient) for _, coefficient in terms)
    return [(exponent - first, coefficient / scale) for exponent, coefficient in terms]


def _root_between(terms, low, high):
    baseline = _evaluate(terms, low)
    for _ in range(128):
        middle = (low + high) / 2
        current = _evaluate(terms, middle)
        if not current or high - low < ROOT_PRECISION:
            return middle
        if (current > 0) == (baseline > 0):
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _unit_roots(terms):
    if len(terms) < 2:
        return []
    terms = _normalize(terms)
    variations = sum((current > 0) != (previous > 0)
                     for (_, current), (_, previous) in zip(terms[1:], terms))
    inner = []
    if variations > 1:
        derivative = [(exponent - 1, coefficient * exponent) for exponent, coefficient in terms if exponent]
        inner = [root for root in _unit_roots(derivative) if ZERO < root < ONE]
    bounds = [ZERO, *inner, ONE]
    values = [_evaluate(terms, bound) for bound in bounds]
    roots = [bound for bound, value in zip(bounds[1:], values[1:]) if abs(value) <= ROOT_PRECISION]
    roots.extend(_root_between(terms, lo, hi)
                 for lo, hi, fa, fb in zip(bounds, bounds[1:], values, values[1:])
                 if abs(fa) > ROOT_PRECISION and abs(fb) > ROOT_PRECISION and (fa > 0) != (fb > 0))
    return sorted(roots)


def xirr(flows):
    totals = defaultdict(Decimal)
    for day, value in flows:
        totals[date.fromisoformat(day)] += Decimal(value)
    cash = sorted((day, value) for day, value in totals.items() if value)
    if len(cash) < 2 or not any(value < 0 for _, value in cash) or not any(value > 0 for _, value in cash):
        return tagged(reason="no_root")
    changes = sum((current > 0) != (previous > 0) for (_, current), (_, previous) in zip(cash[1:], cash))
    if changes > 1 and len(cash) > 48:
        return tagged(reason="unresolved_xirr_roots")
    step = reduce(gcd, ((day - cash[0][0]).days for day, _ in cash))
    with localcontext() as context:
        context.prec = 44
        terms = [((day - cash[0][0]).days // step, value) for day, value in cash]
        degree = terms[-1][0]
        roots = _unit_roots(terms)
        inverse = _unit_roots([(degree - exponent, value) for exponent, value in reversed(terms)])
        causes = len(roots) + len([root for root in inverse if root < ONE - ROOT_PRECISION])
        if causes != 1:
            return tagged(reason="multiple_roots" if causes > 1 else "no_root")
        root = roots[0] if roots else ONE / inverse[0]
        rate = (root ** (-Decimal(365) / step) - ONE) * 100
        if abs(rate) >= Decimal("1e20"):
            return tagged(reason="rate_out_of_range")
        return tagged(rate.quantize(RATE_PRECISION))


def calculate_returns(series, flows):
    points = series["points"]
    if len(points) < 2 or points[0]["value"] is None or points[-1]["value"] is None:
        unavailable = tagged(reason="incomplete_valuation")
        return {"profit": None, "profitReason": "incomplete_valuation", "xirr": unavailable, "twr": unavailable}
    if any(flow.get("amount") is None for flow in flows):
        unavailable = tagged(reason="unverified_flow")
        return {"profit": None, "profitReason": "unverified_flow", "xirr": unavailable, "twr": unavailable}
    first, last = points[0], points[-1]
    opening, closing = Decimal(first["value"]), Decimal(last["value"])
    ordered = sorted(flows, key=lambda flow: flow["date"])
    net = sum((Decimal(flow["amount"]) for flow in ordered), ZERO)
    irr = xirr([(first["date"], -opening), *[(flow["date"], -Decimal(flow["amount"])) for flow in ordered],
                (last["date"], closing)])
    twr = (time_weighted(opening, closing, ordered) if all(point["value"] is not None for point in points)
           else tagged(reason="incomplete_valuation"))
    return {"profit": decimal_text(closing - opening - net), "profitReason": None, "xirr": irr, "twr": twr}


def time_weighted(opening, closing, flows):
    multiplier, previous = ONE, opening
    for flow in flows:
        if flow.get("before") is None or flow.get("after") is None:
            return tagged(reason="cash_flow_boundary_unknown")
        before, after = Decimal(flow["before"]), Decimal(flow["after"])
        if previous <= ZERO or before < ZERO or after <= ZERO:
            return tagged(reason="invalid_return_base")
        if after - before != Decimal(flow["amount"]):
            return tagged(reason="cash_flow_boundary_mismatch")
        multiplier *= before / previous
        previous = after
    if previous <= ZERO or closing < ZERO:
        return tagged(reason="invalid_return_base")
    return tagged(((multiplier * closing / previous - ONE) * 100).quantize(RATE_PRECISION))


@dataclass
class Lot:
    quantity: Decimal
    cost: Decimal
    opened: str


class FifoBook:
    def __init__(self):
        self.lots = defaultdict(deque)

    def buy(self, account, uid, quantity, cost, opened):
        quantity, cost = Decimal(quantity), Decimal(cost)
        if quantity <= ZERO or cost < ZERO:
            raise IncompleteValuation("invalid_lot")
        self.lots[account, uid].append(Lot(quantity, cost, opened))

    def _remove(self, account, uid, quantity):
        queue = self.lots[account, uid]
        remaining = Decimal(quantity)
        if remaining <= ZERO or sum((lot.quantity for lot in queue), ZERO) < remaining:
            raise IncompleteValuation("incomplete_cost_basis")
        selected = []
        while remaining:
            lot = queue[0]
            take = min(lot.quantity, remaining)
            basis = lot.cost if take == lot.quantity else lot.cost * take / lot.quantity
            selected.append(Lot(take, basis, lot.opened))
            lot.quantity -= take
            lot.cost -= basis
            remaining -= take
            if not lot.quantity:
                queue.popleft()
        return selected

    def transfer(self, sender, recipient, uid, quantity):
        moving = self._remove(sender, uid, quantity)
        target = self.lots[recipient, uid]
        target.extend(moving)
        self.lots[recipient, uid] = deque(sorted(target, key=lambda lot: lot.opened))

    def sell(self, account, uid, quantity, proceeds, fee=ZERO):
        sold = self._remove(account, uid, quantity)
        return Decimal(proceeds) - Decimal(fee) - sum((lot.cost for lot in sold), ZERO)

    def withdraw(self, account, uid, quantity):
        self._remove(account, uid, quantity)

    def basis(self, account, uid):
        return sum((lot.cost for lot in self.lots[account, uid]), ZERO)

    def return_principal(self, account, uid, amount):
        queue = self.lots[account, uid]
        quantity = sum((lot.quantity for lot in queue), ZERO)
        if quantity <= ZERO or amount <= ZERO:
            raise IncompleteValuation("incomplete_cost_basis")
        remaining, excess = amount, ZERO
        for index, lot in enumerate(queue):
            allocation = remaining if index == len(queue) - 1 else amount * lot.quantity / quantity
            remaining -= allocation
            recovered = min(lot.cost, allocation)
            lot.cost -= recovered
            excess += allocation - recovered
        return excess
