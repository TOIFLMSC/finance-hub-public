"""Read bank observations alongside local spending categories and refund links."""

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

MOSCOW = timezone(timedelta(hours=3))
CURRENCY = re.compile(r"[A-Z]{3}", re.ASCII)
MCC = re.compile(r"[0-9]{4}", re.ASCII)
BANK_KINDS = {"покупка":"purchase", "оплата":"purchase", "возврат":"refund", "возврат покупки":"refund",
              "перевод":"transfer", "пополнение":"income", "снятие наличных":"cash", "комиссия":"fee",
              "проценты":"interest", "проценты по кредиту":"interest"}
EXPENSE_KINDS = {"purchase", "fee", "interest"}
MOVEMENT_CATEGORIES = {"Переводы", "Пополнения", "Наличные", "Бонусы", "Зарплата", "Проценты", "Металлы в слитках", "Финансы"}
PERIOD_LIMIT = timedelta(days=365 * 3)


@dataclass(frozen=True)
class BankEvidence:
    posted: str | None
    kind: str | None
    original: str | None
    custom: str | None
    mcc: str | None = None


def initialize_spending(db):
    db.execute("""CREATE TABLE IF NOT EXISTS spending_bank_evidence (
        operation INTEGER PRIMARY KEY REFERENCES operation(id) ON DELETE CASCADE,
        posted TEXT, kind TEXT, original TEXT, custom TEXT, mcc TEXT)""")
    if not has_mcc_column(db):
        try:
            db.execute("ALTER TABLE spending_bank_evidence ADD COLUMN mcc TEXT")
        except sqlite3.OperationalError:
            if not has_mcc_column(db):
                raise
    db.execute("""CREATE TABLE IF NOT EXISTS spending_operation_edit (
        operation INTEGER PRIMARY KEY REFERENCES operation(id) ON DELETE CASCADE,
        category TEXT, refund_of INTEGER REFERENCES operation(id) ON DELETE SET NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS spending_refund_link ON spending_operation_edit(refund_of)")
    db.execute("""CREATE TABLE IF NOT EXISTS spending_receipt_scope (
        job TEXT PRIMARY KEY REFERENCES export_receipt(job) ON DELETE CASCADE, mode TEXT NOT NULL, observed_at INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS spending_receipt_product (
        job TEXT NOT NULL REFERENCES spending_receipt_scope(job) ON DELETE CASCADE,
        product TEXT NOT NULL, PRIMARY KEY(job, product))""")


def has_mcc_column(db):
    return any(row[1] == "mcc" for row in db.execute("PRAGMA table_info(spending_bank_evidence)"))


def bank_evidence(row):
    value = row.get("Дата проведения", "").strip()
    posted = None
    for pattern in ("%d.%m.%Y", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d"):
        try:
            posted = datetime.strptime(value, pattern).date().isoformat()
            break
        except ValueError:
            continue
    kind = BANK_KINDS.get((row.get("Тип операции") or row.get("Вид операции") or "").casefold().strip())
    mcc = row.get("MCC") or ""
    return BankEvidence(posted, kind, row["Категория по-умолчанию"].strip() or None, row["Ваша категория"].strip() or None,
                        mcc if MCC.fullmatch(mcc) else None)


def save_bank_evidence(db, operation, evidence, *, clear=False, clear_mcc=False):
    if clear:
        db.execute("DELETE FROM spending_bank_evidence WHERE operation=?", (operation,))
    db.execute("""INSERT INTO spending_bank_evidence (operation,posted,kind,original,custom,mcc) VALUES (?,?,?,?,?,?)
        ON CONFLICT(operation) DO UPDATE SET posted=coalesce(excluded.posted,spending_bank_evidence.posted),
        kind=coalesce(excluded.kind,spending_bank_evidence.kind), original=excluded.original, custom=excluded.custom,
        mcc=CASE WHEN ? THEN excluded.mcc ELSE coalesce(excluded.mcc,spending_bank_evidence.mcc) END""",
               (operation, evidence.posted, evidence.kind, evidence.original, evidence.custom, evidence.mcc, clear_mcc))


def record_spending_receipt(db, job, start, end, requested_at=None):
    db.execute("""INSERT INTO spending_receipt_scope SELECT job,'all_products',coalesce(?,received)
        FROM export_receipt WHERE job=?""", (requested_at, job))
    db.execute("""INSERT INTO spending_receipt_product
        SELECT ?, account FROM operation WHERE substr(occurred,1,10) BETWEEN ? AND ? AND trim(account)<>''
        GROUP BY account""", (job, start, end))


def validate_selection(start, end, currency):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end or not timedelta(0) <= last - first <= PERIOD_LIMIT:
        raise ValueError("Укажите корректный период до трёх лет")
    if not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
        raise ValueError("Укажите валюту операции")
    return first, last


def movements(db, currency=None):
    query = """SELECT o.*, e.posted, e.kind, e.original, e.custom, p.category AS local_category, p.refund_of
        FROM operation o LEFT JOIN spending_bank_evidence e ON e.operation=o.id
        LEFT JOIN spending_operation_edit p ON p.operation=o.id"""
    rows = db.execute(query + " WHERE o.currency=?", (currency,)) if currency else db.execute(query)
    return {row["id"]: dict(row) for row in rows}


def is_purchase(row):
    return row["kind"] == "purchase" and is_charge(row)


def is_charge(row):
    return row["kind"] in EXPENSE_KINDS and row["cents"] < 0 and row["status"] == "Ок" and row["in_analytics"] and row["posted"]


def is_refund(row, purchase):
    return bool(row["kind"] == "refund" and row["cents"] > 0 and row["status"] == "Ок" and row["in_analytics"]
                and row["posted"] and purchase and is_purchase(purchase) and row["currency"] == purchase["currency"]
                and row["posted"] >= purchase["posted"])


def refund_links(records):
    candidates = defaultdict(list)
    for row in records.values():
        purchase = records.get(row["refund_of"])
        if is_refund(row, purchase):
            candidates[purchase["id"]].append(row)
    return {row["id"]: records[parent] for parent, items in candidates.items()
            if sum(row["cents"] for row in items) <= -records[parent]["cents"] for row in items}


def update_operation_details(db, operation_id, patch):
    if type(operation_id) is not int or operation_id < 1 or not patch or patch.keys() - {"category", "refundOf"}:
        raise ValueError("Проверьте параметры операции")
    with db:
        db.execute("BEGIN IMMEDIATE")
        records = movements(db)
        row = records.get(operation_id)
        if row is None:
            raise LookupError("Операция не найдена")
        category = patch.get("category", row["local_category"])
        if category is not None:
            if not isinstance(category, str) or not category.strip() or len(category) > 120:
                raise ValueError("Укажите категорию до 120 символов")
            category = category.strip()
        target = patch.get("refundOf", row["refund_of"])
        if "refundOf" in patch and target is not None:
            if type(target) is not int or target < 1 or not is_refund(row, records.get(target)):
                raise ValueError("Выберите проведённую покупку в той же валюте")
            used = sum(other["cents"] for other in records.values()
                       if other["id"] != operation_id and other["refund_of"] == target and is_refund(other, records[target]))
            if row["cents"] + used > -records[target]["cents"]:
                raise ValueError("Связанные возвраты превышают исходное списание")
        db.execute("""INSERT INTO spending_operation_edit VALUES (?,?,?)
            ON CONFLICT(operation) DO UPDATE SET category=excluded.category,refund_of=excluded.refund_of""",
                   (operation_id, category, target))
    return {"id": operation_id, "category": category, "refundOf": target}


def coverage_for(db, start, end, accounts):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='export_receipt'").fetchone():
        return {"state":"unconfirmed", "days":0, "basis":"operation_date"}
    scoped = defaultdict(set)
    windows = db.execute("""SELECT r.start,r.end,p.product,s.observed_at,r.received FROM export_receipt r
        LEFT JOIN spending_receipt_scope s ON s.job=r.job LEFT JOIN spending_receipt_product p ON p.job=r.job
        WHERE r.start<=? AND r.end>=?""", (end, start))
    for first, last, account, observed_at, received in windows:
        observed_on = datetime.fromtimestamp(observed_at if observed_at is not None else received, MOSCOW).date()
        if observed_at is None:
            observed_on = min(observed_on, date.fromisoformat(last))
        full_until = (observed_on - timedelta(days=1)).isoformat()
        entry = (max(first, start), min(last, end), full_until)
        scoped[None].add(entry)
        if account is not None:
            scoped[account].add(entry)
    lower, upper = date.fromisoformat(start), date.fromisoformat(end)
    targets = accounts or [None]
    width = (upper - lower).days + 1
    covered_days = set(range(width))
    partly_seen = set(range(width))
    for account in targets:
        offsets = set()
        observed = set()
        for first, last, full_until in scoped[account]:
            begin = (date.fromisoformat(first) - lower).days
            finish = (date.fromisoformat(min(last, full_until)) - lower).days
            offsets.update(range(begin, finish + 1))
            observed.update(range(begin, (date.fromisoformat(last) - lower).days + 1))
        covered_days.intersection_update(offsets)
        partly_seen.intersection_update(observed)
    days = len(covered_days)
    state = "complete" if days == width else "partial" if partly_seen else "unconfirmed"
    return {"state":state, "days":days, "basis":"operation_date"}


def public_operation(row, links):
    source = links.get(row["id"])
    category_row = source or row
    return {"id":row["id"], "occurred":row["occurred"], "posted":row["posted"], "account":row["account"],
            "merchant":row["merchant"], "currency":row["currency"], "cents":row["cents"], "status":row["status"],
            "kind":row["kind"], "category":category_row["local_category"] or category_row["category"] or "Без категории",
            "bankCategory":row["original"], "bankCustomCategory":row["custom"], "localCategory":row["local_category"],
            "refundOf":row["refund_of"], "validRefund":source is not None}


def selected_rows(records, links, start, end, accounts, mode):
    for row in records.values():
        if accounts and row["account"] not in accounts:
            continue
        if mode == "expenses":
            if (is_charge(row) or row["id"] in links) and start <= row["posted"] <= end:
                yield row
        elif mode == "estimated":
            if start <= row["occurred"][:10] <= end and is_estimate(row, links):
                yield row
        elif start <= (row["posted"] or row["occurred"][:10]) <= end:
            yield row


def uncertain_rows(rows, links):
    return [row for row in rows if is_uncertain(row, links)]


def is_uncertain(row, links):
    return row["status"] == "Ок" and row["in_analytics"] and (
        row["kind"] is None or (row["kind"] in EXPENSE_KINDS | {"refund"} and not row["posted"])
        or (row["kind"] == "refund" and row["id"] not in links)
    )


def is_estimate(row, links):
    possible = row["kind"] in EXPENSE_KINDS or (
        row["kind"] is None and (row["original"] or row["category"]) not in MOVEMENT_CATEGORIES
    )
    return row["cents"] < 0 and possible and is_uncertain(row, links)


def spending_operation(db, operation_id, phrase=""):
    records = movements(db)
    row = records.get(operation_id)
    if row is None:
        raise LookupError("Операция не найдена")
    links = refund_links(records)
    result = public_operation(row, links)
    target = records.get(row["refund_of"])
    used = defaultdict(int)
    for item in records.values():
        if item["id"] != operation_id and is_refund(item, records.get(item["refund_of"])):
            used[item["refund_of"]] += item["cents"]
    term = phrase.strip().casefold()
    targets = [purchase for purchase in records.values() if is_refund(row, purchase) and (not term or term in " ".join(
               (purchase["merchant"], purchase["account"], purchase["posted"], str(-purchase["cents"] / 100))).casefold()) and
               row["cents"] + used[purchase["id"]] <= -purchase["cents"]]
    targets.sort(key=lambda item: (item["merchant"] == row["merchant"], item["posted"]), reverse=True)
    return result | {"refundCandidates":[public_operation(item, links) for item in targets[:30]],
                     "refundTarget": public_operation(target, links) if target else None}


def list_spending_operations(db, filters, mode):
    start, end, currency = (filters[key] for key in ("start", "end", "currency"))
    validate_selection(start, end, currency)
    page = filters.get("page", 1)
    if mode not in {"all", "expenses", "estimated"} or type(page) is not int or not 1 <= page <= 100000:
        raise ValueError("Проверьте режим или номер страницы")
    records = movements(db, currency)
    links = refund_links(records)
    accounts = filters.get("accounts", [])
    rows = [public_operation(row, links) for row in selected_rows(records, links, start, end, accounts, mode)]
    for key in ("category", "merchant", "kind", "status"):
        if filters.get(key):
            rows = [row for row in rows if (row[key] or "unknown") == filters[key]]
    query = filters.get("q", "").strip().casefold()
    if query:
        rows = [row for row in rows if query in row["merchant"].casefold()]
    rows.sort(key=lambda row: (row["occurred"] if mode == "estimated" else row["posted"] or row["occurred"], row["id"]), reverse=True)
    first = (page - 1) * 40
    return {"rows":rows[first:first + 40], "total":len(rows), "limit":40}


def grouping(rows, dimension):
    groups = defaultdict(lambda: {"gross":0, "refunds":0})
    for row in rows:
        item = groups[dimension(row) or "Без категории"]
        if row["cents"] < 0:
            item["gross"] -= row["cents"]
        else:
            item["refunds"] += row["cents"]
    return [{"key":key, **amounts, "net":amounts["gross"] - amounts["refunds"]} for key, amounts in groups.items()]


def summarize_spending(db, start, end, accounts, currency, *, today=None):
    first, last = validate_selection(start, end, currency)
    today = today or datetime.now(MOSCOW).date()
    records = movements(db, currency)
    links = refund_links(records)
    rows = [public_operation(row, links) for row in selected_rows(records, links, start, end, accounts, "expenses")]
    all_rows = list(selected_rows(records, links, start, end, accounts, "all"))
    coverage = coverage_for(db, start, end, accounts)
    uncertain = uncertain_rows(all_rows, links)
    gross = -sum(row["cents"] for row in rows if row["cents"] < 0)
    refunds = sum(row["cents"] for row in rows if row["cents"] > 0)
    if not rows and (coverage["state"] != "complete" or uncertain):
        gross = refunds = None
    provisional = [public_operation(row, links) for row in selected_rows(records, links, start, end, accounts, "estimated")]
    time_key = 10 if (last - first).days <= 62 else 7
    by_size = lambda groups: sorted(groups, key=lambda row: (-row["gross"], row["key"]))
    return {"gross":gross, "refunds":refunds, "net":None if gross is None else gross - refunds,
            "coverage":coverage, "unconfirmed":len(uncertain),
            "categories":by_size(grouping(rows, lambda row: row["category"])),
            "merchants":by_size(grouping(rows, lambda row: row["merchant"])),
            "buckets":sorted(grouping(rows, lambda row: row["posted"][:time_key]), key=lambda row:row["key"]),
            "estimated": {"gross":-sum(row["cents"] for row in provisional), "count":len(provisional),
                          "categories":by_size(grouping(provisional, lambda row: row["category"])),
                          "merchants":by_size(grouping(provisional, lambda row: row["merchant"])),
                          "buckets":sorted(grouping(provisional, lambda row: row["occurred"][:time_key]),
                                           key=lambda row:row["key"])} if provisional else None,
            "comparison":compare_period(db, records, links, first, last, today, accounts),
            "options":spending_options(db)}


def compare_period(db, records, links, first, last, today, accounts):
    end = min(last, today - timedelta(days=1))
    if end < first:
        return None
    previous_close = first - timedelta(days=1)
    if first == today.replace(day=1):
        previous_first = previous_close.replace(day=1)
        width = min((end - first).days, (previous_close - previous_first).days)
        end = first + timedelta(days=width)
        previous_close = previous_first + timedelta(days=width)
    else:
        previous_first = previous_close - (end - first)
    windows = [(first.isoformat(), end.isoformat()), (previous_first.isoformat(), previous_close.isoformat())]
    if any(coverage_for(db, *window, accounts)["state"] != "complete" for window in windows):
        return None
    if any(uncertain_rows(selected_rows(records, links, *window, accounts, "all"), links) for window in windows):
        return None
    totals = [-sum(row["cents"] for row in selected_rows(records, links, *window, accounts, "expenses")) for window in windows]
    return {"start":windows[1][0], "end":windows[1][1], "net":totals[1], "currentNet":totals[0],
            "currentEnd":windows[0][1]}


def spending_options(db):
    return {"accounts":[row[0] for row in db.execute("SELECT DISTINCT account FROM operation ORDER BY account")],
            "currencies":[row[0] for row in db.execute("SELECT DISTINCT currency FROM operation ORDER BY currency")],
            "statuses":[row[0] for row in db.execute("SELECT DISTINCT status FROM operation ORDER BY status")],
            "categories":[row[0] for row in db.execute("""SELECT DISTINCT coalesce(nullif(p.category,''),nullif(o.category,''),
                'Без категории') AS category FROM operation o LEFT JOIN spending_operation_edit p ON p.operation=o.id ORDER BY category""")]}
