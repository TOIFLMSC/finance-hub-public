"""Local desktop web app for reviewing the verified T-Bank snapshot."""
import argparse
import csv
import getpass
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import threading
import warnings
import webbrowser
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from invest_client import InvestError, utc_text
from openai_subscription_research import DEFAULT_MODEL, KEY_FILENAME, OpenAIResearch
from spending import (
    bank_evidence,
    initialize_spending,
    list_spending_operations,
    save_bank_evidence,
    spending_operation,
    summarize_spending,
    update_operation_details,
)
from subscription_ai import SubscriptionAI, initialize_subscription_ai
from subscription_forecast import (
    ReviewConflict,
    forecast_subscriptions,
    initialize_subscription_review,
    linked_candidates,
    mark_manual_decision,
    review_items,
    save_subscription_review,
    subscription_review,
    sync_evidence_versions,
    validate_date,
)

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "private-data"
DB = DATA / "finance-hub.sqlite3"
MOSCOW = timezone(timedelta(hours=3))
STATUSES = {"candidate", "confirmed", "review", "rejected"}
BANK_HEADERS = {"Дата операции", "Имя счёта", "Описание", "Категория по-умолчанию",
                "Ваша категория", "Валюта операции", "Сумма операции", "Статус", "Учёт в аналитике"}
CANDIDATE_HEADERS = {"Номера записей CSV (от 1 без заголовка)", "Наблюдений", "Валюта операции",
                     "Списано по выбранным строкам", "Последняя сумма", "Основание проверки",
                     "Периодичность", "Критерий выбора"}
AMOUNT_FORMAT = re.compile(
    r"[+-]?(?:(?:\d+|\d{1,3}(?:[ \xa0]\d{3})+)(?:[.,]\d*)?|[.,]\d+)", re.ASCII
)
BRIDGE_ORIGIN = "chrome-extension://okhhdacjcbflagpdpgdplaolnnafbopo"
STATIC = {"/OFL.txt": ("web/OFL.txt", "text/plain; charset=utf-8"),
          "/Manrope.ttf": ("web/Manrope.ttf", "font/ttf"),
          "/dashboard.js": ("web/dashboard.js", "text/javascript; charset=utf-8"),
          "/dashboard.css": ("web/dashboard.css", "text/css; charset=utf-8"),
          "/": ("web/index.html", "text/html; charset=utf-8"),
          "/favicon.ico": ("web/favicon.ico", "image/x-icon"),
          "/app.js": ("web/app.js", "text/javascript; charset=utf-8"),
          "/investments.js": ("web/investments.js", "text/javascript; charset=utf-8"),
          "/strategy.js": ("web/strategy.js", "text/javascript; charset=utf-8"),
          "/replenishment.js": ("web/replenishment.js", "text/javascript; charset=utf-8"),
          "/replenishment.css": ("web/replenishment.css", "text/css; charset=utf-8"),
          "/invest-home.js": ("web/invest-home.js", "text/javascript; charset=utf-8"),
          "/invest-chart-details.js": ("web/invest-chart-details.js", "text/javascript; charset=utf-8"),
          "/invest-home-tools.js": ("web/invest-home-tools.js", "text/javascript; charset=utf-8"),
          "/invest-journal.js": ("web/invest-journal.js", "text/javascript; charset=utf-8"),
          "/invest-analytics.js": ("web/invest-analytics.js", "text/javascript; charset=utf-8"),
          "/invest-analysis.js": ("web/invest-analysis.js", "text/javascript; charset=utf-8"),
          "/spending.js": ("web/spending.js", "text/javascript; charset=utf-8"),
          "/subscription-review.js": ("web/subscription-review.js", "text/javascript; charset=utf-8"),
          "/styles.css": ("web/styles.css", "text/css; charset=utf-8")}


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS batch (signature TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS operation (
                id INTEGER PRIMARY KEY, occurred TEXT, account TEXT, merchant TEXT,
                category TEXT, currency TEXT, cents INTEGER, status TEXT, in_analytics INTEGER);
            CREATE TABLE IF NOT EXISTS series (
                id TEXT PRIMARY KEY, label TEXT, confidence TEXT, cadence TEXT, reason TEXT);
            CREATE TABLE IF NOT EXISTS link (
                seq TEXT REFERENCES series(id), op INTEGER PRIMARY KEY REFERENCES operation(id));
            CREATE TABLE IF NOT EXISTS decision (id TEXT PRIMARY KEY, status TEXT NOT NULL);
        """)
        initialize_spending(db)
        initialize_subscription_review(db)
        initialize_subscription_ai(db)
        yield db
    finally:
        db.close()


def read_rows(blob, *, strict=False):
    return csv.DictReader(io.StringIO(blob.decode("utf-8-sig"), newline=""), delimiter=";", strict=strict)


def checked_csv_rows(blob, required_headers):
    reader = read_rows(blob, strict=True)
    headers = reader.fieldnames or []
    if not required_headers.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError("Файл не содержит ожидаемый заголовок CSV")
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Неполная строка CSV")
        yield row


def read_bank_rows(blob):
    for row in checked_csv_rows(blob, BANK_HEADERS):
        required_values = (row[name].strip() for name in ("Имя счёта", "Описание", "Валюта операции", "Статус"))
        if not all(required_values) or row["Учёт в аналитике"] not in ("Да", "Нет"):
            raise ValueError("Не удалось проверить обязательные поля операции")
        yield row


def cents(value):
    value = value.strip()
    if not AMOUNT_FORMAT.fullmatch(value):
        raise ValueError("Некорректная денежная сумма")
    amount = Decimal(value.replace(" ", "").replace("\xa0", "").replace(",", "."))
    numerator, denominator = amount.as_integer_ratio()
    minor_units, remainder = divmod(numerator * 100, denominator)
    if remainder:
        raise ValueError("Некорректная денежная сумма")
    return minor_units


def import_snapshot(db, bank_path, series_path, *, require_empty=False):
    bank_blob, series_blob = bank_path.read_bytes(), series_path.read_bytes()
    bank_digest = hashlib.sha256(bank_blob).hexdigest()
    series_digest = hashlib.sha256(series_blob).hexdigest()
    signature = "v2:" + bank_digest + ":" + series_digest
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM batch WHERE signature=?", (signature,)).fetchone():
            return
        if require_empty and db.execute("SELECT 1 FROM operation LIMIT 1").fetchone():
            raise ValueError("Для начального импорта нужна пустая база")
        for table in ("link", "series", "operation", "batch"):
            db.execute("DELETE FROM " + table)
        ops = {}
        evidence = {}
        for i, row in enumerate(read_bank_rows(bank_blob), 1):
            when = datetime.strptime(row["Дата операции"], "%d.%m.%Y %H:%M:%S").isoformat()
            op = (i, when, row["Имя счёта"], row["Описание"],
                  row["Ваша категория"].strip() or row["Категория по-умолчанию"],
                  row["Валюта операции"], cents(row["Сумма операции"]),
                  row["Статус"], int(row["Учёт в аналитике"] == "Да"))
            ops[i] = op
            evidence[i] = bank_evidence(row)
        if not ops:
            raise ValueError("В срезе нет операций")
        db.executemany("INSERT INTO operation VALUES (?,?,?,?,?,?,?,?,?)", ops.values())
        for key, details in evidence.items():
            save_bank_evidence(db, key, details)
        occurrences = Counter()
        identities = {}
        for i, op in ops.items():
            evidence = (op[1], op[2], op[3], op[5], op[6], op[7])
            occurrences[evidence] += 1
            identities[i] = (*evidence, occurrences[evidence])
        candidates = list(checked_csv_rows(series_blob, CANDIDATE_HEADERS))
        if not candidates:
            raise ValueError("Отсутствует проверенная очередь кандидатов")
        for row in candidates:
            refs = [int(i) for i in row["Номера записей CSV (от 1 без заголовка)"].split(",")]
            selected = sorted((ops[i] for i in refs), key=lambda op: (op[1], op[0]))
            last = selected[-1]
            if (len(refs) != int(row["Наблюдений"]) or len(refs) != len(set(refs))
                    or any(op[7] != "Ок" or op[6] >= 0 or op[5] != row["Валюта операции"] for op in selected)
                    or -sum(op[6] for op in selected) != cents(row["Списано по выбранным строкам"])
                    or -last[6] != cents(row["Последняя сумма"])):
                raise ValueError("Список кандидатов расходится с выгрузкой")
            identity = sorted(identities[i] for i in refs)
            key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            legacy = [(op[1], op[2], op[3], op[5], op[6], op[0]) for op in selected]
            legacy_key = hashlib.sha256(json.dumps(legacy, ensure_ascii=False).encode()).hexdigest()
            db.execute("INSERT OR IGNORE INTO decision SELECT ?,status FROM decision WHERE id=?", (key, legacy_key))
            db.execute("INSERT INTO series VALUES (?,?,?,?,?)",
                       (key, last[3], row["Основание проверки"], row["Периодичность"], row["Критерий выбора"]))
            db.executemany("INSERT INTO link VALUES (?,?)", [(key, i) for i in refs])
        db.execute("INSERT INTO batch VALUES (?)", (signature,))
        sync_evidence_versions(db)


def snapshot(db):
    with db:
        db.execute("BEGIN")
        ops = [dict(r) for r in db.execute("SELECT * FROM operation ORDER BY occurred DESC, id")]
        series = {r["id"]: dict(r, operations=[]) for r in db.execute("""
            SELECT s.*, coalesce(d.status, 'candidate') AS status FROM series s
            LEFT JOIN decision d ON s.id=d.id ORDER BY label, id""")}
        for row in db.execute("SELECT seq,op FROM link ORDER BY op"):
            series[row["seq"]]["operations"].append(row["op"])
        if db.execute("SELECT 1 FROM subscription_ai_job WHERE state='determined' LIMIT 1").fetchone():
            for item in review_items(db):
                if item["decisionSource"] == "ai":
                    series[item["id"]]["status"] = item["status"]
        return {"operations": ops, "series": list(series.values())}


def set_decision(db, key, status):
    if status not in STATUSES:
        raise ValueError("Неизвестный статус")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM series WHERE id=?", (key,)).fetchone():
            raise ValueError("Серия отсутствует")
        mark_manual_decision(db, key, status)
        sync_evidence_versions(db)


def invest_dates(parameters):
    today = datetime.now(MOSCOW).date()
    first = date.fromisoformat(parameters.get("from") or today.replace(day=1).isoformat())
    last = date.fromisoformat(parameters.get("to") or today.isoformat())
    if first > last:
        raise ValueError("Неверный период")
    return first, last


def invest_period(parameters, zone=MOSCOW):
    first, last = invest_dates(parameters)
    return (utc_text(datetime.combine(first, time.min, zone).isoformat()),
            utc_text(datetime.combine(last, time.max, zone).isoformat()))


def invest_query(query):
    fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
    if any(len(value) != 1 or len(value[0]) > 160 for value in fields.values()):
        raise ValueError("Неверные параметры")
    return {key: value[0] for key, value in fields.items()}


def spending_query(query):
    fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=20)
    if fields.keys() - {"start", "end", "account", "currency", "mode", "merchant", "category", "kind", "status", "q", "page"} or any(
        (key != "account" and len(values) != 1) or any(len(value) > 200 for value in values)
        for key, values in fields.items()
    ):
        raise ValueError("Проверьте фильтры расходов")
    today = datetime.now(MOSCOW).date()
    get = lambda key, default="": fields.get(key, [default])[0] or default
    return {"start":get("start", today.replace(day=1).isoformat()), "end":get("end", today.isoformat()),
            "accounts":[value for value in fields.get("account", ()) if value], "currency":get("currency", "RUB"),
            "category":get("category"), "merchant":get("merchant"), "kind":get("kind"), "status":get("status"),
            "q":get("q"), "page":int(get("page", "1")), "mode":get("mode", "all")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, payload, mime="application/json; charset=utf-8", *, download=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="' + download + '"')
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"localhost:{port}", f"127.0.0.1:{port}"}

    def read_database(self):
        return connect(self.server.database)

    def do_GET(self):
        if not self.valid_host():
            return self.reply(403, {})
        if self.path == "/healthz":
            revision = getattr(self.server, "release_revision", None)
            return self.reply(200, {"status": "ok", "revision": revision}) if revision else self.reply(404, {})
        if self.path == "/api/invest/updates":
            return self.invest_update_events()
        if self.path.startswith("/api/invest/"):
            return self.read_investment()
        if urlsplit(self.path).path in {"/api/spend/subscriptions", "/api/spend/subscription"}:
            return self.read_subscriptions()
        if self.path.startswith("/api/spend/"):
            return self.read_spending()
        if self.path == "/api/health":
            return self.reply(200, {"application": "finance-hub"})
        if self.path == "/api/sync":
            return self.reply(200, self.server.sync.status())
        if self.path in STATIC:
            name, mime = STATIC[self.path]
            return self.reply(200, (ROOT / name).read_bytes(), mime)
        if self.path == "/api/snapshot":
            with self.read_database() as db:
                return self.reply(200, snapshot(db))
        return self.reply(404, {})

    def read_subscriptions(self):
        target = urlsplit(self.path)
        try:
            fields = invest_query(target.query)
            with self.read_database() as db:
                db.execute("BEGIN")
                if target.path.endswith("/subscriptions") and not fields.keys() - {"start", "months"}:
                    start = validate_date(fields["start"]) if fields.get("start") else datetime.now(MOSCOW).date().isoformat()
                    result = forecast_subscriptions(db, date.fromisoformat(start), int(fields.get("months") or 12))
                elif target.path.endswith("/subscription") and fields.get("id") and not fields.keys() - {"id", "q"}:
                    result = subscription_review(db, fields["id"])
                    result["linkCandidates"] = linked_candidates(db, fields["id"], fields.get("q", ""))
                else:
                    raise ValueError("Проверьте параметры подписок")
            return self.reply(200, result)
        except (ValueError, OverflowError) as error:
            return self.reply(400, {"error":str(error)})
        except LookupError:
            return self.reply(404, {"error":"Серия не найдена"})
        except sqlite3.Error:
            return self.reply(503, {"error":"Подписки временно недоступны"})

    def read_spending(self):
        request = urlsplit(self.path)
        if request.path not in {"/api/spend/overview", "/api/spend/operations", "/api/spend/operation"}:
            return self.reply(404, {})
        try:
            with self.read_database() as db:
                db.execute("BEGIN")
                if request.path.endswith("/operation"):
                    fields = invest_query(request.query)
                    key = fields.get("id", "")
                    if fields.keys() - {"id", "q"} or not key.isascii() or not key.isdecimal():
                        raise ValueError("Укажите операцию")
                    summary = spending_operation(db, int(key), fields.get("q", ""))
                elif request.path.endswith("overview"):
                    filters = spending_query(request.query)
                    summary = summarize_spending(db, filters["start"], filters["end"], filters["accounts"], filters["currency"])
                else:
                    filters = spending_query(request.query)
                    summary = list_spending_operations(db, filters, filters["mode"])
            return self.reply(200, summary)
        except (ValueError, OverflowError):
            return self.reply(400, {"error":"Проверьте даты, валюту и фильтры расходов"})
        except LookupError:
            return self.reply(404, {"error":"Операция не найдена"})
        except sqlite3.Error:
            return self.reply(503, {"error":"История трат временно недоступна"})

    def read_investment(self):
        try:
            target = urlsplit(self.path)
            if target.path == "/api/invest/overview" and not target.query:
                overview = self.server.invest.overview()
                planner = getattr(self.server, "planner", None)
                if planner and getattr(self, "show_plan", True):
                    for account in overview["accounts"]:
                        plan = planner.read(account["id"])
                        if plan:
                            account["replenishment"] = {"state":plan["state"], "budget":plan.get("budget"),
                                                        "new":len(plan.get("candidates", []))}
                return self.reply(200, overview)
            if target.path == "/api/invest/replenishment":
                query = invest_query(target.query)
                if set(query) != {"account"}:
                    return self.reply(400, {})
                planner = getattr(self.server, "planner", None)
                plan = planner.read(query["account"]) if planner else None
                if plan and not getattr(self, "allow_orders", True):
                    plan = plan | {"trading": False}
                return self.reply(200, plan)
            if target.path == "/api/invest/quote":
                query = invest_query(target.query)
                if query.keys() != {"instrument"} or not query["instrument"]:
                    raise ValueError("Укажите один инструмент")
                return self.reply(200, {"quote":self.server.invest_streams.quote(query["instrument"])})
            if target.path in {"/api/invest/analytics", "/api/invest/payouts"}:
                return self.read_investment_analytics(target.path, invest_query(target.query))
            if target.path == "/api/invest/analysis":
                query = invest_query(target.query)
                if query.keys() - {"account","from","to","rate"}:
                    raise ValueError("Неверные параметры аналитики")
                first,last = (day.isoformat() for day in invest_dates(query))
                raw = query.get("rate")
                if raw and (not re.fullmatch(r"-?\d{1,3}(\.\d{1,4})?",raw) or not -100 < Decimal(raw) <= 100):
                    raise ValueError("Неверная ставка")
                result = self.server.invest_history.workspace(query.get("account") or None,first,last,datetime.now(MOSCOW).date(),raw or None)
                return self.reply(200,result)
            if target.path == "/api/invest/home/activity":
                query = invest_query(target.query)
                if query.keys() - {"account"}:
                    raise ValueError("Неверные параметры обзора")
                today = datetime.now(MOSCOW).date()
                account = query.get("account") or None
                history = self.server.invest_history
                activity = history.home.activity(account, today)
                try:
                    statistics = history.home_statistics(account, today)
                except (InvestError, sqlite3.Error):
                    statistics = {}
                return self.reply(200, activity | {"refresh":history.status("home-events", account),
                                                  "statistics":statistics})
            if target.path in {"/api/invest/operations", "/api/invest/operations.csv",
                               "/api/invest/market", "/api/invest/report"}:
                return self.read_investment_history(target.path, invest_query(target.query))
            if target.path != "/api/invest/portfolio":
                return self.reply(404, {})
            query = parse_qs(target.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
            account = query.get("account", [])
            if query.keys() != {"account"} or len(account) != 1 or not account[0]:
                return self.reply(400, {"error": "Укажите один брокерский счёт"})
            detail = self.server.invest.portfolio(account[0])
            return self.reply(200, detail) if detail is not None else self.reply(404, {})
        except (ValueError, OverflowError):
            return self.reply(400, {"error": "Проверьте параметры запроса"})
        except InvestError as error:
            return self.reply(400, {"error": error.code})
        except sqlite3.Error:
            return self.reply(503, {"error": "Инвестиционный снимок временно недоступен"})

    def invest_update_events(self):
        if not self.server.invest_event_slots.acquire(blocking=False):
            return self.reply(503, {"error":"Слишком много открытых вкладок"})
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.connection.settimeout(4)
            self.wfile.write(b"retry: 2500\n\n")
            token, limit = None, monotonic() + 180
            while monotonic() < limit:
                status, current = self.server.invest_updates.signals(token, 8)
                if status is None:
                    break
                if current == token:
                    self.wfile.write(b": heartbeat\n\n")
                else:
                    packet = f"id: {current}\ndata: {json.dumps(status, separators=(',', ':'))}\n\n"
                    self.wfile.write(packet.encode())
                self.wfile.flush()
                token = current
        except (OSError, ConnectionError):
            pass
        finally:
            self.server.invest_event_slots.release()

    def read_investment_analytics(self, path, query):
        if query.keys() - {"account", "from", "to"}:
            raise ValueError("Неверные параметры аналитики")
        first, last = (day.isoformat() for day in invest_dates(query))
        account = query.get("account") or None
        history = self.server.invest_history
        if path.endswith("/payouts"):
            return self.reply(200,history.payouts(account,first,last,datetime.now(MOSCOW).date()))
        result = history.analytics.read(account, first, last)
        return self.reply(200, result | {"refresh": history.status("analytics", account, first, last)})

    def read_investment_history(self, path, query):
        history = self.server.invest_history
        start, end = invest_period(query, UTC if path == "/api/invest/report" else MOSCOW)
        account = query.get("account") or None
        instrument = query.get("instrument") or None
        if path == "/api/invest/report":
            if not account:
                return self.reply(400, {"error": "Укажите брокерский счёт"})
            return self.reply(200, history.market.report(account, start, end) |
                              {"refresh": history.status("report", account, start, end)})
        if path == "/api/invest/market":
            if not instrument:
                return self.reply(400, {"error": "Укажите инструмент"})
            result = history.market.get_market_data(instrument, start, end)
            return self.reply(200, result | {"refresh": history.status("market", instrument, start, end)})
        filters = {"instrument": instrument, "kind": query.get("kind"), "state": query.get("state")}
        if path.endswith(".csv"):
            return self.reply(200, history.ledger.operations_csv(account, start, end, **filters),
                              "text/csv; charset=utf-8", download="finance-hub-operations.csv")
        page = int(query.get("page") or 1)
        result = history.ledger.get_operations(account, start, end, page=page, **filters)
        return self.reply(200, result | {"refresh": history.status("operations", account)})

    def do_POST(self):
        if not self.valid_host():
            return self.reply(403, {})
        if self.path in {"/api/bridge/job", "/api/bridge/result", "/api/bridge/upload"}:
            if self.headers.get("Origin") != BRIDGE_ORIGIN:
                return self.reply(403, {})
            try:
                if self.path.endswith("/job"):
                    job = self.server.sync.claim()
                    if job and getattr(self.server, "bridge_upload", False):
                        job["upload"] = True
                    return self.reply(200, job)
                if self.path.endswith("/upload"):
                    return self.read_bridge_upload()
                receipt = self.read_json(2048)
                return self.reply(200, self.server.sync.finish(receipt))
            except (ValueError, UnicodeError, TypeError):
                return self.reply(400, {"error": "Некорректный результат выгрузки"})
            except (sqlite3.Error, OSError):
                return self.reply(503, {"error": "Сервис временно недоступен"})
        if self.headers.get("Origin") != "http://" + self.headers["Host"]:
            return self.reply(403, {})
        return self.write_dashboard()

    def write_dashboard(self):
        if self.path == "/api/invest/replenishment":
            from invest_replenish import FAILURES
            planner = getattr(self.server, "planner", None)
            if not planner or self.headers.get("X-Finance-Action") != "replenishment":
                return self.reply(403, {"error":"disabled"})
            try:
                data = self.read_json(131072)
                result = planner.action(data)
            except FAILURES as error:
                return self.reply(409, {"error":error.code if isinstance(error,InvestError) else "unverified"})
            return self.reply(200, result)
        if self.path == "/api/spend/operation":
            return self.write_spending()
        if self.path == "/api/spend/subscription":
            return self.write_subscription()
        if self.path == "/api/sync":
            return self.reply(200, self.server.sync.request_now())
        if self.path == "/api/invest/refresh":
            updates = getattr(self.server, "invest_updates", None)
            if updates and updates.broker_paused():
                return self.reply(429, {"error":"rate_limit"})
            try:
                job = self.server.invest.request_refresh()
            except RuntimeError:
                return self.reply(503, {"error": "Обновление временно недоступно"})
            return self.reply(202 if job["jobId"] else 409, job)
        if self.path in {"/api/invest/operations/refresh", "/api/invest/analytics/refresh", "/api/invest/payouts/refresh",
                         "/api/invest/market", "/api/invest/report", "/api/invest/home/events/refresh", "/api/invest/analysis/refresh"}:
            return self.request_investment_history()
        if self.path != "/api/decision":
            return self.reply(404, {})
        try:
            data = self.read_json(1024)
            if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ("id","status")):
                return self.reply(400, {})
            with connect(self.server.database) as db:
                set_decision(db, data["id"], data["status"])
        except (ValueError, UnicodeError):
            return self.reply(400, {"error": "Проверьте данные решения"})
        except sqlite3.Error:
            return self.reply(503, {"error": "Не удалось сохранить решение. Повторите попытку."})
        self.reply(200, {"saved": True})

    def read_bridge_upload(self):
        from sync_service import MAX_DOWNLOAD_BYTES

        if not getattr(self.server, "bridge_upload", False):
            return self.reply(404, {})
        job = self.headers.get("X-Finance-Hub-Job", "")
        size = int(self.headers.get("Content-Length", "0"))
        if (not re.fullmatch(r"[a-f0-9]{32}", job) or not 0 < size <= MAX_DOWNLOAD_BYTES
                or self.headers.get_content_type() != "text/csv"):
            return self.reply(400, {})
        self.connection.settimeout(30)
        blob = self.rfile.read(size)
        if len(blob) != size:
            return self.reply(503, {})
        return self.reply(200, self.server.sync.finish({"id": job, "status": "downloaded"}, uploaded=blob))

    def write_subscription(self):
        try:
            request = self.read_json(4096)
            with connect(self.server.database) as db:
                result = save_subscription_review(db, request)
            return self.reply(201 if request["action"] == "create" else 200, result)
        except ReviewConflict as error:
            return self.reply(409, {"error":str(error)})
        except (ValueError, OverflowError) as error:
            return self.reply(400, {"error":str(error)})
        except LookupError:
            return self.reply(404, {"error":"Серия не найдена"})
        except sqlite3.Error:
            return self.reply(503, {"error":"Изменения подписки не сохранены"})

    def write_spending(self):
        try:
            request = self.read_json(2048)
            operation_id = request.pop("id", None)
            with connect(self.server.database) as db:
                result = update_operation_details(db, operation_id, request)
            return self.reply(200, result)
        except (ValueError, UnicodeError) as error:
            return self.reply(400, {"error":str(error) if error.args else "Проверьте операцию"})
        except LookupError:
            return self.reply(404, {"error":"Операция не найдена"})
        except sqlite3.Error:
            return self.reply(503, {"error":"Изменения не сохранены"})

    def request_investment_history(self):
        updates = getattr(self.server, "invest_updates", None)
        if updates and updates.broker_paused():
            return self.reply(429, {"error":"rate_limit"})
        try:
            data = self.read_json(2048)
            if any(not isinstance(value, str) or len(value) > 160 for value in data.values()):
                raise ValueError("Проверьте параметры истории")
            history = self.server.invest_history
            account = data.get("account") or None
            if self.path == "/api/invest/home/events/refresh" and not data.keys() - {"account"}:
                job = history.request_home_events(account)
                return self.reply(202 if job["state"] == "loading" else 409, job)
            if self.path == "/api/invest/operations/refresh":
                job = history.request_operations(account)
                return self.reply(202 if job["state"] == "loading" else 409, job)
            if self.path in {"/api/invest/analytics/refresh","/api/invest/analysis/refresh"} and not data.keys() - {"account", "from", "to"}:
                first, last = (day.isoformat() for day in invest_dates(data))
                command = history.request_workspace if self.path.endswith("/analysis/refresh") else history.request_analytics
                job = command(account, first, last)
                return self.reply(202 if job["state"] == "loading" else 409, job)
            if self.path=="/api/invest/payouts/refresh" and not data.keys()-{"account","from","to"}:
                first,last=(day.isoformat() for day in invest_dates(data))
                job=history.request_payout_history(account,first,last)
                return self.reply(202 if job["state"]=="loading" else 409,job)
            start, end = invest_period(data, UTC if self.path == "/api/invest/report" else MOSCOW)
            window = datetime.fromisoformat(end) - datetime.fromisoformat(start)
            if self.path == "/api/invest/report" and account and window < timedelta(days=31):
                job = history.request_report(account, start, end)
                return self.reply(202 if job["state"] == "loading" else 409, job)
            if self.path == "/api/invest/market" and data.get("instrument") and window < timedelta(days=366):
                job = history.request_market(data["instrument"], start, end)
                return self.reply(202 if job["state"] == "loading" else 409, job)
        except (ValueError, OverflowError, InvestError):
            pass
        return self.reply(400, {"error": "Проверьте счёт, инструмент и выбранный период"})

    def read_json(self, limit):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= limit or self.headers.get_content_type() != "application/json":
            raise ValueError("Неверный формат запроса")
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError("Ожидался объект")  # noqa: TRY004 - malformed JSON input is a validation error
        return data


def open_runtime_stores(database, *, downloads=None, subscription_ai=False, ca_file=None):
    from invest_ledger import InvestLedger
    from invest_market import InvestMarket
    from invest_references import InvestReferences
    from invest_store import InvestStore
    from sync_service import SyncService

    with connect(database) as db, db:
        sync_evidence_versions(db)
    return (SyncService(database, downloads=downloads, subscription_ai=subscription_ai),
            InvestStore(database), InvestLedger(database), InvestMarket(database),
            InvestReferences(database, ca_file=ca_file))


def main():
    from functools import cache

    from invest_client import InvestClient, read_only_accounts
    from invest_credentials import (
        TOKEN_FILENAME,
        configure_token,
        load_runtime_token,
        load_token,
        write_encrypted_token,
    )
    from invest_historical import InvestHistorical
    from invest_history import InvestHistory
    from invest_streams import InvestStreams
    from invest_sync import InvestSync
    from invest_updates import InvestUpdater

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database", type=Path, default=DB)
    parser.add_argument("--downloads", type=Path, help="Папка загрузок Chrome, если она отличается от системной")
    parser.add_argument("--bridge-upload", action="store_true", help="Принимать выгрузки от локального помощника через туннель")
    parser.add_argument("--prepare-database", action="store_true", help="Подготовить схему базы без запуска службы")
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--import-bank", type=Path, help="Начальная выписка для пустой базы")
    parser.add_argument("--import-candidates", type=Path, help="Список кандидатов для начальной выписки")
    parser.add_argument("--configure-invest", action="store_true", help="Сохранить ключ Т-Инвестиций для чтения")
    parser.add_argument("--invest-token-file", type=Path, help="Путь к существующему DPAPI-файлу ключа")
    parser.add_argument("--invest-ca-file", type=Path, help="Дополнительный доверенный PEM для Т-Инвестиций")
    parser.add_argument("--configure-subscription-ai", action="store_true", help="Сохранить ключ OpenAI в Windows")
    parser.add_argument("--enable-subscription-ai", action="store_true", help="Включить платный ИИ-разбор подписок")
    parser.add_argument("--openai-api-key-file", type=Path, help="Путь к существующему DPAPI-файлу ключа OpenAI")
    parser.add_argument("--openai-model", default=DEFAULT_MODEL, help="Модель для Responses API с веб-поиском")
    parser.add_argument("--openai-merchant-labels", action="store_true", help="Разрешить отправку очищенных названий продавцов")
    args = parser.parse_args()
    token_path = args.invest_token_file or args.database.parent / TOKEN_FILENAME
    openai_path = args.openai_api_key_file or args.database.parent / KEY_FILENAME
    runtime_token_path = os.environ.get("FINANCE_HUB_INVEST_TOKEN_PATH")
    if runtime_token_path and args.invest_token_file:
        parser.error("Укажите один источник ключа Т-Инвестиций")
    if args.prepare_database:
        if args.configure_invest or args.configure_subscription_ai or args.import_bank or args.import_candidates:
            parser.error("Подготовку базы запускайте отдельной командой")
        args.database.parent.mkdir(parents=True, exist_ok=True)
        open_runtime_stores(args.database, downloads=args.downloads)
        return

    if args.configure_subscription_ai:
        if args.configure_invest or args.enable_subscription_ai or args.import_bank is not None or args.import_candidates is not None:
            parser.error("Настройте ключ OpenAI отдельной командой")
        if args.openai_api_key_file is not None or args.database.resolve() == openai_path.resolve():
            parser.error("Настройка записывает ключ OpenAI рядом с базой. --openai-api-key-file применяется при запуске")
        if sys.platform != "win32":
            parser.exit(1, "Для запуска передайте ключ через переменную OPENAI_API_KEY.\n")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                secret = getpass.getpass("Ключ OpenAI API: ").strip()
            if not re.fullmatch(r"sk-[A-Za-z0-9_-]{10,512}", secret):
                parser.exit(1, "Проверьте формат ключа OpenAI. Ключ не изменён.\n")
            write_encrypted_token(openai_path, secret)
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt, InvestError):
            parser.exit(1, "Не удалось сохранить ключ. Проверьте скрытый ввод в терминале и доступ к папке базы.\n")
        print("Ключ OpenAI сохранён в локальном хранилище Windows.")
        return

    def make_invest_client(token):
        return InvestClient(token, ca_file=args.invest_ca_file)

    @cache
    def verified_runtime_token():
        token = load_runtime_token(Path(runtime_token_path))
        read_only_accounts(make_invest_client(token).get_accounts())
        return token

    def has_invest_token():
        return bool(runtime_token_path) or token_path.is_file()

    if args.configure_invest:
        if args.import_bank is not None or args.import_candidates is not None:
            parser.error("Настройку инвестиций и импорт CSV запускайте отдельными командами")
        if args.invest_token_file is not None or args.database.resolve() == token_path.resolve():
            parser.error("Настройка записывает ключ рядом с базой. --invest-token-file применяется только при запуске")
        if sys.platform != "win32":
            parser.exit(1, "Хранилище ключа доступно в Windows. Раздел трат запускается без ключа.\n")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass("Ключ Т-Инвестиций только для чтения: ").strip()
            configure_token(token_path, token, client_factory=make_invest_client)
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
            parser.exit(1, "Откройте терминал с поддержкой скрытого ввода. Ключ не изменён.\n")
        except InvestError as error:
            parser.exit(1, f"Ключ не изменён ({error.code}). Проверьте права и доступность Т-Инвестиций.\n")
        print("Ключ сохранён в локальном хранилище Windows.")
        return
    if (args.import_bank is None) != (args.import_candidates is None):
        parser.error("Для начального импорта укажите оба CSV-файла")
    args.database.parent.mkdir(parents=True, exist_ok=True)
    if args.import_bank is not None:
        try:
            with connect(args.database) as db:
                import_snapshot(db, args.import_bank, args.import_candidates, require_empty=True)
        except (OSError, KeyError, ValueError, csv.Error, sqlite3.Error, OverflowError):
            parser.exit(1, "Начальный импорт не выполнен. Проверьте файлы и используйте пустую базу.\n")
        return
    ai = None
    if args.openai_merchant_labels and not args.enable_subscription_ai:
        parser.error("--openai-merchant-labels требует --enable-subscription-ai")
    if args.enable_subscription_ai:
        try:
            secret = os.environ.get("OPENAI_API_KEY") or load_token(openai_path)
            if not secret or not re.fullmatch(r"sk-[A-Za-z0-9_-]{10,512}", secret):
                raise InvestError("token_storage_failed")
        except InvestError:
            parser.exit(1, "ИИ-разбор запрошен, но ключ OpenAI недоступен. Настройте ключ или уберите --enable-subscription-ai.\n")
        provider = OpenAIResearch(secret, args.openai_model, allow_clean_labels=args.openai_merchant_labels)
        ai = SubscriptionAI(lambda: connect(args.database), provider.review_candidate, allow_clean_labels=args.openai_merchant_labels)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        if args.open_browser:
            with urlopen(url + "api/health", timeout=2) as response:
                if json.load(response) == {"application": "finance-hub"}:
                    webbrowser.open(url)
                    return
        raise
    with server:
        sync, store, ledger, market, references = open_runtime_stores(
            args.database, downloads=args.downloads, subscription_ai=ai is not None, ca_file=args.invest_ca_file)
        server.database = args.database
        server.sync = sync
        server.bridge_upload = args.bridge_upload
        server.release_revision = os.environ.get("PULL_CD_REVISION")

        instrument_lock=threading.Lock()
        free_at=0.0

        def pace_instrument_requests(method):
            nonlocal free_at
            if method.startswith("InstrumentsService/"):
                with instrument_lock:
                    current=monotonic()
                    scheduled=max(current,free_at)
                    free_at=scheduled+.35
                if scheduled>current:
                    sleep(scheduled-current)

        def client_factory():
            token = verified_runtime_token() if runtime_token_path else load_token(token_path)
            return InvestClient(token, ca_file=args.invest_ca_file, paused=updates.broker_paused,
                                on_rate_limit=updates.rate_limited,before_request=pace_instrument_requests) if token else None

        server.invest = InvestSync(store, client_factory, configured=has_invest_token)
        analytics = InvestHistorical(ledger, market, references)
        server.invest_history = InvestHistory(ledger, market, client_factory, analytics=analytics)
        server.invest_event_slots = threading.BoundedSemaphore(8)

        def reconcile_snapshot():
            outcome = server.invest.refresh_snapshot()
            overview = server.invest.store.read().get("latest", {})
            if outcome in {"rate_limit", "broker_pause_active"}:
                raise InvestError(outcome)
            if outcome not in {"updated", "unchanged", "empty"}:
                problem = overview.get("error") or next((entry["reason"] for entry in overview.get("accounts", [])
                                                        if entry.get("reason") == "rate_limit"), None)
                raise InvestError(problem or outcome)
            return overview["version"]

        updates = InvestUpdater(reconcile_snapshot, server.invest_history.reconcile_operations, configured=has_invest_token)
        from invest_replenish import configured
        server.planner = configured(args.database, server.invest, server.invest_history, args.invest_ca_file)
        if server.planner:
            updates.after_cycle = server.planner.reconcile
            def publish_plan():
                updates.data_published()
                updates.request_reconcile()
            server.planner.notify = publish_plan
        streams = InvestStreams(client_factory, server.invest, updates)
        server.invest_updates = updates
        server.invest_streams = streams
        server.invest.broker_paused = updates.broker_paused
        server.invest_history.broker_paused = updates.broker_paused
        server.invest_history.broker_retry_at = lambda: updates.status()["retryAt"]

        def notify_snapshot():
            try:
                version = server.invest.store.read().get("latest", {}).get("version")
            except sqlite3.Error:
                version = None
            updates.data_published(version)

        server.invest.on_published = notify_snapshot
        owner_socket = None
        try:
            if "FINANCE_OWNER_GRANTS" in os.environ:
                from toinex.owner_socket import start
                try:
                    owner_socket = start(server, os.environ["FINANCE_OWNER_GRANTS"])
                except (OSError, ValueError, KeyError):
                    print("Канал удалённого доступа недоступен.", file=sys.stderr, flush=True)
            if ai:
                ai.start()
            if has_invest_token():
                updates.start()
                streams.start()
            print(f"Finance Hub: http://127.0.0.1:{server.server_port}/", flush=True)
            if args.open_browser:
                webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if owner_socket:
                owner_socket.shutdown()
                owner_socket.server_close()
            if ai:
                ai.close()
            server.invest_history.stop()
            streams.close()
            updates.close()
            server.invest_history.close()
            server.invest.close()


if __name__ == "__main__":
    main()
