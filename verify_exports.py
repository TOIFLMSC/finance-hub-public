"""Check two T-Bank exports against a disposable SQLite backup of Finance Hub."""
import argparse
import csv
import json
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from finance_hub import DB, connect, read_rows, set_decision
from ledger_sync import COLUMNS, import_csv


class VerificationError(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise VerificationError(reason)


def compare_overlap(day_blob, week_blob, day):
    daily, weekly = read_rows(day_blob), read_rows(week_blob)
    fields = sorted(daily.fieldnames or [])
    require(fields and fields == sorted(weekly.fieldnames or []), "В файлах разные столбцы CSV")
    day_rows = Counter(tuple(r[key] for key in fields) for r in daily)
    require(bool(day_rows), "В дневном файле нет операций для проверки пересечения")
    week_day = Counter()
    week_count = 0
    for row in weekly:
        week_count += 1
        if datetime.strptime(row["Дата операции"], "%d.%m.%Y %H:%M:%S").date() == day:
            week_day[tuple(row[key] for key in fields)] += 1
    require(day_rows == week_day, "Дневная и недельная выгрузки различаются за общий день")
    return day_rows.total(), week_count


def rows(db, query):
    return list(map(tuple, db.execute(query)))


def subscription_state(db):
    return (rows(db, "SELECT * FROM series ORDER BY id"),
            rows(db, "SELECT * FROM decision ORDER BY id"),
            rows(db, "SELECT * FROM link ORDER BY op"))


def run_order(path, sequence, expected_week_count, period):
    with connect(path) as db:
        before = rows(db, "SELECT id, occurred, account, merchant, currency FROM operation ORDER BY id")
        subscriptions = subscription_state(db)
        for item in sequence:
            import_csv(db, *item)

        contents = rows(db, f"SELECT id, {COLUMNS} FROM operation ORDER BY id")
        spending_evidence = rows(db, "SELECT * FROM spending_bank_evidence ORDER BY operation")
        remaining = {(row[0], *row[1:5]) for row in contents}
        require(set(before) <= remaining, "Изменились идентификаторы существующих операций")
        in_week = [r for r in contents if period[0] <= r[1][:10] <= period[1]]
        require(len(in_week) == expected_week_count, "Число операций в базе расходится с недельным файлом")

    # Reopen the database exactly as the app would, then replay both files.
    with connect(path) as db:
        for item in sequence:
            counts = import_csv(db, *item)
            require(counts["unchanged"] == counts["rows"], "Повторный импорт изменил операции")
        require(rows(db, f"SELECT id, {COLUMNS} FROM operation ORDER BY id") == contents,
                "При повторе изменились операции или их идентификаторы")
        require(subscription_state(db) == subscriptions, "Изменились решения, серии или связанные операции")
        require(rows(db, "SELECT * FROM spending_bank_evidence ORDER BY operation") == spending_evidence,
                "При повторе изменились банковские даты, виды или категории операций")
    return Counter(row[1:] for row in contents), len(subscriptions[0]), len(subscriptions[1])


def verify(args):
    week_end = args.week_start + timedelta(days=6)
    require(args.week_start <= args.day_date <= week_end, "День должен попадать в выбранную неделю")
    require(not args.day.samefile(args.week), "Нужны два отдельных CSV-файла")
    day_blob, week_blob = args.day.read_bytes(), args.week.read_bytes()
    daily_count, weekly_count = compare_overlap(day_blob, week_blob, args.day_date)
    period = (args.week_start.isoformat(), week_end.isoformat())
    daily = (day_blob, args.day_date.isoformat(), args.day_date.isoformat())
    weekly = (week_blob, *period)
    with tempfile.TemporaryDirectory(dir=args.database.resolve().parent, prefix="verify-exports-") as folder:
        first, second = (Path(folder) / name for name in ("first.sqlite3", "second.sqlite3"))
        uri = args.database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(first)) as clone:
            source.backup(clone)
        with connect(first) as prepared:
            targets = rows(prepared, """SELECT id FROM series WHERE id NOT IN (SELECT id FROM decision)
                                        ORDER BY id LIMIT 3""")
            for (key,), status in zip(targets, ("confirmed", "rejected", "review")):
                set_decision(prepared, key, status)
            require(prepared.execute("SELECT 1 FROM decision LIMIT 1").fetchone(),
                    "В копии базы нет решений для проверки")
            with closing(sqlite3.connect(second)) as clone:
                prepared.backup(clone)
        forward, series, decisions = run_order(first, (daily, weekly), weekly_count, period)
        backward, _, _ = run_order(second, (weekly, daily), weekly_count, period)
        require(forward == backward, "Результат зависит от порядка загрузки")
    return {
        "day_rows": daily_count, "week_rows": weekly_count, "total_operations": forward.total(),
        "series": series, "decisions_checked": decisions, "decisions_seeded_on_copy": len(targets),
        "orders_checked": 2, "reimports_after_reopen": 4,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=Path, required=True, help="Отдельный CSV за один полный день")
    parser.add_argument("--day-date", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--week", type=Path, required=True, help="Отдельный CSV за семь полных дней")
    parser.add_argument("--week-start", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--database", type=Path, default=DB, help="Источник резервной копии (только чтение)")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args), ensure_ascii=False))
    except VerificationError as exc:
        parser.exit(1, f"Проверка не пройдена. {exc}.\n")
    except (OSError, KeyError, ValueError, csv.Error, sqlite3.Error, OverflowError):
        parser.exit(1, "Проверка не пройдена. Проверьте наличие файлов, схему, диапазоны и охват всех продуктов.\n")


if __name__ == "__main__":
    main()
