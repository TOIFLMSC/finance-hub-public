"""Connect investment analytics to stored observations and explicit refreshes."""

import json
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from invest_analytics import ZERO, build_valuation_series, calculate_returns
from invest_client import InvestError, decimal_text
from invest_ledger import FEE_TYPES
from invest_market import time_windows
from invest_payouts import POSTED, build_payout_calendar, calendar_date
from invest_references import BENCHMARKS
from invest_sync import SUPPORTED_TYPES
from invest_timeline import (
    EXECUTED,
    IIS_TRANSFER,
    INPUTS,
    OUTPUTS,
    SECURITY_IN,
    SECURITY_OUT,
    active_on,
    confirmed_through,
    day_end,
    reconstruct,
    uid,
)
from invest_workspace import asset_results, closing_twr, growth_rows, risk_statistics

MOEX_CLASSES = {"TQBR", "TQTF", "TQOB", "TQCB", "TQIF", "TQPI", "TQDE", "TQOD"}
RELATED_OPERATIONS = sorted(INPUTS | OUTPUTS | SECURITY_IN | SECURITY_OUT | FEE_TYPES | {IIS_TRANSFER})
POSITION_PAYMENTS = POSTED.keys() - {"OPERATION_TYPE_TAX", "OPERATION_TYPE_TAX_CORRECTION"}


class InvestHistorical:
    def __init__(self, ledger, market, references):
        self.ledger = ledger
        self.market = market
        self.references = references

    def read(self, scope, first, last, *, workspace=False, rate=None):
        data, observations, events, state, series, flows, result = self._returns(scope, first, last,limit=1830 if workspace else 366)
        latest = series["points"][-1] if series["points"] else {}
        composition = position_breakdown(latest, observations["metadata"]) if latest.get("value") is not None else []
        legacy = {"series": series, "returns": result,
                "composition": composition, "realized": [row for row in state["realized"] if row["date"] >= first],
                "incompleteBasis": state["incompleteBasis"],
                "instruments": observations["labels"],
                "flows": flows,
                "benchmark": benchmark(series, flows, observations["indices"].get("MCFTR",{})),
                "payouts": payout_result(data, events, scope, first, last, state["days"])}
        if not workspace:
            return legacy
        points = [series["opening"], *series["points"]]
        benchmarks = {}
        for symbol in BENCHMARKS:
            comparison = benchmark(series,flows,observations["indices"].get(symbol,{}),label=symbol)
            samples = comparison["points"]
            comparison["growth"] = growth_rows(samples,flows)
            if samples:
                comparison["growth"]["profit"].insert(0,{"date":samples[0]["date"],"value":"0"})
            benchmarks[symbol] = comparison
        return legacy | {"growth":growth_rows(points,flows),
                         "returnsWithoutPositions":returns_without_positions(points, flows, state["days"],
                             data["operations"], observations["metadata"], scope),
                         "assetGrowth":asset_results(data["operations"],points,observations,scope,first,last,
                                                     paired_iis_transfers=state["pairedIisTransfers"]),
                         "benchmarks":benchmarks,
                         "closingTwr":closing_twr(points,flows),
                         "risk":risk_statistics(points,flows,observations["indices"].get("MCFTR",{}),rate=rate)}

    def home_returns(self, scope, today):
        first, last = today.replace(month=1, day=1), today - timedelta(days=1)
        if first > last:
            return {}
        _, _, _, _, series, flows, result = self._returns(scope, first.isoformat(), last.isoformat(), clip_open=True)
        net = sum((Decimal(row["amount"]) for row in flows), ZERO) if result["profit"] is not None else None
        gap=series["opening"].get("reason") or series["points"][-1].get("reason") or result["profitReason"]
        return {"from":series["points"][0]["date"], "through":last.isoformat(),
                "profit":result["profit"], "xirr":result["xirr"]["value"],
                "profitReason":gap if result["profit"] is None else None,
                "xirrReason":result["xirr"]["reason"],
                "netContributions":decimal_text(net) if net is not None else None}

    def _returns(self, scope, first, last, *, clip_open=False, limit=366):
        data, observations, events = self._read(scope, first, last,limit=limit)
        opened = first_account_day(data["accounts"], scope)
        if clip_open and opened and first < opened <= last:
            first = opened
        prior = previous_day(first)
        state = reconstruct(scope, (prior, last), data, observations, extra_days=rights_days(events, last))
        series = build_valuation_series(scope, (first, last), observations | state)
        opening = build_valuation_series(scope, (prior, prior), observations | state)["points"][0]
        if opening["reason"] == "no_account_in_period" and opened and first<=opened<=last:
            opening = {"date": prior, "value": "0"}
        series["opening"] = opening
        return_series = series | {"points": [opening, *series["points"]]}
        flows = [row for row in state["flows"] if row["date"] >= first]
        return data, observations, events, state, series, flows, calculate_returns(return_series, flows)

    def payouts(self, scope, first, last):
        data, observations, events = self._read(scope, first, last)
        state = reconstruct(scope, (first, last), data, observations, extra_days=rights_days(events, last))
        return payout_result(data, events, scope, first, last, state["days"])

    def refresh_payouts(self,client,scope,first,last):
        data,observations,_=self._read(scope,first,last)
        keys={uid(row) for row in data["operations"] if uid(row) and scope in (None,row["account"])
              and row.get("instrumentType") not in {"currency","futures","futures_contract","etf"}}
        failures=set()
        now=datetime.now(UTC)
        for asset in sorted(keys):
            info=observations["metadata"].get(asset,{})
            if info.get("kind") not in (None,"share","bond"):
                continue
            try:
                self.market.refresh_historical_events(client,asset,first+"T00:00:00+03:00",day_end(last),now=now)
            except InvestError as error:
                if error.code in {"rate_limit","broker_pause_active","invalid_token","access_denied"}:
                    raise
                failures.add(error.code)
        return {"state":"partial" if failures else "ready","reason":min(failures,default=None)}

    def _read(self, scope, first, last, *, limit=366):
        validate_period(first, last,limit=limit)
        end = day_end(last)
        with closing(self.ledger.connect()) as db:
            db.execute("BEGIN")
            snapshots = db.execute("SELECT payload FROM invest_snapshot WHERE slot='latest'").fetchone()
            accounts = json.loads(snapshots["payload"])["accounts"] if snapshots else []
            accounts = [account for account in accounts if account["type"] in SUPPORTED_TYPES]
            known = {account["id"] for account in accounts}
            if scope not in {"all", None} and scope not in known:
                raise InvestError("account_not_available")
            related_kinds = ",".join("?" for _ in RELATED_OPERATIONS)
            rows = db.execute(f"""SELECT * FROM invest_operation
                WHERE occurred <= ? OR kind IN ({related_kinds})
                ORDER BY occurred,id""", (end, *RELATED_OPERATIONS))
            operations = [row for row in self.ledger._items(db, rows) if row["account"] in known]
            coverage = defaultdict(list)
            for account, start, finish in db.execute("SELECT account,start,end FROM invest_operation_coverage"):
                coverage[account].append((start, finish))
            observed, events = self._read_observations(db, scope, first, last, operations)
        return {"accounts": accounts, "operations": operations, "coverage": coverage}, observed, events

    @staticmethod
    def _read_observations(db, scope, first, last, operations):
        quote_start = (date.fromisoformat(first) - timedelta(days=10)).isoformat()
        rate_end = max((calendar_date(row["date"]) for row in operations if row.get("feeParentKey") is not None),
                       default=last)
        rate_end = max(last, rate_end)
        wanted = {uid(row) for row in operations if uid(row) and (scope in {"all", None} or row["account"] == scope)}
        instruments = {asset: json.loads(content) for asset, content in
                       db.execute("SELECT uid,payload FROM invest_instrument") if asset in wanted}
        moex_assets = {asset for asset, info in instruments.items() if info.get("classCode") in MOEX_CLASSES}
        quotes = {}
        for asset, occurred, content in db.execute("SELECT uid,occurred,payload FROM invest_candle WHERE occurred<=?",
                                                  (day_end(last),)):
            day = calendar_date(occurred)
            if asset in wanted and quote_start <= day <= last:
                quote = json.loads(content)
                previous = quotes.get((asset,day))
                if quote.get("source")!="moex-iss" or not previous:
                    quotes[asset,day] = quote
        events = []
        for asset, occurred, content in db.execute("SELECT uid,occurred,payload FROM invest_issuer_event WHERE occurred<=?",
                                                  (day_end(last),)):
            if asset in wanted and first <= calendar_date(occurred) <= last:
                    events.append(json.loads(content) | {"instrument":asset,
                                  "label":instruments.get(asset,{}).get("name") or instruments.get(asset,{}).get("ticker")})
        fx_history, calendar, indices, bonds = defaultdict(list), {}, defaultdict(dict), {}
        for kind, subject, day, raw in db.execute("""SELECT kind,subject,day,payload FROM invest_reference
            WHERE day <= ? ORDER BY kind,subject,day""", (rate_end,)):
            payload = json.loads(raw)
            if kind == "fx":
                fx_history[subject].append((day, payload))
            elif kind == "calendar":
                calendar[day] = payload
            elif kind == "benchmark":
                indices[subject][day] = payload
            elif kind == "bond" and subject in wanted:
                bonds[subject, day] = payload
        fx_coverage = defaultdict(list)
        for subject, start, end in db.execute("""SELECT subject,start,end FROM invest_reference_coverage
            WHERE kind='fx' AND start <= ? ORDER BY subject,start""", (rate_end,)):
            fx_coverage[subject].append((start, end))
        fx = align_fx(fx_history, fx_coverage, previous_day(first), rate_end)
        labels = {asset: info.get("ticker") or info.get("name") or asset for asset, info in instruments.items()}
        return {"quotes": quotes, "bonds": bonds, "fx": fx, "calendar": calendar, "indices": indices, "labels": labels,
                "metadata": instruments, "moexAssets": moex_assets}, events

    def refresh(self, client, scope, first, last, *, workspace=False,progress=lambda _done,_total:None):
        data, _, _ = self._read(scope, first, last,limit=1830 if workspace else 366)
        until = day_end(last)
        rows = [row for row in data["operations"] if row["date"] <= until and scope in ("all", None, row["account"])]
        if not data["coverage"] or (scope and not data["coverage"].get(scope)):
            raise InvestError("journal_coverage_missing")
        assets = sorted({row["instrumentUid"] for row in rows if row.get("instrumentUid")})
        aliases=defaultdict(set)
        for row in rows:
            if row.get("instrumentType")=="currency" and row.get("figi") and uid(row):
                aliases[uid(row)].add(row["figi"])
        currencies = {row[money]["currency"] for row in rows for money in ("payment", "commission") if row.get(money)}
        quote_start = (date.fromisoformat(first) - timedelta(days=10)).isoformat()
        since = quote_start + "T00:00:00+03:00"
        failures = set()
        now=datetime.now(UTC)
        for i,asset in enumerate(assets):
            progress(i,len(assets))
            try:
                figi=next(iter(aliases[asset])) if len(aliases[asset])==1 else None
                market = (self.market.refresh_prices(client,asset,since,until,now=now,currency_figi=figi) if workspace
                          else self.market.refresh(client, asset, since, until, redemptions=True))
                instrument = market["instrument"]
                currencies.update(candle["currency"] for candle in market["candles"] if candle.get("currency"))
                if instrument and instrument.get("isoCurrencyName"):
                    currencies.add(instrument["isoCurrencyName"])
                if (workspace and instrument and not market["candles"] and instrument["kind"] in {"share","etf"}
                        and instrument.get("classCode") in MOEX_CLASSES):
                    verified=instrument if instrument.get("isin") else instrument|client.get_equity_profile(asset,instrument["kind"])
                    self.market.cache_reference_prices(asset,self.references.equity_closes(verified,quote_start,last))
                if instrument and instrument["kind"] == "bond" and not (
                        workspace and self.references.covers("bond",asset,quote_start,last)):
                    self._refresh_bonds(client, asset, quote_start, last, since, until)
            except InvestError as error:
                if error.code in {"rate_limit","broker_pause_active","invalid_token","access_denied"}:
                    raise
                failures.add(error.code)
        progress(len(assets),len(assets))
        fx_start = min((calendar_date(row["date"]) for row in rows), default=first)
        for currency in sorted(currencies - {"RUB"}):
            try:
                start=min(previous_day(first),fx_start)
                if not self.references.covers("fx",currency,start,last):
                    self.references.refresh_fx(currency,start,last)
            except InvestError:
                try:
                    self.references.refresh_fx(currency, previous_day(first), last)
                except InvestError as error:
                    failures.add(error.code)
        references=[("calendar","MOEX_STOCK",quote_start),("benchmark","MCFTR",first)]
        if workspace:
            references.append(("benchmark","IMOEX",first))
        for kind,symbol,start in references:
            try:
                if workspace and self.references.covers(kind,symbol,start,last):
                    continue
                if kind=="calendar":
                    self.references.refresh_calendar(start,last)
                else:
                    self.references.refresh_index(start,last,symbol)
            except InvestError as error:
                failures.add(error.code)
        return {"state":"partial" if failures else "ready","reason":min(failures,default=None),"failures":sorted(failures)}

    def _refresh_bonds(self, client, asset, first, last, since, until):
        dated = {}
        for start, end in time_windows(since, until):
            for value in client.get_bond_terms(asset, start, end):
                dated[calendar_date(value["time"])] = value
        if not dated:
            raise InvestError("missing_bond_terms")
        self.references.store("bond", asset, first, last, dated)


def dates(first, last):
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def returns_without_positions(points, flows, days, operations, metadata, scope):
    opening, closing = points[0], points[-1]
    endpoints = (opening, closing)
    missing_dates = defaultdict(list)
    for point in endpoints:
        for instrument, gap in point.get("unpriced", {}).items():
            if gap == "missing_quote":
                missing_dates[instrument].append(point["date"])
    if not missing_dates:
        return None
    journal_labels = defaultdict(dict)
    for row in operations:
        instrument = uid(row)
        if instrument in missing_dates and scope in ("all", None, row["account"]) and row["state"] == EXECUTED:
            journal_labels[instrument].update({key:row[key] for key in ("name", "ticker") if row.get(key)})
    positions = []
    for instrument, missing in sorted(missing_dates.items()):
        info = metadata.get(instrument, {})
        positions.append({"instrument":instrument, "name":info.get("name") or journal_labels[instrument].get("name"),
                          "ticker":info.get("ticker") or journal_labels[instrument].get("ticker"),
                          "isin":info.get("isin"), "missingDates":missing})
    coverage = {"positions":positions, "profit":None}
    if any(point.get("unknownCash")
           or any(gap != "missing_quote" for gap in point.get("unpriced", {}).values())
           or point.get("confirmedSubtotal", point["value"]) is None for point in endpoints):
        return coverage | {"reason":"unpriced_position_other_gaps"}

    units = {instrument:days[opening["date"]].get("holdings", {}).get(instrument) for instrument in missing_dates}
    if not all(units.values()) or any(
        days[point["date"]].get("holdings", {}).get(instrument) != quantity
        for point in points for instrument, quantity in units.items()
    ):
        return coverage | {"reason":"unpriced_position_activity"}

    aliases = set(missing_dates)
    aliases.update(figi for instrument in missing_dates if (figi := metadata.get(instrument, {}).get("figi")))
    aliases.update(row["figi"] for row in operations if uid(row) in missing_dates and row.get("figi"))
    related = {row["key"] for row in operations if uid(row) in aliases or row.get("figi") in aliases}
    if any(row["state"] == EXECUTED and scope in (None, "all", row["account"])
           and opening["date"] < calendar_date(row["date"]) <= closing["date"]
           and (row["key"] in related or row.get("feeParentKey") in related
                or row["type"] in POSITION_PAYMENTS and not uid(row))
           for row in operations):
        return coverage | {"reason":"unpriced_position_activity"}
    reduced = []
    for point in endpoints:
        subtotal = Decimal(point.get("confirmedSubtotal", point["value"]))
        # A paper priced at only one boundary must also be removed from that boundary.
        omitted = sum((Decimal(point["positions"].get(instrument, "0")) for instrument in missing_dates), ZERO)
        reduced.append({"date":point["date"], "value":decimal_text(subtotal - omitted)})
    result = calculate_returns({"points": reduced}, flows)
    if result["profit"] is None:
        return coverage | {"reason":result["profitReason"]}
    return coverage | {"profit":result["profit"], "xirr":result["xirr"]}


def previous_day(day):
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def first_account_day(accounts, scope):
    selected = [entry.get("openedAt") for entry in accounts if scope in (entry["id"], None, "all")]
    return min((calendar_date(opened) for opened in selected), default=None) if all(selected) else None


def position_breakdown(latest, instruments):
    result = []
    for instrument, amount in latest.get("positions", {}).items():
        info = instruments.get(instrument, {})
        result.append({"instrument": instrument, "value": amount, "kind": info.get("kind"),
                       "currency": info.get("currency", "").upper() or None, "sector": info.get("sector")})
    for currency, amount in latest.get("cashByCurrency", {}).items():
        result.append({"instrument": None, "value": amount, "currency": currency, "kind": "cash", "sector": None})
    return result


def rights_days(events, last):
    dates = {calendar_date(event["rightsTime"]) for event in events if event.get("rightsTime")}
    return {day for day in dates if day <= last}


def payout_result(data, events, scope, first, last, holdings):
    accounts = [account for account in data["accounts"] if scope in (None, "all", account["id"])]
    days = dates(first, last)
    windows = [(account, day) for account in accounts for day in days if active_on(account, day)]
    confirmed = sum(confirmed_through(account, day, data["coverage"].get(account["id"], []))
                    for account, day in windows)
    unknown_dates = any(not account.get("openedAt") for account in accounts)
    coverage = "partial" if confirmed else "unconfirmed"
    if windows and confirmed == len(windows) and not unknown_dates:
        coverage = "complete"
    result = build_payout_calendar(scope, (first, last), data["operations"], events, holdings=holdings)
    return result | {"postedCoverage": coverage}


def validate_period(first, last, *, limit=366):
    delta = date.fromisoformat(last) - date.fromisoformat(first)
    if not timedelta(0) <= delta < timedelta(days=limit):
        raise InvestError("invalid_analytics_period")


def align_fx(rates, coverage, first, last):
    result = {}
    if not rates:
        return result
    earliest = min(start for ranges in coverage.values() for start, _ in ranges) if coverage else first
    for currency, by_day in rates.items():
        index, current = 0, None
        for day in dates(min(first, earliest), last):
            while index < len(by_day) and by_day[index][0] <= day:
                current = by_day[index][1]
                index += 1
            if current is not None and any(start <= day <= stop for start, stop in coverage.get(currency, [])):
                result[currency, day] = current
    return result


def benchmark(series, flows, index, *, label="MCFTR"):
    points = series["points"]
    common = next((point for point in points if point["date"] in index and point["value"] is not None
                   and Decimal(point["value"]) > ZERO), None)
    if common is None:
        reason = ("benchmark_index_unavailable" if not any(point["date"] in index for point in points)
                  else "benchmark_portfolio_unavailable" if not any(point["value"] is not None for point in points)
                  else "benchmark_no_overlap")
        return {"label": label, "source": "Московская биржа", "points": [], "reason": reason}
    first = common["date"]
    reference = Decimal(index[first]["value"])
    if reference <= ZERO:
        return {"label": label, "source": "Московская биржа", "points": [], "reason": "benchmark_unavailable"}
    shares = Decimal(common["value"]) / reference
    cashflows = defaultdict(Decimal)
    missing_flow_dates = set()
    for flow in flows:
        if flow["date"] > first:
            if flow["amount"] is None:
                missing_flow_dates.add(flow["date"])
            else:
                cashflows[flow["date"]] += Decimal(flow["amount"])
    result, unknown = [], False
    for point in points:
        day = point["date"]
        if day < first:
            continue
        if day in missing_flow_dates:
            unknown = True
        close = Decimal(index[day]["value"]) if day in index else None
        if cashflows[day]:
            if close is None or close <= ZERO:
                unknown = True
            else:
                shares += cashflows[day] / close
        result.append({"date": day, "value": None if unknown or close is None else decimal_text(shares * close)})
    reason = "benchmark_flow_unpriced" if unknown else None
    return {"label": label, "source": "Московская биржа", "points": result, "reason": reason}
