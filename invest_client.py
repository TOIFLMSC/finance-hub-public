"""Limited, read-only REST client for T-Investments."""

import json
import re
import ssl
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

BASE_URL = "https://invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
READ_ONLY = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"
NO_ACCESS = "ACCOUNT_ACCESS_LEVEL_NO_ACCESS"
FULL_ACCESS = "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"
MAX_RESPONSE = 8 * 1024 * 1024
HTTP_FAILURES = {401: "invalid_token", 403: "access_denied", 408: "timeout", 429: "rate_limit"}
INTEGER = re.compile(r"-?[0-9]{1,19}")
CURRENCY = re.compile(r"[A-Za-z]{3}")
TOKEN = re.compile(r"[!-~]{1,4096}")
METHODS = {
    "UsersService/GetAccounts", "OperationsService/GetPortfolio", "OperationsService/GetPositions",
    "OperationsService/GetOperationsByCursor", "OperationsService/GetBrokerReport",
    "MarketDataService/GetCandles", "InstrumentsService/GetInstrumentBy", "InstrumentsService/FindInstrument",
    "InstrumentsService/GetDividends", "InstrumentsService/GetBondCoupons",
    "InstrumentsService/ShareBy", "InstrumentsService/EtfBy", "InstrumentsService/BondBy", "InstrumentsService/CurrencyBy",
    "InstrumentsService/GetAccruedInterests", "InstrumentsService/GetBondEvents",
    "InstrumentsService/GetAssetFundamentals",
    "MarketDataService/GetOrderBook", "MarketDataService/GetTradingStatus",
}
PORTFOLIO_CLASSES = {
    "share": "totalAmountShares",
    "bond": "totalAmountBonds",
    "etf": "totalAmountEtf",
    "cash": "totalAmountCurrencies",
    "futures": "totalAmountFutures",
    "option": "totalAmountOptions",
    "structured": "totalAmountSp",
}


class InvestError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise InvestError("unexpected_redirect")


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    type: str
    status: str
    access: str
    opened_at: str | None = None
    closed_at: str | None = None


@dataclass(frozen=True)
class Portfolio:
    total: dict[str, str]
    expected_yield: Decimal | None
    daily_amount: dict[str, str] | None
    daily_relative: Decimal | None
    positions: list[dict] = field(default_factory=list)
    class_values: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class OperationWindow:
    start: str
    end: str
    items: tuple[dict, ...]
    error: str | None = None


def utc_text(value):
    if not isinstance(value, str):
        raise InvestError("invalid_date")
    try:
        stamped = datetime.fromisoformat(value)
    except ValueError:
        raise InvestError("invalid_date") from None
    if stamped.tzinfo is None:
        raise InvestError("invalid_date")
    return stamped.astimezone(UTC).isoformat(timespec="microseconds")


def quantity_text(value):
    return decimal_text(quotation(value if isinstance(value, dict) else {"units": value}))


def parse_operation(row, account_id):
    fields = text_fields(row, "id", "brokerAccountId", "parentOperationId", "type", "state", "date",
                         "instrumentUid", "figi", "assetUid", "positionUid", "cancelDateTime", "cancelReason",
                         "name", "description", "ticker", "exchange", "instrumentType")
    if fields.get("brokerAccountId", account_id) != account_id or not all(fields.get(k) for k in ("id", "type", "date")):
        raise InvestError("invalid_response")
    fields["sourceDate"] = fields["date"]
    fields["date"] = utc_text(fields["date"])
    fields["state"] = fields.get("state", "OPERATION_STATE_UNSPECIFIED")
    for key in ("payment", "price", "commission", "accruedInt"):
        value = row.get(key)
        if value is not None and value != {}:
            fields[key] = money(value)
    for key in ("quantity", "quantityRest", "quantityDone"):
        if row.get(key) is not None:
            fields[key] = quantity_text(row[key])
    trades = row.get("tradesInfo")
    if trades is not None:
        if not isinstance(trades, dict):
            raise InvestError("invalid_response")
        fields["trades"] = [parse_trade(trade) for trade in rows(trades, "trades")]
    return fields


def parse_trade(row):
    trade = text_fields(row, "num", "date")
    if "date" in trade:
        trade["date"] = utc_text(trade["date"])
    if row.get("quantity") is not None:
        trade["quantity"] = quantity_text(row["quantity"])
    for key in ("price", "yield"):
        if row.get(key):
            trade[key] = money(row[key])
    if row.get("yieldRelative") is not None:
        trade["yieldRelative"] = quantity_text(row["yieldRelative"])
    return trade


def require_dict(value):
    if not isinstance(value, dict):
        raise InvestError("invalid_response")
    return value


def report_error(error):
    if error.code not in (400, 404):
        return None
    header = error.headers.get("x-error-code") if error.headers else None
    try:
        payload = json.loads(error.read(8192))
    except (ValueError, OSError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    code = str(payload.get("code"))
    message = str(payload.get("message", "")).strip().lower()
    supplied = {code, header, message.partition(":")[0].strip()}
    if "30058" in supplied or (code == "3" and "task not completed yet" in message):
        return "report_pending"
    if "50007" in supplied or (code == "5" and "task not found" in message):
        return "report_task_missing"
    return None


def read_only_accounts(accounts):
    access = {account.access for account in accounts}
    if FULL_ACCESS in access:
        raise InvestError("write_access")
    if READ_ONLY not in access or access - {READ_ONLY, NO_ACCESS}:
        raise InvestError("unverified_scope")


def decimal_text(value):
    text = format(value, "f")
    if value.is_zero():
        return "0"
    return text.rstrip("0").rstrip(".") if "." in text else text


def quotation(value):
    if not isinstance(value, dict):
        raise InvestError("invalid_response")
    units, nano = value.get("units", 0), value.get("nano", 0)
    if type(units) not in (int, str) or not INTEGER.fullmatch(str(units)) or type(nano) is not int:
        raise InvestError("invalid_response")
    units = int(units)
    if not -(2**63) <= units < 2**63 or not -10**9 < nano < 10**9 or units * nano < 0:
        raise InvestError("invalid_response")
    return Decimal(units) + Decimal(nano).scaleb(-9)


def money(value):
    amount = quotation(value)
    currency = value.get("currency")
    if not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
        raise InvestError("invalid_response")
    return {"value": decimal_text(amount), "currency": currency.upper()}


def rows(data, name):
    values = data.get(name)
    if values is None:
        return []
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise InvestError("invalid_response")
    return values


def optional(data, name, parse):
    if name in data:
        try:
            return parse(data[name])
        except InvestError:
            return None
    return None


def text_fields(data, *names):
    result = {name: data[name] for name in names if data.get(name) is not None}
    if any(not isinstance(value, str) for value in result.values()):
        raise InvestError("invalid_response")
    return result


def position(data):
    details = text_fields(data, "instrumentUid", "positionUid", "figi", "ticker", "classCode", "instrumentType")
    for name in ("quantity", "quantityLots", "expectedYield", "expectedYieldFifo"):
        value = optional(data, name, quotation)
        if value is not None:
            details[name] = decimal_text(value)
    for name in ("currentPrice", "averagePositionPrice", "averagePositionPriceFifo", "currentNkd", "dailyYield"):
        value = optional(data, name, money)
        if value is not None:
            details[name] = value
    return details


def verified_context(ca_file=None):
    context = ssl.create_default_context()
    if ca_file is not None:
        try:
            context.load_verify_locations(cafile=str(ca_file))
        except OSError:
            raise InvestError("invalid_ca_file") from None
    return context


def verified_opener(ca_file=None):
    return build_opener(HTTPSHandler(context=verified_context(ca_file)), NoRedirect())


def retry_after_seconds(header, *, fallback=60):
    if header.isascii() and header.isdecimal() and len(header)<=9:
        return min(int(header),7*86400)
    try:
        when = parsedate_to_datetime(header)
        if when.tzinfo:
            return min(7*86400,max(0,int((when-datetime.now(UTC)).total_seconds())+1))
    except (TypeError,ValueError,OverflowError):
        pass
    return fallback


class InvestClient:
    def __init__(self, token, *, timeout=10, opener=None, ca_file=None, paused=lambda: False, on_rate_limit=lambda _: None,
                 before_request=lambda _:None):
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise InvestError("invalid_token")
        self._token = token
        self.timeout = timeout
        self.ca_file = ca_file
        self.paused = paused
        self.on_rate_limit = on_rate_limit
        self.before_request = before_request
        self.opener = verified_opener(ca_file) if opener is None else opener

    def _post(self, method, payload):
        if method not in METHODS:
            raise InvestError("unsupported_method")
        return self._send(method, payload)

    def _send(self, method, payload):
        if method not in self.allowed_methods:
            raise InvestError("unsupported_method")
        if self.paused():
            raise InvestError("broker_pause_active")
        self.before_request(method)
        if self.paused():
            raise InvestError("broker_pause_active")
        request = Request(BASE_URL + method, data=json.dumps(payload).encode(), method="POST",
                          headers={"Authorization": "Bearer " + self._token, "Content-Type": "application/json",
                                   "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise InvestError("invalid_response")
            parsed = json.loads(body)
        except HTTPError as error:
            if error.code == 429:
                retry = error.headers.get("Retry-After", "") if error.headers else ""
                reset = error.headers.get("x-ratelimit-reset", "") if error.headers else ""
                hints = [delay for header in (retry,reset) if (delay := retry_after_seconds(header, fallback=None)) is not None]
                self.on_rate_limit(max(hints,default=60))
            domain_error = report_error(error) if method == "OperationsService/GetBrokerReport" else None
            error.close()
            raise InvestError(domain_error or HTTP_FAILURES.get(error.code, "unavailable")) from None
        except TimeoutError:
            raise InvestError("timeout") from None
        except URLError as error:
            if isinstance(error.reason, ssl.SSLCertVerificationError):
                raise InvestError("tls_verification_failed") from None
            if isinstance(error.reason, TimeoutError):
                raise InvestError("timeout") from None
            raise InvestError("unavailable") from None
        except (OSError, HTTPException):
            raise InvestError("unavailable") from None
        except (ValueError, RecursionError):
            raise InvestError("invalid_response") from None
        if not isinstance(parsed, dict):
            raise InvestError("invalid_response")
        return parsed

    allowed_methods = METHODS

    def get_accounts(self):
        result = self._post("UsersService/GetAccounts", {"status": "ACCOUNT_STATUS_ALL"})
        if result and "accounts" not in result:
            raise InvestError("invalid_response")
        accounts = []
        for row in rows(result, "accounts"):
            fields = text_fields(row, "id", "name", "type", "status", "accessLevel", "openedDate", "closedDate")
            if not fields.get("id"):
                raise InvestError("invalid_response")
            accounts.append(Account(fields["id"], fields.get("name") or fields["id"], fields.get("type", ""),
                                    fields.get("status", ""), fields.get("accessLevel", ""),
                                    fields.get("openedDate"), fields.get("closedDate")))
        return accounts

    def get_portfolio(self, account_id, currency="RUB"):
        result = self._post("OperationsService/GetPortfolio", {"accountId": account_id, "currency": currency})
        if result.get("accountId") != account_id:
            raise InvestError("invalid_response")
        total = money(result.get("totalAmountPortfolio"))
        if total["currency"] != currency:
            raise InvestError("unexpected_currency")
        daily = optional(result, "dailyYield", money)
        if daily is not None and daily["currency"] != currency:
            daily = None
        class_values = {kind: amount for kind, name in PORTFOLIO_CLASSES.items()
                        if (amount := optional(result, name, money)) is not None and amount["currency"] == currency}
        return Portfolio(total, optional(result, "expectedYield", quotation), daily,
                         optional(result, "dailyYieldRelative", quotation),
                         [position(row) for row in rows(result, "positions")], class_values)

    def get_positions(self, account_id):
        result = self._post("OperationsService/GetPositions", {"accountId": account_id})
        if result.get("accountId") != account_id:
            raise InvestError("invalid_response")
        loading = result.get("limitsLoadingInProgress", False)
        if not isinstance(loading, bool):
            raise InvestError("invalid_response")
        return {"money": [money(row) for row in rows(result, "money")],
                "blocked": [money(row) for row in rows(result, "blocked")],
                "state": "loading" if loading else "ready"}

    def fetch_operations(self, account_id, start_utc, end_utc, *, limit=200):
        start, end = utc_text(start_utc), utc_text(end_utc)
        if not 3 <= limit <= 1000 or start > end:
            raise InvestError("invalid_window")
        query = {"accountId": account_id, "from": start, "to": end, "limit": limit,
                 "withoutCommissions": False, "withoutTrades": False, "withoutOvernights": False}
        cursors = set()
        items = {}
        try:
            for _ in range(500):
                result = self._post("OperationsService/GetOperationsByCursor", dict(query))
                if result and not {"items", "hasNext", "nextCursor"}.intersection(result):
                    raise InvestError("invalid_response")
                for row in rows(result, "items"):
                    item = parse_operation(row, account_id)
                    if not start <= item["date"] <= end:
                        continue
                    previous = items.setdefault(item["id"], item)
                    if previous != item:
                        raise InvestError("operation_changed_during_read")
                has_next = result.get("hasNext", False)
                if not isinstance(has_next, bool):
                    raise InvestError("invalid_response")
                if not has_next:
                    return OperationWindow(start, end, tuple(items.values()))
                cursor = result.get("nextCursor")
                if not isinstance(cursor, str) or not cursor or cursor in cursors:
                    raise InvestError("repeated_cursor")
                cursors.add(cursor)
                query["cursor"] = cursor
        except InvestError as error:
            return OperationWindow(start, end, (), error.code)
        return OperationWindow(start, end, (), "operation_page_limit")

    def get_instrument(self, uid):
        fields = self._post("InstrumentsService/GetInstrumentBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid})
        item = require_dict(fields.get("instrument"))
        result = text_fields(item, "uid", "figi", "isin", "ticker", "classCode", "name", "currency", "sector", "instrumentType",
                             "instrumentKind", "first1dayCandleDate", "assetUid", "countryOfRisk", "countryOfRiskName")
        if result.pop("uid", None) != uid:
            raise InvestError("invalid_response")
        kind = result.get("instrumentType", "").lower()
        if not kind:
            kind = result.get("instrumentKind", "").removeprefix("INSTRUMENT_TYPE_").lower()
        return result | {"id": uid, "kind": kind, "priceUnit": "points" if kind in {"bond", "futures"} else "money",
                         "nominal": optional(item, "nominal", money)}

    def get_equity_profile(self, uid, kind):
        method = {"share":"ShareBy","etf":"EtfBy"}[kind]
        result = self._post(f"InstrumentsService/{method}",{"idType":"INSTRUMENT_ID_TYPE_UID","id":uid})
        item = require_dict(result.get("instrument"))
        if item.get("uid") != uid:
            raise InvestError("invalid_response")
        return text_fields(item,"sector","countryOfRisk","isin")

    def get_currency_terms(self, uid, *, figi=None):
        key,kind=(figi,"FIGI") if figi else (uid,"UID")
        result = self._post("InstrumentsService/CurrencyBy",{"idType":"INSTRUMENT_ID_TYPE_"+kind,"id":key})
        item = require_dict(result.get("instrument"))
        code, settlement = item.get("isoCurrencyName"),item.get("currency")
        if (item.get(kind.lower())!=key or not all(isinstance(value,str) and CURRENCY.fullmatch(value) for value in (code,settlement))
                or code.casefold()==settlement.casefold()):
            raise InvestError("currency_trade_unverified")
        return text_fields(item,"figi","ticker","classCode","name") | {
            "id":uid,"kind":"currency","isoCurrencyName":code.upper(),"currency":settlement.upper()}

    def get_daily_candles(self, instrument, start, end):
        result = self._post("MarketDataService/GetCandles", {
            "instrumentId": instrument["id"], "from": start, "to": end, "interval": "CANDLE_INTERVAL_DAY",
        })
        currency = result.get("priceCurrency") or instrument.get("currency")
        if not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
            currency = None
        candles = []
        for row in rows(result, "candles"):
            if row.get("isComplete") is not True:
                continue
            prices = {side: decimal_text(quotation(row[side])) for side in ("open", "high", "low", "close")
                      if row.get(side) is not None}
            if "close" not in prices:
                raise InvestError("invalid_response")
            candles.append({"time": utc_text(row.get("time")), "currency": currency.upper() if currency else None,
                            "unit": instrument["priceUnit"], "source": "t-invest-rest"} | prices)
        return candles

    def get_issuer_events(self, instrument, start, end):
        if instrument["kind"] == "bond":
            method, field, day, payment, kind = ("InstrumentsService/GetBondCoupons", "events", "couponDate",
                                                  "payOneBond", "coupon")
        elif instrument["kind"] == "share":
            method, field, day, payment, kind = ("InstrumentsService/GetDividends", "dividends", "paymentDate",
                                                  "dividendNet", "dividend")
        else:
            return []
        result = self._post(method, {"instrumentId": instrument["id"], "from": start, "to": end})
        events = []
        for row in rows(result, field):
            occurred = row.get(day)
            rights = row.get("recordDate") if kind == "dividend" else row.get("fixDate")
            reference = rights if kind == "dividend" else occurred
            if occurred and reference:
                dividend_type = row.get("dividendType") if kind=="dividend" else None
                classification = str(dividend_type).strip().lower()
                status = "canceled" if classification in {"cancelled","canceled"} else "announced"
                events.append({"time": utc_text(occurred), "amount": optional(row, payment, money),
                               "sourceTime": utc_text(reference), "rightsTime": utc_text(rights) if rights else None,
                               "kind": kind, "status": status, "source": "t-invest-rest",
                               **({"regular":classification=="regular cash"} if classification not in {"none",""} else {})})
        return events

    def get_bond_redemptions(self, uid, start, end):
        result = self._post("InstrumentsService/GetBondEvents", {"instrumentId": uid, "from": start, "to": end,
                                                                 "type": "EVENT_TYPE_MTY"})
        events = []
        for row in rows(result, "events"):
            if row.get("eventType") != "EVENT_TYPE_MTY" or not row.get("eventDate"):
                continue
            rights = row.get("fixDate")
            kind = "amortization" if row.get("operationType") in {"CA", "OA"} else "redemption"
            events.append({"time": utc_text(row.get("payDate") or row["eventDate"]),
                           "amount": optional(row, "payOneBond", money), "sourceTime": utc_text(row["eventDate"]),
                           "rightsTime": utc_text(rights) if rights else None, "kind": kind,
                           "status": "default" if row.get("execution") in {"D", "TD", "T"} else "announced",
                           "source": "t-invest-rest"})
        return events

    def get_bond_terms(self, uid, start, end):
        details = self._post("InstrumentsService/BondBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid})
        instrument = require_dict(details.get("instrument"))
        if instrument.get("uid") != uid:
            raise InvestError("invalid_response")
        description = money(instrument.get("nominal"))
        result = self._post("InstrumentsService/GetAccruedInterests", {"instrumentId": uid, "from": start, "to": end})
        terms = []
        for row in rows(result, "accruedInterests"):
            nominal = optional(row, "nominal", quotation)
            relative = optional(row, "valuePercent", quotation)
            accrued = optional(row, "value", quotation)
            if nominal is None or relative is None or accrued is None or nominal <= 0:
                continue
            if abs(nominal * relative / 100 - accrued) > Decimal("0.02"):
                continue
            currency = description["currency"]
            terms.append({"time": utc_text(row.get("date")), "source": "t-invest-rest-accrued-interests",
                          "nominal": {"value": decimal_text(nominal), "currency": currency},
                          "aci": {"value": decimal_text(accrued), "currency": currency}})
        return terms

    def get_bond_profile(self, uid):
        response = self._post("InstrumentsService/BondBy", {"idType":"INSTRUMENT_ID_TYPE_UID","id":uid})
        item = require_dict(response.get("instrument"))
        if item.get("uid") != uid:
            raise InvestError("invalid_response")
        fields = text_fields(item,"maturityDate","countryOfRisk","sector")
        return fields | {"nominal":optional(item,"nominal",money),"frequency":item.get("couponQuantityPerYear"),
                         "fixed":item.get("floatingCouponFlag") is False and item.get("amortizationFlag") is False
                         and item.get("perpetualFlag") is not True,
                         "amortizing":item.get("amortizationFlag") is True}

    def get_bond_offers(self, uid, start, end):
        payload = self._post("InstrumentsService/GetBondEvents", {"instrumentId":uid,"from":start,"to":end,"type":"EVENT_TYPE_CALL"})
        return [utc_text(row["eventDate"]) for row in rows(payload,"events")
                if row.get("eventType")=="EVENT_TYPE_CALL" and row.get("eventDate")]

    def get_fundamentals(self, assets):
        payload = self._post("InstrumentsService/GetAssetFundamentals", {"assets":assets})
        result = {}
        for row in rows(payload,"fundamentals"):
            uid, ratio = row.get("assetUid"),row.get("peRatioTtm")
            if uid in assets and isinstance(ratio,(int,float)) and not isinstance(ratio,bool) and 0 < ratio < 1e7:
                result[uid] = decimal_text(Decimal(str(ratio)))
        return result

    def generate_report(self, account, start, end):
        data = self._post("OperationsService/GetBrokerReport", {
            "generateBrokerReportRequest": {"accountId": account, "from": start, "to": end},
        })
        detail = require_dict(data.get("generateBrokerReportResponse"))
        task = detail.get("taskId")
        if not isinstance(task, str) or not task:
            raise InvestError("invalid_response")
        return task

    def read_report(self, task):
        page = 1
        index_base = None
        export = []
        while page <= 1000:
            result = self._post("OperationsService/GetBrokerReport", {
                "getBrokerReportRequest": {"taskId": task, "page": page},
            })
            response = require_dict(result.get("getBrokerReportResponse"))
            if response.get("taskId", task) != task:
                raise InvestError("invalid_response")
            count = response.get("pagesCount", 0)
            received = response.get("page", 0)
            if type(count) is not int or type(received) is not int or not 0 <= count <= 1000:
                raise InvestError("invalid_response")
            if index_base is None:
                if received not in (0, 1):
                    raise InvestError("report_page_mismatch")
                index_base, expected_pages = received, count
            if count != expected_pages or received != page + index_base - 1:
                raise InvestError("report_page_mismatch")
            export.extend(rows(response, "brokerReport"))
            if page >= count:
                expected_items = response.get("itemsCount", len(export))
                if type(expected_items) is not int or len(export) != expected_items:
                    raise InvestError("report_item_count_mismatch")
                return export
            page += 1
        raise InvestError("report_page_mismatch")
