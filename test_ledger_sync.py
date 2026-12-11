import csv
import io
import tempfile
import unittest
from pathlib import Path

from finance_hub import connect, set_decision, snapshot
from ledger_sync import import_csv


def blob(rows, headers):
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=headers, delimiter=";")
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode("utf-8-sig")


class MergeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dbpath = Path(tmp.name) / "test.sqlite3"
        self.db = self.enterContext(connect(self.dbpath))
        self.row = {"Дата операции": "30.11.2026 08:00:00", "Имя счёта": "Карта",
                    "Описание": "Кино", "Категория по-умолчанию": "Фильмы", "Ваша категория": "",
                    "Валюта операции": "RUB", "Сумма операции": "-399,00", "Статус": "Ок",
                    "Учёт в аналитике": "Да"}

    def load(self, rows, start="2026-11-30", end="2026-11-30"):
        return import_csv(self.db, blob(rows, self.row), start, end)

    def test_new_identical_payments_and_overlapping_exports(self):
        week = [dict(self.row, **{"Дата операции": "29.11.2026 11:00:00"}), self.row, self.row]
        self.assertEqual(self.load([self.row, self.row])["inserted"], 2)
        self.assertEqual(self.load(week, "2026-11-24")["inserted"], 1)
        self.assertEqual(self.load(list(reversed(week)), "2026-11-24")["unchanged"], 3)
        self.assertEqual(self.load([self.row, self.row])["unchanged"], 2)
        self.assertEqual(len(snapshot(self.db)["operations"]), 3)

    def test_updates_status_and_category_in_place(self):
        self.load([dict(self.row, Статус="Обрабатывается")])
        prior_id = snapshot(self.db)["operations"][0]["id"]
        result = self.load([dict(self.row, **{"Ваша категория": "Культура"})])
        op, = snapshot(self.db)["operations"]
        self.assertEqual((op["id"], op["status"], op["category"], result["updated"]),
                         (prior_id, "Ок", "Культура", 1))

    def test_amounts_preserve_groups_signs_and_exact_cents(self):
        expected = {"+1 234 567,89000": 123456789, "-1\xa0234.50": -123450, ".20": 20,
                    "-0,010": -1, "42": 4200, "42.": 4200,
                    "92233720368547758.07": 2**63 - 1, "-92233720368547758.08": -(2**63)}
        self.load([dict(self.row, **{"Описание": value, "Сумма операции": value}) for value in expected])
        self.assertEqual({op["merchant"]: op["cents"] for op in snapshot(self.db)["operations"]}, expected)

    def test_malformed_amounts_and_overflow_leave_previous_operations_untouched(self):
        self.load([self.row])
        before = snapshot(self.db)
        for value in ["-1_,_2", "-12 34,50", "-1234\xa0567,89", "-1.23000000000000000000000000001",
                      "-1,001", "92233720368547758.08", "-92233720368547758.09"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.load([dict(self.row, Описание="Новая"), dict(self.row, **{"Сумма операции": value})])
            self.assertEqual(snapshot(self.db), before)

    def test_truncated_and_ambiguous_inputs_do_not_change_history(self):
        self.load([self.row, self.row])
        before = snapshot(self.db)
        for rows in ([], [self.row], [self.row, dict(self.row, Статус="Обрабатывается")],
                     [self.row, self.row, dict(self.row, **{"Сумма операции": "bad"})],
                     [self.row, self.row, dict(self.row, **{"Дата операции": "29.11.2026 11:11:11"})]):
            with self.subTest(size=len(rows)), self.assertRaises(ValueError):
                self.load(rows)
            self.assertEqual(before, snapshot(self.db))
        with self.assertRaises(ValueError):
            import_csv(self.db, b"<html>signin</html>", "2026-11-30", "2026-11-30")

    def test_incomplete_multi_account_export_rolls_back_whole_window(self):
        second = dict(self.row, **{"Имя счёта": "Резерв"})
        self.load([self.row, second])
        with self.assertRaises(ValueError):
            self.load([self.row, dict(self.row, **{"Дата операции": "30.11.2026 12:00:00"})])
        self.assertEqual(len(snapshot(self.db)["operations"]), 2)

    def test_one_second_bank_timestamp_correction_keeps_operation_and_decision(self):
        self.load([self.row])
        before, = snapshot(self.db)["operations"]
        with self.db:
            self.db.execute("INSERT INTO series VALUES ('demo', 'Кино', 'Высокая', 'месяц', 'Пример')")
            self.db.execute("INSERT INTO link VALUES ('demo', ?)", (before["id"],))
        set_decision(self.db, "demo", "confirmed")
        corrected = dict(self.row, **{"Дата операции":"30.11.2026 07:59:59"})
        self.assertEqual(self.load([corrected]), {"rows":1,"inserted":0,"updated":1,"unchanged":0})
        current, = snapshot(self.db)["operations"]
        self.assertEqual(current["id"], before["id"])
        self.assertEqual(current["occurred"], "2026-11-30T07:59:59")
        self.assertEqual(snapshot(self.db)["series"][0]["status"], "confirmed")
        self.assertEqual(self.load([corrected])["unchanged"], 1)

    def test_timestamp_correction_requires_unique_exact_match_on_same_day(self):
        self.load([self.row])
        before = snapshot(self.db)
        early = dict(self.row, **{"Дата операции":"30.11.2026 07:59:59"})
        late = dict(self.row, **{"Дата операции":"30.11.2026 08:00:01"})
        far = dict(self.row, **{"Дата операции":"30.11.2026 08:00:02"})
        for rows in ([early,late], [early,early], [far], [dict(early, Статус="Обрабатывается")]):
            with self.assertRaises(ValueError):
                self.load(rows)
            self.assertEqual(snapshot(self.db), before)
        midnight = dict(self.row, **{"Дата операции":"01.12.2026 00:00:00"})
        self.load([self.row,midnight], end="2026-12-01")
        before = snapshot(self.db)
        late_november = dict(self.row, **{"Дата операции":"30.11.2026 23:59:59"})
        with self.assertRaises(ValueError):
            self.load([self.row,late_november], end="2026-12-01")
        self.assertEqual(snapshot(self.db), before)

    def test_two_old_candidates_cannot_share_a_corrected_timestamp(self):
        early = dict(self.row, **{"Дата операции":"30.11.2026 07:59:59"})
        late = dict(self.row, **{"Дата операции":"30.11.2026 08:00:01"})
        self.load([early,late])
        before = snapshot(self.db)
        with self.assertRaises(ValueError):
            self.load([self.row])
        self.assertEqual(snapshot(self.db), before)

    def test_respects_callers_transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        self.load([self.row])
        self.db.rollback()
        self.assertEqual(snapshot(self.db)["operations"], [])

    def test_day_and_week_exports_preserve_saved_decision_after_reopen(self):
        week = [dict(self.row, **{"Дата операции": "29.11.2026 11:00:00"}), self.row, self.row]
        day = week[1:]
        self.load(week, "2026-11-24")
        with self.db:
            self.db.execute("INSERT INTO series VALUES ('demo', 'Кино', 'Высокая', 'месяц', 'Пример')")
            self.db.execute("INSERT INTO link VALUES ('demo', (SELECT MIN(id) FROM operation))")
        set_decision(self.db, "demo", "confirmed")
        before = snapshot(self.db)
        for rows, start in ((day, "2026-11-30"), (week, "2026-11-24")):
            result = self.load(list(reversed(rows)), start)
            self.assertEqual(result, {"rows": len(rows), "inserted": 0, "updated": 0, "unchanged": len(rows)})
        with connect(self.dbpath) as reopened:
            for rows, start in ((week, "2026-11-24"), (day, "2026-11-30")):
                result = import_csv(reopened, blob(rows, self.row), start, "2026-11-30")
                self.assertEqual(result["unchanged"], len(rows))
            self.assertEqual(snapshot(reopened), before)
