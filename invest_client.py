"""Limited, read-only REST client for T-Investments."""

import json
import re
import ssl
from dataclasses import dataclass, field
from decimal import Decimal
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


class InvestClient:
    def __init__(self, token, *, timeout=10, opener=None, ca_file=None):
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise InvestError("invalid_token")
        self._token = token
        self.timeout = timeout
        self.opener = self._opener(ca_file) if opener is None else opener

    @staticmethod
    def _opener(ca_file):
        context = ssl.create_default_context()
        if ca_file is not None:
            try:
                context.load_verify_locations(cafile=str(ca_file))
            except OSError:
                raise InvestError("invalid_ca_file") from None
        return build_opener(HTTPSHandler(context=context), NoRedirect())

    def _post(self, method, payload):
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
            error.close()
            raise InvestError(HTTP_FAILURES.get(error.code, "unavailable")) from None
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
        return Portfolio(total, optional(result, "expectedYield", quotation), daily,
                         optional(result, "dailyYieldRelative", quotation),
                         [position(row) for row in rows(result, "positions")])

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
