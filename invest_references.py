"""Fetch dated reference observations from official public sources."""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
from functools import cached_property
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request
from xml.etree import ElementTree as ET

from invest_client import InvestError, decimal_text, verified_opener

FX_CODES = {"USD":"R01235", "EUR":"R01239", "CNY":"R01375", "HKD":"R01200", "KZT":"R01335",
            "CHF":"R01775", "GBP":"R01035", "JPY":"R01820"}
CBR = "https://www.cbr.ru/scripts/XML_dynamic.asp"
MOEX_INDEX = "https://iss.moex.com/iss/history/engines/stock/markets/index/securities/"
BENCHMARKS = ("IMOEX","MCFTR")
MOEX_CALENDAR = "https://iss.moex.com/iss/calendars/stock.json"


def read_table(data, key):
    table = data.get(key, {})
    columns = table.get("columns", [])
    rows = table.get("data", [])
    if not columns or not isinstance(rows, list) or any(len(row) != len(columns) for row in rows):
        raise InvestError("reference_schema_unavailable")
    return (dict(zip(columns, row, strict=True)) for row in rows)


class InvestReferences:
    def __init__(self, database, opener=None, *, ca_file=None):
        self.database = database
        self.opener = opener
        self.ca_file = ca_file
        with closing(sqlite3.connect(database, timeout=10)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS invest_reference (
                    kind TEXT NOT NULL, subject TEXT NOT NULL, day TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(kind, subject, day)
                );
                CREATE TABLE IF NOT EXISTS invest_reference_coverage (
                    kind TEXT NOT NULL, subject TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                    PRIMARY KEY(kind, subject, start, end)
                );
            """)

    @cached_property
    def _cbr_opener(self):
        return self.opener if self.opener is not None else verified_opener()

    @cached_property
    def _moex_opener(self):
        return self.opener if self.opener is not None else verified_opener(self.ca_file)

    def _download(self, url, query):
        request = Request(url + "?" + urlencode(query), headers={"User-Agent": "Finance Hub local reference reader"})
        opener = self._cbr_opener if url == CBR else self._moex_opener
        try:
            with opener.open(request, timeout=7) as response:
                data = response.read(4 * 1024 * 1024 + 1)
        except (URLError, OSError):
            raise InvestError("reference_unavailable") from None
        if len(data) > 4 * 1024 * 1024:
            raise InvestError("reference_response_too_large")
        return data

    def _json(self, url, query):
        try:
            result = json.loads(self._download(url, query))
        except ValueError:
            raise InvestError("reference_schema_unavailable") from None
        if not isinstance(result, dict):
            raise InvestError("reference_schema_unavailable")
        return result

    def refresh_fx(self, currency, first, last):
        code = FX_CODES.get(currency)
        if not code:
            raise InvestError("unsupported_fx")
        seed = date.fromisoformat(first) - timedelta(days=10)
        query = {"date_req1":seed.strftime("%d/%m/%Y"), "date_req2":date.fromisoformat(last).strftime("%d/%m/%Y"),
                 "VAL_NM_RQ":code}
        data = self._download(CBR, query)
        try:
            root = ET.fromstring(data)
            rates = {}
            for row in root.findall("Record"):
                day = datetime.strptime(row.attrib["Date"], "%d.%m.%Y").date().isoformat()
                value = Decimal(row.findtext("Value").replace(",", "."))
                nominal = Decimal(row.findtext("Nominal"))
                if not value.is_finite() or not nominal.is_finite() or min(value, nominal) <= 0:
                    raise InvestError("reference_schema_unavailable")
                rates[day] = {"value": decimal_text(value), "nominal": decimal_text(nominal), "source":"cbr"}
        except (ET.ParseError, KeyError, ValueError, TypeError, AttributeError, DecimalException):
            raise InvestError("reference_schema_unavailable") from None
        if not rates:
            raise InvestError("reference_period_empty")
        self.store("fx", currency, first, last, rates)

    def refresh_index(self, first, last, symbol="MCFTR"):
        if symbol not in BENCHMARKS:
            raise InvestError("unknown_benchmark")
        index, observed = 0, {}
        for _ in range(200):
            result = self._json(MOEX_INDEX+symbol+".json", {"from":first,"till":last,"start":index})
            for row in read_table(result, "history"):
                if row.get("TRADEDATE") and row.get("CLOSE") is not None:
                    observed[row["TRADEDATE"]] = {"value":str(row["CLOSE"]), "source":"moex-iss"}
            cursor = next(read_table(result, "history.cursor"), None)
            if cursor is None:
                raise InvestError("reference_schema_unavailable")
            start, size, total = (cursor.get(key) for key in ("INDEX", "PAGESIZE", "TOTAL"))
            if any(type(value) is not int for value in (start, size, total)) or start != index or size <= 0:
                raise InvestError("reference_cursor_invalid")
            index = start + size
            if index >= total:
                self.store("benchmark", symbol, first, last, observed)
                return
        raise InvestError("reference_page_limit")

    def refresh_calendar(self, first, last):
        start, finish = date.fromisoformat(first), date.fromisoformat(last)
        observed = {}
        for year in range(start.year, finish.year + 1):
            begin, end = max(start, date(year, 1, 1)), min(finish, date(year, 12, 31))
            result = self._json(MOEX_CALENDAR, {"from":begin.isoformat(),"till":end.isoformat(),
                                               "show_all_days":1,"iss.only":"off_days"})
            for row in read_table(result, "off_days"):
                if row.get("tradedate") and row.get("is_traded") in (0, 1):
                    observed[row["tradedate"]] = {"open":bool(row["is_traded"]), "source":"moex-iss",
                                                 "sessionDate":row.get("trade_session_date")}
        if not observed:
            raise InvestError("reference_period_empty")
        self.store("calendar", "MOEX_STOCK", first, last, observed)

    def store(self, kind, scope, first, last, items):
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("""INSERT INTO invest_reference VALUES (?,?,?,?)
                ON CONFLICT(kind, subject, day) DO UPDATE SET payload=excluded.payload""",
                           ((kind, scope, day, json.dumps(detail)) for day, detail in items.items()))
            db.execute("INSERT OR IGNORE INTO invest_reference_coverage VALUES (?,?,?,?)", (kind, scope, first, last))
