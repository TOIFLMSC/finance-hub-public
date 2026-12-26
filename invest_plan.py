"""Buy-only allocation over aggregate holdings. All amounts are in RUB."""

from collections import defaultdict
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR
from decimal import Decimal as D

from invest_client import InvestError, decimal_text
from invest_timeline import (
    BUYS,
    EXECUTED,
    FEES,
    INPUTS,
    OUTPUTS,
    SELLS,
    cash_terms,
    resolve_pairs,
)

PENNY = D(".01")
ZERO = D(0)
CAP = D(400000)
SCALE = 1000000
ROLES = ("iis", "funds", "stocks")


def check(condition, code="unverified"):
    if not condition:
        raise InvestError(code)


def rub(value):
    return decimal_text(D(value).quantize(PENNY))


def validate(seed):
    accounts = seed["accounts"]
    check(set(accounts) >= set(ROLES) and len(set(accounts.values())) == len(accounts) and all(accounts.values()))
    ids = set()
    for group in seed["groups"]:
        check(type(group["weight"]) is int and group["weight"] >= 0 and group["name"])
        assets = group["assets"]
        check(len({a["kind"] for a in assets}) == 1 and any(a["buy"] for a in assets))
        for a in assets:
            check(
                a["kind"] in ("share", "bond", "etf")
                and a["uid"] not in ids
                and a["uid"]
                and a["ticker"]
                and a["board"]
                and type(a["buy"]) is bool
            )
            ids.add(a["uid"])
    check(ids and sum(g["weight"] for g in seed["groups"]) > 0)


def percentages(weights):
    total = sum(weights)
    split = [divmod(w * SCALE, total) for w in weights]
    result = [v for v, _ in split]
    for i in sorted(range(len(split)), key=lambda j: -split[j][1])[: SCALE - sum(result)]:
        result[i] += 1
    return result


def money(item):
    check(item and item["currency"] == "RUB", "valuation")
    return D(item["value"])


def cash(detail):
    bal = detail.get("balances")
    check(bal and bal["state"] == "ready", "balance")
    gross = sum((D(r["quantity"]) for r in detail["positions"] if r.get("ticker") == "RUB000UTSTOM"), ZERO)
    reported, blocked = [
        sum((money(r) for r in bal[k] if r["currency"] == "RUB"), ZERO) for k in ("money", "blocked")
    ]
    check(gross >= blocked >= 0 and min(abs(gross - reported), abs(gross - reported - blocked)) < PENNY, "balance")
    return gross, gross - blocked


def budgets(accounts, rows, baseline, year):
    """Replay the broker ledger, never the delta between two portfolio totals."""

    def member(row):
        periods = baseline.get("membership", {}).get(row["account"])
        return periods is None or any(
            start < row["date"] and (end is None or row["date"] <= end) for start, end in periods
        )

    transfers = [r for r in rows if member(r)]
    pairs = resolve_pairs(transfers, OUTPUTS, INPUTS, cash_terms)
    data = {
        key: {"available": ZERO, "deposit": ZERO, "net": ZERO, "annual": ZERO, "date": None} for key in accounts
    }
    outs = [
        (r["account"], cash_terms(r), datetime.fromisoformat(r["date"]))
        for r in transfers
        if r["type"] in OUTPUTS and r["state"] == EXECUTED
    ]
    for r in rows:
        if r["state"] != EXECUTED:
            continue
        k = r["account"]
        if k not in data or not member(r):
            continue
        info = data[k]
        kind = r["type"]
        payment = r.get("payment")
        after = r["date"] > baseline.get("cutoffs", {}).get(k, baseline["start"])
        if not payment or payment["currency"] != "RUB":
            check(not (after and not payment and kind in INPUTS | OUTPUTS | BUYS | SELLS | FEES), "ledger")
            continue
        amt = money(payment)
        external = kind in INPUTS and r["key"] not in pairs
        if external and (after or r["date"] >= year):
            check(
                not any(
                    other != k
                    and terms == cash_terms(r)
                    and abs((datetime.fromisoformat(r["date"]) - when).total_seconds()) <= 86400
                    for other, terms, when in outs
                ),
                "ambiguous",
            )
        if external and r["date"] >= year:
            check(amt >= 0, "ledger")
            info["annual"] += amt
        if not after or r.get("commissionDuplicate"):
            continue
        if kind in BUYS | SELLS and r.get("commission"):
            amt -= abs(money(r["commission"]))
        info["net"] += amt
        if external and amt > 0:
            info["deposit"] = amt
            info["available"] += amt
            info["date"] = r["date"]
        elif amt < 0:
            info["available"] = max(ZERO, info["available"] + amt)
    for k, detail in accounts.items():
        gross, free = cash(detail)
        info = data[k]
        check(abs(gross - D(baseline["cash"][k]) - info["net"]) < PENNY, "balance")
        info["budget"] = min(free, info["available"])
    return data


def observations(seed, details):
    values = defaultdict(lambda: defaultdict(lambda: ZERO))
    total = ZERO
    lookup = {a["uid"]: a for g in seed["groups"] for a in g["assets"]}
    for role, key in seed["accounts"].items():
        d = details[key]
        check(
            d["id"] == key
            and d["state"] == "ready"
            and d["status"] == "ACCOUNT_STATUS_OPEN"
            and d["type"]
            == (
                "ACCOUNT_TYPE_TINKOFF_IIS" if role == "iis" or role.startswith("iis+") else "ACCOUNT_TYPE_TINKOFF"
            ),
            "account",
        )
        total += money(d["total"])
        subtotal = ZERO
        for r in d["positions"]:
            qty = D(r["quantity"])
            if not qty:
                continue
            check(qty > 0, "valuation")
            value = money(r.get("currentPrice"))
            if r["instrumentType"] == "bond":
                value += money(r.get("currentNkd"))
            check(value > 0, "valuation")
            subtotal += qty * value
            uid = r.get("instrumentUid")
            asset = lookup.get(uid)
            if asset:
                check(
                    (asset["ticker"], asset["board"], asset["kind"])
                    == (r.get("ticker"), r.get("classCode"), r["instrumentType"]),
                    "identity",
                )
                values[uid][role] += qty * value
            else:
                check(not any(a["ticker"] == r.get("ticker") for a in lookup.values()), "identity")
        # Broker aggregates and individual RUB marks may round independently.
        # Bound the discrepancy per non-zero position and absolutely, without
        # relaxing reconciliation of spendable cash or journal entries.
        count = sum(bool(D(r["quantity"])) for r in d["positions"])
        tolerance = min(D("0.25"), PENNY * (count + 1) / 2)
        check(abs(subtotal - money(d["total"])) <= tolerance, "valuation")
    check(total > 0, "valuation")
    return total, values


def permitted(kind, role, year, priority):
    if kind == "bond":
        return role == "iis" or (role == "funds" and year is not None and year >= CAP and not priority)
    return role == ("funds" if kind == "etf" else "stocks")


def allocate(groups, weights, total, values, role, budget, year, quotes, rate, priority=False, accounts=None):
    """Use remaining aggregate shortfall first. Batch cheap lots up to the next tie."""
    result = []
    candidates = []
    for i, (g, w) in enumerate(zip(groups, weights, strict=True)):
        assets = g["assets"]
        held = [sum((values.get(a["uid"], {}).get(k, ZERO) for a in assets), ZERO) for k in (accounts or ROLES)]
        target = total * w / sum(weights)
        gap = target - sum(held)
        kind = assets[0]["kind"]
        eligible = accounts[role] == g["route"] if g.get("route") else permitted(kind, role, year, priority)
        reason = "met" if gap <= 0 else ("other" if not eligible else "lot")
        if kind == "bond" and role == "funds" and not eligible and gap > 0 and not g.get("route"):
            reason = "priority" if priority else "threshold"
        row = {
            "name": g["name"],
            "tickers": [a["ticker"] for a in assets],
            "kind": kind,
            "index": i,
            "held": list(map(rub, held)),
            "value": rub(sum(held)),
            "target": rub(target),
            "gap": rub(max(ZERO, gap)),
            "reason": reason,
            "orders": [],
            "cost": ZERO,
            "added": ZERO,
        }
        result.append(row)
        if not eligible or gap <= 0:
            continue
        buys = [a for a in assets if a["buy"]]
        for a in buys:
            cap = target / len(buys) - sum(values.get(a["uid"], {}).values()) if len(buys) > 1 else gap
            if cap <= 0:
                continue
            q = quotes.get(a["uid"])
            if not q:
                row["reason"] = "quote"
                continue
            candidates.append({"row": row, "asset": a, "q": q, "gap": gap, "cap": cap, "count": 0})

    def fee(c):
        return (c * rate).quantize(PENNY, rounding=ROUND_CEILING)

    cost = ZERO
    while True:
        options = []
        for k in candidates:
            r, q = k["row"], k["q"]
            ask, mark = q["cost"], q["mark"]
            limit = min(
                q["volume"] - k["count"],
                int((k["gap"] - r["cost"]) / ask),
                int((k["gap"] - r["added"]) / mark),
                int(k["cap"] / max(ask, mark)) - k["count"],
            )
            if limit < 1 or cost + ask + fee(cost + ask) > budget:
                continue
            options.append((k["gap"] - r["added"], k["cap"] - mark * k["count"], limit, k))
        if not options:
            break
        use_moves = all(t[3]["q"].get("change") is not None for t in options)
        options.sort(key=lambda t: (-t[0], -t[1], t[3]["q"]["change"] if use_moves else 0, t[3]["row"]["index"]))
        remaining, _, n, k = options[0]
        r, q = k["row"], k["q"]
        if len(options) > 1:
            n = min(n, max(1, int((remaining - options[1][0]) / q["mark"])))
        n = min(n, int(((budget.quantize(PENNY, rounding=ROUND_FLOOR) / (1 + rate)) - cost) / q["cost"]))
        n = max(1, n)
        low, high = 1, n
        while low < high:
            mid = (low + high + 1) // 2
            spend = cost + mid * q["cost"]
            if spend + fee(spend) <= budget:
                low = mid
            else:
                high = mid - 1
        n = low
        k["count"] += n
        cost += n * q["cost"]
        r["cost"] += n * q["cost"]
        r["added"] += n * q["mark"]
    orders = []
    for k in candidates:
        r, a, q, n = k["row"], k["asset"], k["q"], k["count"]
        if not n:
            continue
        order = {
            "uid": a["uid"],
            "ticker": a["ticker"],
            "kind": a["kind"],
            "lots": n,
            "lot": q["lot"],
            "quantity": n * q["lot"],
            "limit": decimal_text(q["limit"]),
            "clean": decimal_text(q["clean"]),
            "nkd": decimal_text(q["nkd"]),
            "amount": decimal_text(q["cost"] * n),
            "change": decimal_text(q["change"]) if q.get("change") is not None else None,
        }
        r["orders"].append(order)
        r["reason"] = None
        orders.append(order)
    for r in result:
        r["cost"] = rub(r["cost"])
        r["after"] = rub(D(r["value"]) + r.pop("added"))
    result.sort(key=lambda r: (not r["orders"], -D(r["gap"])))
    return {
        "rows": result,
        "orders": orders,
        "total": rub(total),
        "budget": rub(budget),
        "cost": rub(cost),
        "fee": rub(fee(cost)),
        "left": rub(budget - cost - fee(cost)),
        "annual": rub(year) if year is not None else None,
    }
