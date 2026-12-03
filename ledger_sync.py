"""Incremental merge of all-product T-Bank CSV exports into the local ledger."""
import csv
from collections import Counter, defaultdict, deque
from dataclasses import astuple
from datetime import date, datetime
from decimal import DecimalException

from spending import BankEvidence, bank_evidence, save_bank_evidence

# Values are grouped by the recorded second, account, merchant and currency.
# Within a group these four attributes may change when the bank posts a payment.
COLUMNS = "occurred, account, merchant, currency, cents, status, category, in_analytics"


def _parse(blob, start, end):
    from finance_hub import cents, read_bank_rows

    incoming = defaultdict(list)
    for row in read_bank_rows(blob):
        occurred = datetime.strptime(row["Дата операции"], "%d.%m.%Y %H:%M:%S")
        if not start <= occurred.date() <= end:
            raise ValueError("Дата операции за пределами выбранного периода")
        account, merchant, currency = (row[name] for name in ("Имя счёта", "Описание", "Валюта операции"))
        status = row["Статус"]
        analytics = row["Учёт в аналитике"]
        amount = row["Сумма операции"]
        if len(amount) > 32 or "e" in amount.lower():
            raise ValueError("Недопустимый формат суммы")
        minor_units = cents(amount)
        if not -(2**63) <= minor_units < 2**63:
            raise ValueError("Слишком большая сумма")
        key = (occurred.isoformat(), account, merchant, currency)
        details = (minor_units, status, row["Ваша категория"].strip() or row["Категория по-умолчанию"],
                   int(analytics == "Да"))
        incoming[key].append((details, bank_evidence(row)))
    return incoming


def _merge(db, incoming, start, end):
    existing = defaultdict(list)
    for row in db.execute(f"SELECT id, {COLUMNS} FROM operation WHERE substr(occurred,1,10) BETWEEN ? AND ? ORDER BY id",
                          (start, end)):
        existing[tuple(row[1:5])].append((row[0], tuple(row[5:])))

    if existing.keys() - incoming.keys():
        raise ValueError("В выгрузке отсутствуют известные операции. Проверьте период и выбор всех продуктов")

    counts = {"rows": sum(map(len, incoming.values())), "inserted": 0, "updated": 0, "unchanged": 0}
    for key, observations in incoming.items():
        ids = defaultdict(deque)
        previous = existing.get(key, [])
        multiplicity = Counter(details for _, details in previous)
        for op_id, details in previous:
            ids[details].append(op_id)

        evidence_by_details = defaultdict(set)
        for details, evidence in observations:
            evidence_by_details[details].add(evidence)

        unmatched = []
        for details, _ in observations:
            if ids[details]:
                _record_evidence(db, ids[details].popleft(), evidence_by_details[details])
                counts["unchanged"] += 1
            else:
                unmatched.append(details)
        unresolved = [(op_id, details) for details, remaining in ids.items() for op_id in remaining]
        if unresolved:
            # An exact match leaves an unambiguous 1:1 change only if the old
            # record itself could not be confused with another identical row.
            if (len(unresolved) != 1 or len(unmatched) != 1 or
                    multiplicity[unresolved[0][1]] != 1):
                raise ValueError("Неоднозначное изменение или пропуск совпадающих операций")
            op_id, old = unresolved[0]
            new = unmatched.pop()
            if old[0] * new[0] < 0:
                raise ValueError("Смена направления платежа требует сверки")
            db.execute("UPDATE operation SET cents=?, status=?, category=?, in_analytics=? WHERE id=?",
                       (*new, op_id))
            _record_evidence(db, op_id, evidence_by_details[new])
            counts["updated"] += 1
        for details in unmatched:
            operation = db.execute(f"INSERT INTO operation ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?)", (*key, *details)).lastrowid
            _record_evidence(db, operation, evidence_by_details[details])
            counts["inserted"] += 1
    return counts


def _record_evidence(db, operation, candidates):
    if len(candidates) == 1:
        save_bank_evidence(db, operation, next(iter(candidates)))
        return
    common = []
    for columns in zip(*(astuple(candidate) for candidate in candidates), strict=True):
        values = set(columns)
        common.append(values.pop() if len(values) == 1 else None)
    save_bank_evidence(db, operation, BankEvidence(*common), clear=True)


def import_csv(db, blob, start, end):
    """Merge one full interval and preserve operation IDs and subscription decisions.

    start/end are inclusive Moscow calendar dates. A caller may wrap the import
    and its synchronization metadata in its own SQLite transaction.
    """
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or first.isoformat() != start or last.isoformat() != end:
        raise ValueError("Некорректные границы периода")
    try:
        incoming = _parse(blob, first, last)
    except (csv.Error, UnicodeError, DecimalException, ValueError) as exc:
        raise ValueError("Не удалось проверить формат или диапазон CSV") from exc

    nested = db.in_transaction
    db.execute("SAVEPOINT csv_merge" if nested else "BEGIN IMMEDIATE")
    try:
        counts = _merge(db, incoming, start, end)
        db.execute("RELEASE csv_merge" if nested else "COMMIT")
    except BaseException:
        if nested:
            db.execute("ROLLBACK TO csv_merge")
            db.execute("RELEASE csv_merge")
        else:
            db.rollback()
        raise
    return counts
