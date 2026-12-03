"""Incremental merge of all-product T-Bank CSV exports into the local ledger."""
import csv
import io
from collections import Counter, defaultdict, deque
from datetime import date, datetime
from decimal import DecimalException

HEADERS = {"Дата операции", "Имя счёта", "Описание", "Категория по-умолчанию",
           "Ваша категория", "Валюта операции", "Сумма операции", "Статус", "Учёт в аналитике"}
# Values are grouped by the recorded second, account, merchant and currency.
# Within a group these four attributes may change when the bank posts a payment.
COLUMNS = "occurred, account, merchant, currency, cents, status, category, in_analytics"


def _parse(blob, start, end):
    from finance_hub import cents

    reader = csv.DictReader(io.StringIO(blob.decode("utf-8-sig"), newline=""),
                            delimiter=";", strict=True)
    headers = reader.fieldnames or []
    if not HEADERS.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError("Файл не содержит ожидаемый заголовок выгрузки операций")
    incoming = defaultdict(list)
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Неполная строка CSV")
        occurred = datetime.strptime(row["Дата операции"], "%d.%m.%Y %H:%M:%S")
        if not start <= occurred.date() <= end:
            raise ValueError("Дата операции за пределами выбранного периода")
        account, merchant, currency = (row[name] for name in ("Имя счёта", "Описание", "Валюта операции"))
        status = row["Статус"]
        analytics = row["Учёт в аналитике"]
        if not all((account.strip(), merchant.strip(), currency.strip(), status.strip())) or analytics not in ("Да", "Нет"):
            raise ValueError("Не удалось проверить обязательные поля операции")
        amount = row["Сумма операции"]
        if len(amount) > 32 or "e" in amount.lower():
            raise ValueError("Недопустимый формат суммы")
        minor_units = cents(amount)
        if not -(2**63) <= minor_units < 2**63:
            raise ValueError("Слишком большая сумма")
        key = (occurred.isoformat(), account, merchant, currency)
        details = (minor_units, status, row["Ваша категория"].strip() or row["Категория по-умолчанию"],
                   int(analytics == "Да"))
        incoming[key].append(details)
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

        unmatched = []
        for details in observations:
            if ids[details]:
                ids[details].popleft()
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
            counts["updated"] += 1
        if unmatched:
            db.executemany(f"INSERT INTO operation ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?)",
                           ((*key, *details) for details in unmatched))
            counts["inserted"] += len(unmatched)
    return counts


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
