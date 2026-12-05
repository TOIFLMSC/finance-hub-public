"""Read lightweight investment dashboard data from the local broker observations."""

import json
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from invest_client import InvestError, decimal_text, utc_text
from invest_payouts import MOSCOW, POSTED, REGULAR, build_payout_calendar, calendar_date
from invest_sync import SUPPORTED_TYPES

SECTORS = {"financial":"Финансы", "energy":"Энергетика", "materials":"Материалы",
           "industrials":"Промышленность", "it":"Технологии", "telecom":"Связь",
           "health_care":"Здравоохранение", "consumer":"Потребительский сектор",
           "utilities":"Коммунальные услуги", "real_estate":"Недвижимость", "government":"Государство"}


def shift_month(first, months):
    year, month = divmod(first.year * 12 + first.month - 1 + months, 12)
    return first.replace(year=year, month=month + 1, day=1)


def local_date_time(day):
    return utc_text(datetime.combine(day, time.min, MOSCOW).isoformat())


def window_coverage(accounts, coverage, first, last):
    begin = local_date_time(first)
    end = utc_text(datetime.combine(last, time.max, MOSCOW).isoformat())
    states = []
    for account in accounts:
        opened = account.get("openedAt")
        if not opened:
            states.append("unconfirmed")
            continue
        start = max(begin, utc_text(opened))
        closed = account.get("closedAt") if account.get("status") == "ACCOUNT_STATUS_CLOSED" else None
        stop = min(end, utc_text(closed)) if closed else end
        if start >= stop:
            continue
        until = start
        overlap = False
        for lower, upper in coverage.get(account["id"], ()):
            overlap |= lower < stop and upper >= start
            after = utc_text((datetime.fromisoformat(until) + timedelta(microseconds=1)).isoformat())
            if lower <= after:
                until = max(until, upper)
            if until >= stop:
                break
        states.append("complete" if until >= stop else "partial" if overlap else "unconfirmed")
    if states and all(state == "complete" for state in states):
        return "complete"
    if any(state != "unconfirmed" for state in states):
        return "partial"
    return "unconfirmed" if states else "inactive"


def monthly_activity(accounts, coverage, first, last, posted):
    totals = defaultdict(lambda: defaultdict(lambda: defaultdict(Decimal)))
    unknown = defaultdict(set)
    for payment in posted:
        amount = payment["amount"]
        key = payment["date"][:7]
        if amount:
            monthly = totals[key][payment["kind"]]
            monthly[amount["currency"]] += Decimal(amount["value"])
        else:
            unknown[key].add(payment["kind"])
    month = first
    result = []
    while month <= last:
        following = shift_month(month, 1)
        key = month.isoformat()[:7]
        amounts = {kind: {currency: decimal_text(value) for currency, value in by_currency.items()}
                   for kind, by_currency in totals.get(key, {}).items()}
        result.append({"month":key, "coverage":window_coverage(accounts, coverage, month, min(last, following - timedelta(days=1))),
                       "totals":amounts, "unknownKinds":sorted(unknown[key])})
        month = following
    return result


def current_quantities(snapshot, accounts):
    amounts = defaultdict(Decimal)
    unavailable = set()
    latest = []
    details = snapshot.get("details", {})
    for account in accounts:
        detail = details.get(account["id"], {})
        if detail.get("state") != "ready":
            continue
        latest.append(account["id"])
        for row in detail.get("positions", ()):
            instrument, quantity = row.get("instrumentUid"), row.get("quantity")
            if not instrument or row.get("instrumentType") == "currency":
                continue
            if quantity is None:
                unavailable.add(instrument)
            else:
                amounts[instrument] += Decimal(quantity)
    positions = {key: value for key, value in amounts.items() if value > 0}
    positions.update(dict.fromkeys(unavailable))
    return positions, len(latest)

def allocation_metrics(groups, metadata):
    structure = {"classes":defaultdict(list), "sectors":defaultdict(list)}
    for key, positions in groups.items():
        instrument = metadata.get(key, {})
        kind = positions[0].get("instrumentType", "").lower()
        if kind not in {"share", "bond", "etf"}:
            continue
        sector = instrument.get("sector")
        measures = {"valuation":[], "cost":[], "priceGain":[]}
        for row in positions:
            price = row.get("currentPrice")
            base = row.get("averagePositionPrice")
            accrued = row.get("currentNkd")
            quantity = Decimal(row.get("quantity") or "0")
            comparable = row.get("quantity") is not None and quantity >= 0 and price and price["currency"] == "RUB"
            rub_accrued = accrued and accrued["currency"] == "RUB"
            bond_complete = kind != "bond" or rub_accrued
            price_value = Decimal(price["value"]) if comparable else None
            if price_value is not None and kind == "bond" and rub_accrued:
                price_value += Decimal(accrued["value"])
            measures["valuation"].append(price_value*quantity if price_value is not None and bond_complete else None)
            measures["cost"].append(Decimal(base["value"])*quantity if comparable and base and base["currency"] == "RUB" else None)
            measures["priceGain"].append(Decimal(row["expectedYield"]) if comparable and "expectedYield" in row else None)
        labels = {"key":key,"label":instrument.get("name") or instrument.get("ticker") or positions[0].get("ticker") or key}
        item = labels | {metric:sum(values) if all(value is not None for value in values) else None
                         for metric,values in measures.items()}
        structure["classes"][kind].append(item)
        sector_key = "Фонды" if kind == "etf" else SECTORS.get(sector, "Другие секторы" if sector else "Сектор неизвестен")
        structure["sectors"][sector_key].append(item)
    result = {}
    for group, buckets in structure.items():
        result[group] = {}
        for label, items in buckets.items():
            metrics = {metric:decimal_text(sum(item[metric] for item in items)) if all(item[metric] is not None for item in items)
                       else None for metric in ("valuation","cost","priceGain")}
            result[group][label] = metrics | {"instruments":[{"key":item["key"],"label":item["label"]} for item in items]}
    return result


class InvestHome:
    def __init__(self, ledger):
        self.ledger = ledger

    @staticmethod
    def _scope(db, scope):
        rows = {slot:(version,payload) for slot,version,payload in db.execute("SELECT slot,version,payload FROM invest_snapshot")}
        raw = {slot:payload for slot,(_,payload) in rows.items()}
        latest = json.loads(raw.get("latest", "{}"))
        accounts = [item for item in latest.get("accounts", ()) if item["type"] in SUPPORTED_TYPES
                    and (scope is None or item["id"] == scope)]
        if scope is not None and not accounts:
            raise InvestError("account_not_available")
        source = json.loads(raw["complete"]) if scope is None and (
            latest.get("state") == "stale" and "complete" in raw) else latest
        if scope is None and source is not latest:
            assessed = set(source.get("coverage", {}).get("counted", ())) or set(source.get("details", ()))
            by_id = {item["id"]:item for item in accounts}
            for item in source.get("accounts", ()):
                if item["type"] in SUPPORTED_TYPES and item["id"] in assessed:
                    by_id[item["id"]] = item
            accounts = list(by_id.values())
        return accounts, source, rows["latest"][0] if "latest" in rows else 0

    def held_instruments(self, scope, allowed):
        with closing(self.ledger.connect()) as db:
            accounts, source, _ = self._scope(db, scope)
            positions, _ = current_quantities(source, [item for item in accounts if item["id"] in allowed])
        return positions

    def activity(self, scope, today, *, market=True):
        last = today - timedelta(days=1)
        horizon = shift_month(today, 12)
        with closing(self.ledger.connect()) as db:
            db.execute("BEGIN")
            accounts, snapshot_source, version = self._scope(db, scope)
            default_first = today.replace(year=today.year - 2, month=1, day=1)
            first = min([default_first, *(date.fromisoformat(calendar_date(item["openedAt"])).replace(day=1)
                                           for item in accounts if item.get("openedAt"))])
            accounts_ids = {entry["id"] for entry in accounts}
            coverage = defaultdict(list)
            for account, lower, upper in db.execute("SELECT account,start,end FROM invest_operation_coverage ORDER BY start,end"):
                if account in accounts_ids:
                    coverage[account].append((lower, upper))
            quantities, snapshot_count = current_quantities(snapshot_source, accounts)
            posted = self._posted(db, accounts_ids, first, today)
            upcoming = self._upcoming(db, quantities, today, horizon)
            checks = db.execute("SELECT uid,checked FROM invest_issuer_check WHERE start<=? AND end>=?",
                                (local_date_time(today), local_date_time(horizon))).fetchall()
            checked = [at for uid, at in checks if uid in quantities]
            markets = self._market(db, snapshot_source, accounts) if market else {}
        months = monthly_activity(accounts, coverage, first, last, posted)
        active_ytd = [month for month in months if month["month"].startswith(str(today.year))
                      and month["coverage"] != "inactive"]
        ytd_rub = [Decimal(amounts["RUB"]) for month in active_ytd for amounts in month["totals"].values()
                   if "RUB" in amounts]
        ytd_complete = bool(active_ytd) and all(month["coverage"] == "complete" and not month["unknownKinds"]
                                                for month in active_ytd)
        return {"today":today.isoformat(), "through":last.isoformat(), "futureThrough":(horizon - timedelta(days=1)).isoformat(),
                "months":months, "posted":posted,
                "upcoming":upcoming, "snapshotVersion":version, "projectionAsOf":snapshot_source.get("asOf"),
                "projectionAccounts":snapshot_count,
                "issuerCoverage":{"total":len(quantities), "checked":len(checked), "oldest":min(checked, default=None)},
                "receivedYtd":{"value":decimal_text(sum(ytd_rub, Decimal(0))) if ytd_rub or ytd_complete else None,
                               "complete":ytd_complete,"active":bool(active_ytd)},
                **markets}

    def _posted(self, db, accounts, first, today):
        if not accounts:
            return []
        query_types = [kind for kind, name in POSTED.items() if name in REGULAR]
        kinds = ",".join("?" for _ in query_types)
        keys = ",".join("?" for _ in accounts)
        rows = db.execute(f"""SELECT * FROM invest_operation WHERE account IN ({keys})
            AND occurred>=? AND occurred<? AND state='OPERATION_STATE_EXECUTED' AND kind IN ({kinds})
            ORDER BY occurred,id""", (*sorted(accounts), local_date_time(first), local_date_time(today), *query_types))
        rows = tuple(self.ledger._items(db, rows))
        return build_payout_calendar(None, (first.isoformat(), (today - timedelta(days=1)).isoformat()), rows, [])["posted"]

    @staticmethod
    def _market(db, snapshot, accounts):
        groups = defaultdict(list)
        stamp = snapshot.get("asOf")
        details = snapshot.get("details", {})
        for entry in accounts:
            detail = details.get(entry["id"], {})
            if detail.get("state") != "ready":
                continue
            for position in detail.get("positions", ()):
                key = position.get("instrumentUid")
                if key and position.get("instrumentType") != "currency":
                    groups[key].append(position | {"asOf":detail.get("asOf") or stamp})
        if not groups:
            return {"quotes":[], "movers":[], "allocation":{}}
        keys = ",".join("?" for _ in groups)
        metadata = {key:json.loads(raw) for key, raw in db.execute(
            f"SELECT uid,payload FROM invest_instrument WHERE uid IN ({keys})", tuple(groups))}
        quotes_before = defaultdict(dict)
        if stamp:
            day = date.fromisoformat(calendar_date(stamp))
            lower = local_date_time(day - timedelta(days=21))
            upper = local_date_time(day + timedelta(days=1))
            for key,occurred,raw in db.execute(
                f"""SELECT uid,occurred,payload FROM invest_candle WHERE uid IN ({keys})
                    AND occurred>=? AND occurred<? ORDER BY occurred""", (*groups,lower,upper)):
                quotes_before[key][calendar_date(occurred)] = json.loads(raw)
        quotes, movers = [], []
        for key, positions in groups.items():
            meta = metadata.get(key, {})
            label = meta.get("name") or meta.get("ticker") or positions[0].get("ticker") or positions[0].get("figi") or key
            closes = list(quotes_before[key].items())[-2:]
            change = None
            previous_day = closed_day = None
            if len(closes) == 2:
                (previous_day, previous), (closed_day, current) = closes
                close, base = Decimal(current["close"]), Decimal(previous["close"])
                if min(close,base) > 0 and (current["currency"],current["unit"]) == (previous["currency"],previous["unit"]):
                    change = decimal_text((close/base - 1) * 100)
            instrument = {"key":key, "label":label, "ticker":meta.get("ticker") or positions[0].get("ticker"),
                          "closeChange":change, "closeDay":closed_day if change is not None else None,
                          "previousCloseDay":previous_day if change is not None else None}
            priced = [item for item in positions if item.get("currentPrice")]
            if priced:
                last_price = max(priced, key=lambda item:item.get("asOf") or "")
                quotes.append(instrument | {"price":last_price["currentPrice"], "asOf":last_price["asOf"]})
            currencies = {item["dailyYield"]["currency"] for item in positions if item.get("dailyYield")}
            if len(currencies) != 1 or any(not item.get("dailyYield") for item in positions):
                continue
            currency = currencies.pop()
            daily = sum(Decimal(item["dailyYield"]["value"]) for item in positions)
            if daily:
                movers.append(instrument | {"daily":{"value":decimal_text(daily), "currency":currency}})
        return {"quotes":quotes, "movers":movers, "allocation":allocation_metrics(groups,metadata)}

    @staticmethod
    def _upcoming(db, quantities, today, horizon):
        if not quantities:
            return []
        keys = ",".join("?" for _ in quantities)
        rows = db.execute(f"""SELECT e.uid,e.payload,i.payload FROM invest_issuer_event e
            LEFT JOIN invest_instrument i ON i.uid=e.uid
            WHERE e.occurred>=? AND e.occurred<? AND e.uid IN ({keys}) ORDER BY e.occurred,e.uid,e.payload""",
                          (local_date_time(today), local_date_time(horizon), *sorted(quantities)))
        result = []
        for instrument, raw, metadata in rows:
            event, info = json.loads(raw), json.loads(metadata) if metadata else {}
            amount = event.get("amount")
            units = quantities[instrument]
            if event.get("status") == "canceled":
                continue
            rights_time = event.get("rightsTime")
            rights_date = calendar_date(rights_time) if rights_time else None
            estimate = {"value":decimal_text(Decimal(amount["value"]) * units), "currency":amount["currency"]} if (
                units is not None and amount and event.get("status") == "announced"
                and (rights_date is None or rights_date >= today.isoformat())) else None
            result.append({"date":calendar_date(event["time"]), "kind":event["kind"], "instrument":instrument,
                           "label":info.get("name") or info.get("ticker"),
                           "status":event.get("status"), "rightsDate":rights_date,
                           "amount":amount, "snapshotEstimate":estimate, "regular":event.get("regular")})
        return result
