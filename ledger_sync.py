"""Incremental merge of all-product T-Bank CSV exports into the local ledger."""
import csv
from collections import Counter, defaultdict, deque
from dataclasses import astuple
from datetime import date, datetime, timedelta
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


def _adjacent_seconds(key):
    occurred = datetime.fromisoformat(key[0])
    for delta in (-1, 1):
        candidate = occurred + timedelta(seconds=delta)
        if candidate.date() == occurred.date():
            yield (candidate.isoformat(), *key[1:])


def _timestamp_corrections(existing, incoming, evidence):
    # A corrected second keeps the operation ID only when the complete
    # bank observation identifies one match in both directions.
    def identical(old_key, new_key):
        old, new = existing.get(old_key, ()), incoming.get(new_key, ())
        if len(old) != 1 or len(new) != 1:
            return False
        operation, details = old[0]
        return new[0] == (details, evidence[operation])

    corrections = {}
    for old_key in existing.keys() - incoming.keys():
        candidates = [key for key in _adjacent_seconds(old_key) if identical(old_key, key)]
        if len(candidates) != 1:
            return None
        target, = candidates
        if target in existing or sum(identical(key, target) for key in _adjacent_seconds(target)) != 1:
            return None
        corrections[target] = existing[old_key][0][0]
    return corrections


def _merge(db, incoming, start, end):
    existing = defaultdict(list)
    columns = ",".join("o." + name for name in COLUMNS.split(", "))
    evidence = {}
    for row in db.execute(f"""SELECT o.id,{columns},e.posted,e.kind,e.original,e.custom,e.mcc FROM operation o
                          LEFT JOIN spending_bank_evidence e ON e.operation=o.id
                          WHERE substr(o.occurred,1,10) BETWEEN ? AND ? ORDER BY o.id""",
                          (start, end)):
        existing[tuple(row[1:5])].append((row[0], tuple(row[5:9])))
        evidence[row[0]] = BankEvidence(*row[9:])

    corrections = _timestamp_corrections(existing, incoming, evidence)
    if corrections is None:
        raise ValueError("В выгрузке отсутствуют известные операции. Проверьте период и выбор всех продуктов")

    counts = {"rows": sum(map(len, incoming.values())), "inserted": 0, "updated": 0, "unchanged": 0}
    for key, observations in incoming.items():
        if key in corrections:
            db.execute("UPDATE operation SET occurred=? WHERE id=?", (key[0], corrections[key]))
            counts["updated"] += 1
            continue
        ids = defaultdict(deque)
        known = defaultdict(deque)
        previous = existing.get(key, [])
        multiplicity = Counter(details for _, details in previous)
        for op_id, details in previous:
            ids[details].append(op_id)
            known[details, evidence[op_id]].append(op_id)

        unmatched = []
        pending = []
        totals = Counter(observations)
        ambiguous = {pair for pair, candidates in known.items() if len(candidates) > 1 and len(candidates) > totals[pair]}
        for details, item in observations:
            if known[details, item] and (details, item) not in ambiguous:
                op_id = known[details, item].popleft()
                ids[details].remove(op_id)
                counts["unchanged"] += 1
            else:
                pending.append((details, item))
        pending, backfilled = _match_bank_evidence(db, ids, evidence, pending)
        counts["unchanged"] += backfilled
        remaining_evidence = defaultdict(set)
        for details, item in pending:
            remaining_evidence[details].add(item)
        unresolved_details = {details for details, notes in remaining_evidence.items() if ids[details] and len(notes) > 1}
        for details, item in pending:
            notes = remaining_evidence[details] if details in unresolved_details else {item}
            if ids[details]:
                _record_evidence(db, ids[details].popleft(), notes)
                counts["unchanged"] += 1
            else:
                unmatched.append((details, notes))
        unresolved = [(op_id, details) for details, remaining in ids.items() for op_id in remaining]
        if unresolved:
            # An exact match leaves an unambiguous 1:1 change only if the old
            # record itself could not be confused with another identical row.
            if (len(unresolved) != 1 or len(unmatched) != 1 or
                    multiplicity[unresolved[0][1]] != 1):
                raise ValueError("Неоднозначное изменение или пропуск совпадающих операций")
            op_id, old = unresolved[0]
            new, notes = unmatched.pop()
            if old[0] * new[0] < 0:
                raise ValueError("Смена направления платежа требует сверки")
            db.execute("UPDATE operation SET cents=?, status=?, category=?, in_analytics=? WHERE id=?",
                       (*new, op_id))
            _record_evidence(db, op_id, notes)
            counts["updated"] += 1
        for details, notes in unmatched:
            operation = db.execute(f"INSERT INTO operation ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?)", (*key, *details)).lastrowid
            _record_evidence(db, operation, notes)
            counts["inserted"] += 1
    return counts


def _legacy_key(details, evidence):
    return (details, evidence.posted, evidence.kind, evidence.original, evidence.custom)


def _mcc_key(details, evidence):
    return (details, evidence.mcc) if evidence.mcc is not None else None


def _compatible_bank_evidence(old, new):
    fields = zip(astuple(old)[:-1], astuple(new)[:-1], strict=True)
    return all(previous is None or current is None or previous == current for previous, current in fields)


def _match_bank_evidence(db, ids, evidence, pending):
    """Use existing bank details before trying a unique, compatible MCC match."""
    total = len(pending)
    for key in (_legacy_key, _mcc_key):
        prior = defaultdict(list)
        for details, remaining in ids.items():
            for op_id in remaining:
                prior[key(details, evidence[op_id])].append(op_id)
        incoming = Counter(key(details, item) for details, item in pending)
        unresolved = []
        for details, item in pending:
            identity = key(details, item)
            candidates = prior[identity] if identity is not None else []
            if len(candidates) == 1 and incoming[identity] == 1 and _compatible_bank_evidence(evidence[candidates[0]], item):
                ids[details].remove(candidates[0])
                save_bank_evidence(db, candidates[0], item)
            else:
                unresolved.append((details, item))
        pending = unresolved
    return pending, total - len(pending)


def _record_evidence(db, operation, candidates):
    if len(candidates) == 1:
        save_bank_evidence(db, operation, next(iter(candidates)))
        return
    common = []
    for columns in zip(*(astuple(candidate) for candidate in candidates), strict=True):
        values = set(columns)
        common.append(values.pop() if len(values) == 1 else None)
    # A conflict solely in new MCC evidence should not invalidate previously matched posting details.
    clear = len({_legacy_key((), candidate) for candidate in candidates}) > 1
    save_bank_evidence(db, operation, BankEvidence(*common), clear=clear, clear_mcc=True)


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
