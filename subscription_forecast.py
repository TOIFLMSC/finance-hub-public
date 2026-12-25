"""Keep subscription decisions, edit versions, and calendar projections in local SQLite."""

import hashlib
import json
import re
from calendar import monthrange
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

from spending import coverage_for, is_charge, is_estimate
from subscription_ai import (
    candidate_inputs,
    candidate_jobs,
    decorate_candidate,
    enqueue_pending,
    payment_details_enabled,
)

CADENCES = {"день", "неделя", "месяц", "квартал", "год"}
KINDS = {"subscription", "recurring", "oneoff", "unknown"}
STATUSES = {"candidate", "confirmed", "review", "rejected"}
CURRENCY = re.compile(r"[A-Z]{3}", re.ASCII)
EDITABLE = {"label", "category", "kind", "status", "amount", "currency", "cadence", "nextDate", "cancelDate"}


class ReviewConflict(Exception):
    """A change was based on a previous version or an operation already belongs elsewhere."""


def initialize_subscription_review(db):
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_review (
        series TEXT PRIMARY KEY REFERENCES series(id) ON DELETE CASCADE,
        version INTEGER NOT NULL DEFAULT 1, fingerprint TEXT NOT NULL DEFAULT '',
        protected INTEGER NOT NULL DEFAULT 0, manual INTEGER NOT NULL DEFAULT 0,
        title TEXT, category TEXT, kind TEXT, amount INTEGER, currency TEXT,
        cadence TEXT, next_date TEXT, cancel_date TEXT, edited_at TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_link_hold (
        operation INTEGER PRIMARY KEY REFERENCES operation(id) ON DELETE CASCADE)""")


def linked_payments(db, key=None):
    query = """SELECT link.seq,o.id,o.occurred,o.account,o.merchant,o.category,o.cents,o.currency,o.status,
                       e.posted,e.kind,e.original,o.in_analytics,e.mcc
               FROM link JOIN operation o ON o.id=link.op LEFT JOIN spending_bank_evidence e ON e.operation=o.id"""
    params = (key,) if key is not None else ()
    if params:
        query += " WHERE link.seq=?"
    query += " ORDER BY o.occurred,o.id"
    payments = defaultdict(list)
    for series, identifier, when, account, merchant, category, value, currency, status, posted, kind, original, included, mcc in db.execute(query, params):
        payments[series].append({"id":identifier, "date":when[:10], "account":account, "label":merchant, "category":category,
                                 "cents":value, "currency":currency, "status":status, "posted":posted, "bankKind":kind,
                                 "bankCategory":original, "inAnalytics":bool(included), "mcc":mcc})
    return payments


def evidence_fingerprint(payments, descriptor=()):
    fields = ("id", "date", "posted", "bankKind", "cents", "currency", "status", "label", "account", "category",
              "bankCategory", "inAnalytics")
    values = [[row[field] for field in fields] for row in payments]
    return hashlib.sha256(json.dumps([list(descriptor), values], separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def sync_evidence_versions(db):
    payments = linked_payments(db)
    for key, *descriptor in db.execute("SELECT id,label,cadence,confidence,reason FROM series"):
        fingerprint = evidence_fingerprint(payments[key], descriptor)
        db.execute("""INSERT INTO subscription_review (series,fingerprint) VALUES (?,?)
            ON CONFLICT(series) DO UPDATE SET fingerprint=excluded.fingerprint,version=subscription_review.version+1
            WHERE subscription_review.fingerprint<>excluded.fingerprint AND subscription_review.fingerprint<>''""", (key, fingerprint))
        db.execute("UPDATE subscription_review SET fingerprint=? WHERE series=? AND fingerprint=''", (fingerprint, key))


def mark_manual_decision(db, key, status):
    db.execute("INSERT INTO decision VALUES (?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status", (key, status))
    kind = "subscription" if status in {"confirmed", "review"} else None
    db.execute("""INSERT INTO subscription_review (series,version,protected,kind,edited_at) VALUES (?,2,1,?,?)
        ON CONFLICT(series) DO UPDATE SET protected=1,kind=coalesce(subscription_review.kind,excluded.kind),
        version=subscription_review.version+1,edited_at=excluded.edited_at""", (key, kind, timestamp()))
    if payment_details_enabled(db):
        enqueue_pending(db)


def timestamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def paid_rows(payments):
    paid = []
    for payment in payments:
        movement = payment | {"kind":payment["bankKind"], "original":payment["bankCategory"], "in_analytics":payment["inAnalytics"]}
        if is_charge(movement) or is_estimate(movement, {}):
            paid.append(payment)
    return paid


def _series_rows(db, key=None):
    query = """SELECT s.id,s.label,s.cadence AS detected,d.status,s.confidence,s.reason,
               p.version,p.protected,p.manual,p.title,p.category,p.kind,p.amount,p.currency,p.cadence,p.next_date,p.cancel_date,p.edited_at
               FROM series s LEFT JOIN decision d ON d.id=s.id LEFT JOIN subscription_review p ON p.series=s.id"""
    return db.execute(query + " WHERE s.id=?", (key,)) if key is not None else db.execute(query + " ORDER BY s.id")


def _view(row, payments):
    paid = paid_rows(payments)
    recent = paid[-1] if paid else None
    status = row["status"] or "candidate"
    kind = row["kind"] or ("subscription" if status in {"confirmed", "review"} else "unknown")
    currency = row["currency"] or (recent["currency"] if recent else None)
    canceled = row["cancel_date"]
    late = [item for item in paid if canceled and item["date"] > canceled]
    return {"id":row["id"], "label":row["title"] or row["label"], "status":status, "manual":bool(row["manual"]),
            "category":row["category"] or (recent["category"] if recent else None), "kind":kind, "version":row["version"] or 1,
            "confidence":row["confidence"], "reason":row["reason"], "decisionSource":"manual" if row["status"] else None,
            "amount":row["amount"] if row["amount"] is not None else -recent["cents"] if recent else None,
            "currency":currency, "cadence":row["cadence"] or row["detected"], "nextDate":row["next_date"], "cancelDate":canceled,
            "editedAt":row["edited_at"], "warning":"charge_after_cancel" if late else None,
            "latePayments":[item["id"] for item in late], "payments":payments}


def subscription_review(db, key):
    row = _series_rows(db, key).fetchone()
    if row is None:
        raise LookupError("Серия не найдена")
    payments, options = candidate_inputs(db, key)
    return decorate_candidate(_view(row, payments[key]), row, candidate_jobs(db, key), **options)


def review_items(db):
    payments, options = candidate_inputs(db)
    jobs = candidate_jobs(db)
    for row in _series_rows(db):
        yield decorate_candidate(_view(row, payments[row["id"]]), row, jobs, **options)


def validate_date(value):
    if not isinstance(value, str):
        raise ValueError("Укажите дату")  # noqa: TRY004 - invalid form input
    result = date.fromisoformat(value)
    if result.isoformat() != value or not 1900 <= result.year <= 2199:
        raise ValueError("Укажите корректную дату")
    return value


def _edits(data, current):
    fields = {}
    names = {"label":"title", "category":"category", "kind":"kind", "amount":"amount", "currency":"currency",
             "cadence":"cadence", "nextDate":"next_date", "cancelDate":"cancel_date"}
    for key, name in names.items():
        if key not in data:
            continue
        value = data[key]
        if value is not None:
            if key in {"label", "category"}:
                if not isinstance(value, str) or not value.strip() or len(value) > 120:
                    raise ValueError("Название и категория должны содержать от 1 до 120 символов")
                value = value.strip()
            elif key == "kind" and (not isinstance(value, str) or value not in KINDS):
                raise ValueError("Укажите тип платежа")
            elif key == "currency" and (not isinstance(value, str) or not CURRENCY.fullmatch(value)):
                raise ValueError("Укажите валюту")
            elif key == "cadence" and (not isinstance(value, str) or value not in CADENCES):
                raise ValueError("Укажите периодичность")
            elif key == "amount" and (type(value) is not int or not 0 <= value <= 10**12):
                raise ValueError("Укажите сумму в минимальных единицах валюты")
            elif key in {"nextDate", "cancelDate"}:
                validate_date(value)
        elif key in {"label", "kind"}:
            raise ValueError("Укажите название и тип")
        fields[name] = value
    status = data.get("status", current)
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError("Укажите статус разбора")
    return fields, status


def save_subscription_review(db, data):
    action = data.get("action")
    accepted = {"create", "update", "link", "unlink", "cancel", "reconsider"}
    if not isinstance(action, str) or action not in accepted:
        raise ValueError("Укажите действие")
    allowed = {"create":EDITABLE, "update":EDITABLE, "link":{"operation"}, "unlink":{"operation"},
               "cancel":{"date"}, "reconsider":set()}
    if data.keys() - ({"action", "id", "version"} | allowed[action]):
        raise ValueError("Проверьте параметры разбора")
    with db:
        db.execute("BEGIN IMMEDIATE")
        decide = True
        if action == "create":
            if not data.get("label") or "version" in data or "id" in data:
                raise ValueError("Укажите название новой серии")
            key = "manual-" + uuid4().hex
            fields, status = _edits(data, "confirmed")
            fields.setdefault("kind", "subscription")
            db.execute("INSERT INTO series VALUES (?,?,?,?,?)", (key, fields["title"], "Вручную", "не определена", "Добавлена вручную"))
            db.execute("INSERT INTO subscription_review(series,protected,manual,fingerprint) VALUES (?,1,1,?)",
                       (key, evidence_fingerprint([])))
        else:
            key = data.get("id")
            if not isinstance(key, str) or not 0 < len(key) <= 160 or type(data.get("version")) is not int:
                raise ValueError("Укажите серию и её версию")
            current = subscription_review(db, key)
            if current["version"] != data["version"]:
                raise ReviewConflict("Серия уже обновилась. Откройте её заново.")
            fields, status = _edits(data, current["status"])
            if action == "update":
                decide = "status" in data or bool(fields.keys() - {"title", "category"})
                if not fields and not decide:
                    return current
            if decide and current["decisionSource"] == "ai":
                fields.setdefault("kind", current["kind"])
                fields.setdefault("category", current["category"])
            if action in {"link", "unlink"}:
                _update_link(db, current, data.get("operation"), unlink=action == "unlink")
            elif action == "cancel":
                fields["cancel_date"] = validate_date(data.get("date"))
            elif action == "reconsider":
                status = "review"
            db.execute("INSERT OR IGNORE INTO subscription_review(series) VALUES (?)", (key,))
        if decide:
            db.execute("INSERT INTO decision VALUES (?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status", (key, status))
        changes = ",".join(f"{field}=?" for field in fields)
        descriptor = db.execute("SELECT label,cadence,confidence,reason FROM series WHERE id=?", (key,)).fetchone()
        fingerprint = evidence_fingerprint(linked_payments(db, key)[key], descriptor)
        db.execute(f"""UPDATE subscription_review SET protected=1,version=version+1,fingerprint=?,edited_at=?
            {',' + changes if changes else ''} WHERE series=?""", (fingerprint, timestamp(), *fields.values(), key))
        if (decide or action in {"link", "unlink"}) and payment_details_enabled(db):
            enqueue_pending(db)
        response = subscription_review(db, key)
    return response


def _update_link(db, current, operation, *, unlink):
    if type(operation) is not int or operation < 1:
        raise ValueError("Укажите операцию")
    key = current["id"]
    linked = db.execute("SELECT seq FROM link WHERE op=?", (operation,)).fetchone()
    if unlink:
        if linked is None or linked[0] != key:
            raise ReviewConflict("Платёж уже отвязан")
        db.execute("DELETE FROM link WHERE op=?", (operation,))
        db.execute("INSERT OR IGNORE INTO subscription_link_hold VALUES (?)", (operation,))
    else:
        payment = db.execute("SELECT currency FROM operation WHERE id=? AND status='Ок' AND cents<0", (operation,)).fetchone()
        if payment is None or current["currency"] not in (None, payment[0]):
            raise ValueError("Выберите успешное списание в валюте серии")
        if linked is not None and linked[0] != key:
            raise ReviewConflict("Платёж уже относится к другой серии")
        db.execute("INSERT OR IGNORE INTO link VALUES (?,?)", (key, operation))
        db.execute("DELETE FROM subscription_link_hold WHERE operation=?", (operation,))


def linked_candidates(db, key, query):
    item = subscription_review(db, key)
    if not isinstance(query, str) or len(query) > 120:
        raise ValueError("Слишком длинный запрос")
    candidates = db.execute("""SELECT operation.id,occurred,account,merchant,currency,cents
        FROM operation LEFT JOIN link ON link.op=operation.id WHERE link.op IS NULL AND status='Ок' AND cents<0
        ORDER BY occurred DESC,operation.id DESC""")
    term = query.strip().casefold()
    result = []
    for op, occurred, account, label, currency, cents in candidates:
        if item["currency"] in (None, currency) and term in label.casefold():
            result.append({"id":op, "date":occurred[:10], "account":account, "label":label, "currency":currency, "cents":cents})
            if len(result) >= 25:
                break
    return result


def shift_months(anchor, count):
    extra, month = divmod(anchor.month - 1 + count, 12)
    year, month = anchor.year + extra, month + 1
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


def scheduled_dates(anchor, cadence, first, end, *, include_anchor):
    if cadence in {"день", "неделя"}:
        step = 1 if cadence == "день" else 7
        index = max(0 if include_anchor else 1, (first - anchor).days // step)
        advance = lambda count: anchor + timedelta(days=count * step)
    else:
        step = {"месяц":1, "квартал":3, "год":12}[cadence]
        distance = (first.year - anchor.year) * 12 + first.month - anchor.month
        index = max(0 if include_anchor else 1, distance // step)
        advance = lambda count: shift_months(anchor, count * step)
    while (point := advance(index)) < end:
        if point >= first:
            yield point
        index += 1


def month_equivalent(amount, cadence):
    payments = {"день":365, "неделя":52, "месяц":12, "квартал":4, "год":1}
    return int((Decimal(amount) * payments[cadence] / 12).to_integral_value(rounding=ROUND_HALF_UP))


def first_forecast_day(anchor, cadence, first, last, *, stated):
    earliest = max(first, last + timedelta(days=1)) if last is not None else first
    if stated and last is not None:
        near_due = {"день":0, "неделя":1, "месяц":4, "квартал":7, "год":14}[cadence]
        through = last + timedelta(days=near_due + 1)
        covered = next(scheduled_dates(anchor, cadence, last, through, include_anchor=True), None)
        if covered is not None:
            earliest = max(earliest, covered + timedelta(days=1))
    return earliest


def observed_anchor(dates, cadence):
    latest = max(dates, default=None)
    step = {"месяц":1, "квартал":3, "год":12}.get(cadence)
    if latest is None or step is None or latest.day < 28:
        return latest
    previous = [point for point in dates if point.day > latest.day and shift_months(point, step) == latest]
    return max(previous, default=latest)


def forecast_subscriptions(db, start_date, months=12):
    if not isinstance(start_date, date) or not 1900 <= start_date.year <= 2199 or type(months) is not int or not 1 <= months <= 24:
        raise ValueError("Выберите корректный период прогноза")
    finish = shift_months(start_date, months)
    first = start_date.replace(day=1).isoformat()
    fact_to = start_date.isoformat()
    totals = defaultdict(lambda: {"actual":None, "observed":0, "forecast":0, "monthly":0, "savings":0})
    calendar, items = [], []
    for item in review_items(db):
        posted = paid_rows(item["payments"])
        items.append(item)
        if item["kind"] != "subscription" or item["status"] not in {"confirmed", "review"}:
            continue
        for payment in posted:
            if payment["posted"] and payment["bankKind"] is not None:
                if first <= payment["posted"] <= fact_to:
                    bucket = totals[payment["currency"]]
                    bucket["actual"] = (bucket["actual"] or 0) - payment["cents"]
            elif first <= payment["date"] <= fact_to:
                totals[payment["currency"]]["observed"] -= payment["cents"]
        amount, currency, cadence = (item[name] for name in ("amount", "currency", "cadence"))
        if amount is None or not currency or cadence not in CADENCES:
            continue
        observed = [date.fromisoformat(payment["date"]) for payment in posted]
        last = max((date.fromisoformat(payment["posted"] or payment["date"]) for payment in posted), default=None)
        stated = item["nextDate"]
        anchor = date.fromisoformat(stated) if stated else observed_anchor(observed, cadence)
        if anchor is None:
            continue
        earliest = first_forecast_day(anchor, cadence, start_date, last, stated=bool(stated))
        expected = [point for point in scheduled_dates(anchor, cadence, earliest, finish, include_anchor=bool(stated))
                    if not item["cancelDate"] or point.isoformat() <= item["cancelDate"]]
        cancellation = item["cancelDate"]
        active = not cancellation or next(scheduled_dates(anchor, cadence, earliest, date.fromisoformat(cancellation) + timedelta(days=1),
                                                           include_anchor=bool(stated)), None) is not None
        if active:
            totals[currency]["monthly"] += month_equivalent(amount, cadence)
        if not expected:
            continue
        total = amount * len(expected)
        totals[currency]["forecast"] += total
        if item["status"] == "review":
            totals[currency]["savings"] += total
        calendar.extend({"id":item["id"], "label":item["label"], "date":point.isoformat(), "cents":amount,
                         "currency":currency, "review":item["status"] == "review"} for point in expected)
    coverage = coverage_for(db, first, fact_to, [])
    if coverage["state"] == "complete":
        for total in totals.values():
            if total["actual"] is None and not total["observed"]:
                total["actual"] = 0
    return {"items":items, "calendar":sorted(calendar, key=lambda item: (item["date"], item["id"])), "totals":dict(totals),
            "start":start_date.isoformat(), "end":(finish - timedelta(days=1)).isoformat(), "factFrom":first,"factTo":fact_to,
            "coverage":coverage}
