"""Separate posted broker payments from issuer announcements."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from invest_client import decimal_text

MOSCOW = timezone(timedelta(hours=3))
POSTED = {
    "OPERATION_TYPE_DIVIDEND": "dividend",
    "OPERATION_TYPE_COUPON": "coupon",
    "OPERATION_TYPE_BOND_REPAYMENT": "amortization",
    "OPERATION_TYPE_BOND_REPAYMENT_FULL": "redemption",
    "OPERATION_TYPE_DIVIDEND_TAX": "tax",
    "OPERATION_TYPE_COUPON_TAX": "tax",
    "OPERATION_TYPE_TAX_CORRECTION": "tax",
    "OPERATION_TYPE_TAX": "tax",
}
REGULAR = {"dividend", "coupon"}


def calendar_date(timestamp):
    point = datetime.fromisoformat(timestamp)
    return point.astimezone(MOSCOW).date().isoformat() if point.tzinfo else point.date().isoformat()


def build_payout_calendar(scope, period, operations, issuer_events, *, holdings=None):
    start, end = period
    posted = []
    accounted = set()
    regular_totals, tax_totals = defaultdict(Decimal), defaultdict(Decimal)
    for item in operations:
        kind = POSTED.get(item["type"])
        if kind is None or item["state"] != "OPERATION_STATE_EXECUTED":
            continue
        if scope not in ("all", None) and item.get("account") != scope:
            continue
        day = calendar_date(item["date"])
        if not start <= day <= end:
            continue
        key = item.get("key")
        if key is not None:
            if key in accounted:
                continue
            accounted.add(key)
        amount = item.get("payment")
        if amount and kind in REGULAR:
            regular_totals[amount["currency"]] += Decimal(amount["value"])
        elif amount and kind == "tax":
            tax_totals[amount["currency"]] += Decimal(amount["value"])
        posted.append({"key": key, "date": day, "kind": kind, "amount": amount,
                       "account": item.get("account"), "instrument": item.get("instrumentUid"),
                       "label": item.get("ticker") or item.get("name"), "source": "broker_journal"})
    confirmed_occurrences = {(row["instrument"], row["kind"], row["date"])
                             for row in posted if row["instrument"] and row["kind"] in REGULAR}
    announced = []
    for event in issuer_events:
        day = calendar_date(event["time"])
        if not start <= day <= end:
            continue
        rights = calendar_date(event["rightsTime"]) if event.get("rightsTime") else None
        snapshot = (holdings or {}).get(rights, {}).get("holdings")
        units = Decimal(snapshot.get(event.get("instrument"), "0")) if snapshot is not None else None
        if units == 0:
            continue
        amount = event.get("amount")
        expected = {"value": decimal_text(Decimal(amount["value"]) * units), "currency": amount["currency"]} if (
            units is not None and units > 0 and amount and event.get("status") == "announced"
        ) else None
        announced.append(event | {"date": day, "rightsDate": rights, "estimate": expected,
                                  "matchedPostedDate": (event.get("instrument"), event.get("kind"), day) in confirmed_occurrences})
    return {"scope": scope, "posted": sorted(posted, key=lambda row: row["date"]),
            "announced": sorted(announced, key=lambda row: row["date"]),
            "regularTotals": {key: decimal_text(value) for key, value in regular_totals.items()},
            "taxTotals": {key: decimal_text(value) for key, value in tax_totals.items()}}
