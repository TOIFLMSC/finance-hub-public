"""Derived portfolio analysis with explicit missing inputs."""

import json
import math
from collections import defaultdict
from contextlib import closing
from datetime import date
from decimal import Decimal
from statistics import fmean, pstdev

from invest_analytics import ZERO, IncompleteValuation, rates_at, tagged
from invest_client import InvestError, decimal_text, utc_text
from invest_market import time_windows
from invest_payouts import calendar_date
from invest_timeline import (
    BUYS,
    EXECUTED,
    FEES,
    IIS_TRANSFER,
    REPAYMENTS,
    SECURITY_IN,
    SECURITY_OUT,
    SECURITY_UNKNOWN,
    SELLS,
    uid,
)

REGIONS = {
    "RU":"Россия", "BY":"СНГ", "KZ":"СНГ", "US":"Северная Америка", "CA":"Северная Америка",
    "GB":"Европа", "IE":"Европа", "DE":"Европа", "FR":"Европа", "NL":"Европа", "CH":"Европа",
    "CN":"Азия", "HK":"Азия", "JP":"Азия", "IN":"Азия", "KR":"Азия", "SG":"Азия",
    "BR":"Латинская Америка", "MX":"Латинская Америка", "AU":"Океания", "NZ":"Океания",
    "AE":"Ближний Восток", "SA":"Ближний Восток", "ZA":"Африка",
}


def printable(value):
    return decimal_text(value) if value is not None else None


def rounded(value):
    return Decimal(str(round(value,10)))


def flows_by_day(flows):
    totals = defaultdict(Decimal)
    for flow in flows:
        day, raw = flow["date"], flow["amount"]
        totals[day] = None if raw is None or totals[day] is None else totals[day] + Decimal(raw)
    return totals


def growth_rows(points, flows):
    flows = flows_by_day(flows)
    opening = Decimal(points[0]["value"]) if points and points[0]["value"] is not None else None
    net, month_net, month_base, previous = ZERO, ZERO, opening, opening
    profit, monthly = [], {}
    for point in points[1:]:
        day, value = point["date"], point["value"]
        month = day[:7]
        if month not in monthly:
            month_net, month_base = ZERO,previous
        flow = flows[day]
        net = None if flow is None or net is None else net + flow
        month_net = None if flow is None or month_net is None else month_net + flow
        value = Decimal(value) if value is not None else None
        result = value - opening - net if None not in (value,opening,net) else None
        part = value - month_base - month_net if None not in (value,month_base,month_net) else None
        relative = part / month_base * 100 if part is not None and month_base > 0 else None
        profit.append({"date":day,"value":printable(result)})
        monthly[month] = {"month":month,"value":printable(part),"percent":printable(relative),"through":day}
        previous = value
    return {"profit":profit, "monthly":list(monthly.values())}


def closing_twr(points, flows):
    flows = flows_by_day(flows)
    previous = None
    factor = Decimal(1)
    for index, point in enumerate(points):
        value, flow = point["value"], flows[point["date"]]
        if value is None or (index and flow is None):
            return tagged(reason="incomplete_valuation")
        value = Decimal(value)
        if index and (previous <= 0 or value < flow):
            return tagged(reason="nonpositive_opening")
        if index:
            factor *= (value-flow)/previous
        previous = value
    return tagged((factor-1)*100) if len(points)>1 else tagged(reason="incomplete_valuation")


def asset_results(rows, points, observations, scope, first, last, *, paired_iis_transfers=()):
    opening, end = points[0],points[-1]
    if any(point["value"] is None and "positions" not in point for point in (opening,end)):
        return []
    initial, final = opening.get("positions",{}),end.get("positions",{})
    transfers = SECURITY_IN | SECURITY_OUT | SECURITY_UNKNOWN
    type_filter = BUYS | SELLS | REPAYMENTS | FEES | transfers | {
        "OPERATION_TYPE_DIVIDEND","OPERATION_TYPE_COUPON","OPERATION_TYPE_DIVIDEND_TAX","OPERATION_TYPE_COUPON_TAX",
    }
    movement, purchases = defaultdict(Decimal),defaultdict(Decimal)
    incomplete = set(opening.get("unpriced",{}))|set(end.get("unpriced",{}))
    for row in rows:
        day, key = calendar_date(row["date"]),uid(row)
        typ = row["type"]
        if not key or typ not in type_filter or row["state"]!=EXECUTED or not first<=day<=last or scope not in (None,"all",row["account"]):
            continue
        if (row.get("instrumentType") or observations.get("metadata",{}).get(key,{}).get("kind","")).lower()=="currency":
            continue
        if typ==IIS_TRANSFER and scope in (None,"all") and row["key"] in paired_iis_transfers:
            continue
        if typ in transfers:
            incomplete.add(key)
            continue
        if row.get("commissionDuplicate"):
            continue
        if not row.get("payment"):
            incomplete.add(key)
            continue
        try:
            pay = row["payment"]
            amount = Decimal(pay["value"])*rates_at(observations,pay["currency"],day)
            commission = row.get("commission") if typ in BUYS | SELLS else None
            if commission:
                amount -= abs(Decimal(commission["value"])*rates_at(observations,commission["currency"],day))
        except IncompleteValuation:
            incomplete.add(key)
            continue
        movement[key] += amount
        if typ in BUYS:
            purchases[key] += abs(amount)
    result = []
    for key in sorted(set(initial)|set(final)|set(movement)|incomplete):
        start = Decimal(initial.get(key,"0"))
        value = Decimal(final.get(key,"0"))-start+movement[key] if key not in incomplete else None
        base = start+purchases[key]
        result.append({"key":key,"value":printable(value),
                       "percent":printable(value/base*100) if value is not None and base>0 else None,
                       "closed": key not in final and (key in initial or purchases[key]>0) and key not in incomplete})
    return result


def risk_statistics(points, flows, index, *, rate=None, minimum=20):
    flows = flows_by_day(flows)
    samples, previous, index_samples = [], None, []
    base_index, adjusted = None, 1.0
    for point in points:
        day, value = point["date"], point["value"]
        value = float(value) if value is not None else None
        flow = flows[day]
        if previous is None or previous <= 0 or value is None or flow is None:
            base_index, adjusted = None, 1.0
        else:
            change = (value-float(flow))/previous - 1
            if change <= -1:
                base_index, adjusted = None, 1.0
            else:
                adjusted *= 1+change
        if day in index and value is not None:
            close = float(index[day]["value"])
            if base_index and close > 0:
                samples.append(adjusted-1)
                index_samples.append(close/base_index-1)
            base_index, adjusted = close if close > 0 else None, 1.0
        previous = value
    if len(samples) < minimum:
        return {"observations":len(samples)} | {key:tagged(reason="few_market_observations")
            for key in ("volatility","beta","sharpe","sortino")}
    market_sigma = pstdev(index_samples)
    risk_sigma = pstdev(samples)
    own_mean, index_mean = fmean(samples),fmean(index_samples)
    beta = fmean((own-own_mean)*(market-index_mean)
                 for own,market in zip(samples,index_samples,strict=True))/market_sigma**2 if market_sigma else None
    sharpe, sortino = tagged(reason="rate_required"), tagged(reason="rate_required")
    if rate is not None:
        reference = math.expm1(math.log1p(float(rate)/100)/252)
        excess = [value-reference for value in samples]
        downside = math.sqrt(fmean(min(value,0)**2 for value in excess))
        sharpe = tagged(rounded(fmean(excess)/risk_sigma*math.sqrt(252))) if risk_sigma else tagged(reason="no_volatility")
        sortino = tagged(rounded(fmean(excess)/downside*math.sqrt(252))) if downside else tagged(reason="no_downside")
    return {"observations":len(samples),"volatility":tagged(rounded(risk_sigma*math.sqrt(252)*100)),
            "beta":tagged(rounded(beta)) if beta is not None else tagged(reason="no_index_volatility"),
            "sharpe":sharpe,"sortino":sortino}


def bond_metrics(price, today, cashflows, *, complete):
    unavailable = dict.fromkeys(("simple","effective","duration"))
    if not complete or price is None or not cashflows:
        return unavailable
    begin = date.fromisoformat(today)
    price = float(price)
    flows = [((date.fromisoformat(day)-begin).days/365,float(amount)) for day,amount in cashflows]
    if price <= 0 or any(year <= 0 or amount < 0 for year,amount in flows):
        return unavailable
    total = sum(amount for _,amount in flows)
    if total <= 0:
        return unavailable
    years = max(year for year,_ in flows)

    def present(rate, *, duration=False):
        terms = [(year,amount * math.exp(min(700,-year*math.log1p(rate)))) for year,amount in flows]
        return sum(amount*year if duration else amount for year,amount in terms)

    low, high = -.999, 10.0
    if not present(low) >= price >= present(high):
        return unavailable
    for _ in range(60):
        middle = (low+high)/2
        if present(middle)>price:
            low=middle
        else:
            high=middle
    return {"simple":printable(rounded((total/price-1)*100/years)),
            "effective":printable(rounded(middle*100)),"duration":printable(rounded(present(middle,duration=True)/price))}


def holdings_snapshot(home, scope):
    with closing(home.ledger.connect()) as db:
        db.execute("BEGIN")
        accounts, snapshot, version = home._scope(db,scope)
        metadata = {key:json.loads(raw) for key,raw in db.execute("SELECT uid,payload FROM invest_instrument")}
        profiles = {key:raw for key,raw in db.execute(
            "SELECT subject,payload FROM invest_reference WHERE kind='analysis-profile' ORDER BY day")}
        for key,raw in profiles.items():
            metadata[key] = metadata.get(key,{}) | json.loads(raw)
        rows, cash, weights, daily = [], [], [], []
        for account in accounts:
            detail = snapshot.get("details",{}).get(account["id"],{})
            if account.get("status")=="ACCOUNT_STATUS_CLOSED" and detail.get("state")!="ready":
                continue
            total = detail.get("total") if detail.get("state")=="ready" else None
            weights.append({"account":account["id"],"value":total["value"] if total and total["currency"]=="RUB" else None})
            daily.append(native_rubles((detail.get("daily") or {}).get("amount")) if total else None)
            if detail.get("state") != "ready":
                continue
            for amount in (detail.get("balances") or {}).get("money",[]):
                cash.append({"account":account["id"],**amount})
            for position in detail.get("positions",[]):
                if position.get("instrumentType")=="currency":
                    continue
                key=position.get("instrumentUid") or position.get("figi")
                if key:
                    rows.append(position | {"account":account["id"],"key":key})
        today = calendar_date(snapshot["asOf"]) if snapshot.get("asOf") else None
        result = grouped_holdings(rows,metadata,today=today)
    daily_rub = printable(sum(daily,ZERO)) if daily and all(amount is not None for amount in daily) else None
    return {"positions":result,"cash":cash,"weights":weights,"asOf":snapshot.get("asOf"),"version":version,"daily":daily_rub,
            "complete":bool(weights) and all(row["value"] is not None for row in weights)}


def grouped_holdings(rows, metadata, *, today=None):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["key"]].append(row)
    result = []
    for key, parts in grouped.items():
        first, instrument = parts[0],metadata.get(key,{})
        kind = first.get("instrumentType","")
        totals = {metric:[] for metric in ("units","value","cost","brokerGain","daily")}
        for row in parts:
            units = Decimal(row["quantity"]) if row.get("quantity") is not None else None
            price = native_rubles(row.get("currentPrice"))
            base = native_rubles(row.get("averagePositionPriceFifo") or row.get("averagePositionPrice"))
            accrued = native_rubles(row.get("currentNkd")) if kind=="bond" else ZERO
            totals["units"].append(units)
            totals["value"].append((price+accrued)*units if None not in (units,price,accrued) and kind in {"bond","share","etf"} else None)
            totals["cost"].append(base*units if units is not None and base is not None and units>=0 and kind in {"bond","share","etf"} else None)
            totals["daily"].append(native_rubles(row.get("dailyYield")))
            totals["brokerGain"].append(Decimal(row["expectedYield"]) if price is not None and row.get("expectedYield") is not None else None)
        metrics = {name:printable(sum(values,ZERO)) if all(v is not None for v in values) else None for name,values in totals.items()}
        country = instrument.get("countryOfRisk")
        bond = instrument.get("bond")
        if bond and today:
            units = Decimal(metrics["units"]) if metrics["units"] is not None else ZERO
            cost = Decimal(metrics["value"])/units if units>0 and metrics["value"] is not None else None
            bond = bond | bond_results(bond,today,cost)
        result.append({"key":key,"ticker":first.get("ticker") or instrument.get("ticker"),"label":instrument.get("name") or first.get("ticker") or key,
                       "kind":kind,"sector":instrument.get("sector"),"currency":(first.get("currentPrice") or {}).get("currency"),
                       "country":country,"region":REGIONS.get(country),"accounts":[row["account"] for row in parts],
                       "pe":instrument.get("pe"),"peAsOf":instrument.get("peAsOf"),"bond":bond,
                       "dividendGrowth":instrument.get("dividendGrowth"), **metrics})
    return result


def native_rubles(amount):
    return Decimal(amount["value"]) if amount and amount["currency"]=="RUB" else None


def bond_results(bond, today, price):
    maturity, nominal = bond.get("maturity"),bond.get("nominal")
    since = date.fromisoformat(today)
    price = Decimal(price) if price is not None else None
    term = (date.fromisoformat(maturity)-since).days if maturity else 0
    schedule = sorted({(row["date"],row["amount"]["value"]) for row in bond.get("coupons",())
                       if today < row["date"] <= (maturity or today) and row.get("amount") and nominal
                       and row["amount"]["currency"]==nominal["currency"]})
    frequency = bond.get("frequency")
    interval = 365/frequency if isinstance(frequency,int) and 0 < frequency <= 52 else 0
    if interval:
        gaps = [(date.fromisoformat(right)-date.fromisoformat(left)).days
                for left,right in zip([today,*[row[0] for row in schedule]],[*[row[0] for row in schedule],maturity],strict=True)
                if right]
    else:
        gaps = []
    redemptions = [row for row in bond.get("redemptions",()) if row["date"]>today]
    exact_principal = len(redemptions)==1 and redemptions[0]=={"date":maturity,"kind":"redemption","amount":nominal}
    complete = bool(term>0 and bond.get("fixed") and exact_principal
                    and not any(today <= day <= maturity for day in bond.get("offers",()))
                    and interval and max(gaps,default=0)<=interval*1.25+10 and nominal and nominal["currency"]=="RUB"
                    and schedule and (date.fromisoformat(maturity)-date.fromisoformat(schedule[-1][0])).days<=10)
    flows = [*schedule,(maturity,nominal["value"])] if complete else []
    coupon_annual = sum((Decimal(value) for day,value in schedule if (date.fromisoformat(day)-since).days<=365),ZERO)
    current = printable(coupon_annual/price*100) if price and price>0 and coupon_annual else None
    return {"current":current} | bond_metrics(price,today,flows,complete=complete)


def analyst_profile(client, key, now, instrument):
    profile = {name:instrument[name] for name in ("name","kind","ticker","countryOfRisk","sector","assetUid") if instrument.get(name)}
    today = now.date()
    if instrument["kind"]=="bond":
        bond = client.get_bond_profile(key)
        maturity = event_day_value(bond,"maturityDate")
        if bond.get("countryOfRisk"):
            profile["countryOfRisk"] = bond["countryOfRisk"]
        if bond.get("sector"):
            profile["sector"] = bond["sector"]
        profile["bond"] = bond | {"maturity":maturity, "offers":[], "coupons":[], "redemptions":[]}
        if maturity and maturity>today.isoformat():
            start = utc_text(now.isoformat())
            finish = utc_text(maturity+"T23:59:59+00:00")
            profile["bond"]["offers"] = [calendar_date(at) for at in client.get_bond_offers(key,start,finish)]
            profile["bond"]["coupons"] = [{"date":calendar_date(event["time"]),"amount":event["amount"]}
                                           for event in client.get_issuer_events(instrument,start,finish)
                                           if event["status"]=="announced"]
            if bond["fixed"]:
                profile["bond"]["redemptions"] = [{"date":calendar_date(event["time"]),"kind":event["kind"],"amount":event["amount"]}
                                                  for event in client.get_bond_redemptions(key,start,finish)
                                                  if event["status"]=="announced"]
    elif instrument["kind"] in {"share","etf"}:
        profile.update(client.get_equity_profile(key,instrument["kind"]))
    if instrument["kind"]=="share":
        anchor = today.year-6
        beginning = f"{anchor-1}-11-01T00:00:00.000000+00:00"
        through = f"{today.year-1}-12-31T23:59:59.999999+00:00"
        years = defaultdict(lambda:defaultdict(Decimal))
        for first,last in time_windows(beginning,through):
            for row in client.get_issuer_events(instrument,first,last):
                paid = int(calendar_date(row["time"])[:4])
                amount = row.get("amount")
                if anchor<=paid<today.year and amount and row["status"]=="announced" and row.get("regular") is True:
                    years[paid][amount["currency"]] += Decimal(amount["value"])
        currencies = {key for by_currency in years.values() for key in by_currency}
        if len(currencies)==1 and len(years)==6:
            currency = next(iter(currencies))
            start,end = years[anchor][currency],years[today.year-1][currency]
            if start>0 and end>0:
                profile["dividendGrowth"] = {"value":printable(rounded(((float(end)/float(start))**.2-1)*100)),
                                              "from":anchor,"to":today.year-1,"currency":currency}
    return profile


def refresh_analysis_profiles(home, references, client, scope, allowed, now, *, progress=lambda _done,_total:None, instrument=None):
    failures, profiles, lookup = set(),{},defaultdict(list)
    day = now.date().isoformat()
    with closing(home.ledger.connect()) as db:
        cached = {key:json.loads(raw) for key,raw in db.execute("""SELECT subject,payload FROM invest_reference
            WHERE kind='analysis-profile' AND day=?""",(day,))}
    keys=list(home.held_instruments(scope,allowed))
    for i,key in enumerate(keys):
        progress(i,len(keys))
        profile=cached.get(key)
        if profile is not None and not profile.get("fundamentalsPending"):
            continue
        try:
            if profile is None:
                info=(instrument or client.get_instrument)(key)
                profile=analyst_profile(client,key,now,info)
                if profile.get("assetUid") and profile.get("kind")=="share":
                    profile["fundamentalsPending"]=True
                references.store("analysis-profile",key,day,day,{day:profile})
        except InvestError as error:
            if error.code in {"rate_limit","broker_pause_active","invalid_token"}:
                raise
            failures.add(error.code)
            continue
        profiles[key] = profile
        if profile.get("assetUid") and profile.get("kind")=="share":
            lookup[profile["assetUid"]].append(key)
    progress(len(keys),len(keys))
    assets = sorted(lookup)
    for offset in range(0,len(assets),100):
        batch = assets[offset:offset+100]
        try:
            for key, ratio in client.get_fundamentals(batch).items():
                for uid in lookup[key]:
                    profiles[uid] |= {"pe":ratio,"peAsOf":day}
            for key in batch:
                for uid in lookup[key]:
                    profiles[uid].pop("fundamentalsPending",None)
        except InvestError as error:
            if error.code in {"rate_limit","broker_pause_active","invalid_token"}:
                raise
            failures.add(error.code)
            for key in batch:
                for uid in lookup[key]:
                    profiles[uid]["fundamentalsPending"] = True
    for key, profile in profiles.items():
        references.store("analysis-profile",key,day,day,{day:profile})
    return failures


def event_day_value(event, key):
    return calendar_date(event[key]) if event.get(key) else None
