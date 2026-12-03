import csv
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path

from finance_hub import connect
from ledger_sync import import_csv
from spending import (
    list_spending_operations,
    record_spending_receipt,
    summarize_spending,
    update_operation_details,
)
from sync_service import SyncService

HEADER = ["Дата операции", "Имя счёта", "Описание", "Категория по-умолчанию", "Ваша категория", "Валюта операции",
          "Сумма операции", "Статус", "Учёт в аналитике", "Дата проведения", "Тип операции"]


def bank_csv(*rows):
    file = io.StringIO(newline="")
    writer = csv.writer(file, delimiter=";")
    writer.writerow(HEADER)
    writer.writerows(rows)
    return file.getvalue().encode()


def bank_row(day, merchant, amount, *, kind="Покупка", posted=None, account="Демо", status="Ок"):
    return (f"{day} 12:00:00", account, merchant, "Покупки", "", "RUB", amount, status, "Да", posted or day, kind)


class SpendingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "spending.sqlite3"
        self.conn = connect(path)
        self.db = self.conn.__enter__()
        self.addCleanup(self.conn.__exit__, None, None, None)
        SyncService(path, downloads=directory.name)

    def receipt(self, first, last, identity="demo"):
        with self.db:
            self.db.execute("INSERT INTO export_receipt VALUES (?,?,?,?,?,?)", (identity, 1, first, last, "demo", "{}"))
            record_spending_receipt(self.db, identity, first, last)

    def test_spending_refund_uses_posted_date(self):
        data = bank_csv(bank_row("01.06.2026", "Покупка", "-1000", posted="02.06.2026"),
                        bank_row("03.06.2026", "Возврат", "300", kind="Возврат", posted="04.06.2026"),
                        bank_row("02.06.2026", "Перевод", "-200", kind="Перевод"),
                        bank_row("02.06.2026", "Отклонено", "-1000", status="Отказ"))
        import_csv(self.db, data, "2026-06-01", "2026-06-07")
        self.receipt("2026-06-01", "2026-06-07")
        update_operation_details(self.db, 2, {"refundOf":1})
        result = summarize_spending(self.db, "2026-06-01", "2026-06-05", [], "RUB")
        self.assertEqual((result["gross"], result["refunds"], result["net"]), (100000, 30000, 70000))
        self.assertEqual(summarize_spending(self.db, "2026-06-04", "2026-06-04", [], "RUB")["net"], -30000)
        filters = {"start":"2026-06-01", "end":"2026-06-05", "currency":"RUB"}
        self.assertEqual({row["id"] for row in list_spending_operations(self.db, filters, "expenses")["rows"]}, {1, 2})
        self.assertEqual(len(list_spending_operations(self.db, filters, "all")["rows"]), 4)

    def test_unverified_account_has_no_zero_total(self):
        data = bank_csv(bank_row("02.06.2026", "Покупка", "-100"))
        import_csv(self.db, data, "2026-06-01", "2026-06-06")
        self.receipt("2026-06-01", "2026-06-06")
        result = summarize_spending(self.db, "2026-06-01", "2026-06-05", ["Другой счёт"], "RUB")
        self.assertIsNone(result["net"])
        self.assertEqual(result["coverage"]["state"], "unconfirmed")

    def test_mtd_comparison_uses_complete_days(self):
        rows = bank_csv(bank_row("01.04.2026", "Раньше", "-100"), bank_row("02.04.2026", "Позже", "-500"),
                        bank_row("01.05.2026", "Сейчас", "-200"), bank_row("02.05.2026", "Сегодня", "-1000"))
        import_csv(self.db, rows, "2026-04-01", "2026-05-02")
        self.receipt("2026-04-01", "2026-05-02")
        result = summarize_spending(self.db, "2026-05-01", "2026-05-02", [], "RUB", today=date(2026, 5, 2))
        self.assertEqual(result["net"], 120000)
        self.assertEqual(result["comparison"]["net"], 10000)
        self.assertEqual(result["comparison"]["currentNet"], 20000)

    def test_local_category_survives_csv_reimport(self):
        data = bank_csv(bank_row("02.06.2026", "Демо", "-10"))
        import_csv(self.db, data, "2026-06-01", "2026-06-06")
        update_operation_details(self.db, 1, {"category":"Моя категория"})
        counts = import_csv(self.db, data, "2026-06-01", "2026-06-06")
        self.assertEqual(counts["unchanged"], 1)
        filters = {"start":"2026-06-01", "end":"2026-06-05", "currency":"RUB"}
        self.assertEqual(list_spending_operations(self.db, filters, "expenses")["rows"][0]["category"], "Моя категория")

    def test_ambiguous_optional_fields_do_not_attach_to_arbitrary_legacy_ids(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        import_csv(self.db, bank_csv(first, second), *ranges)
        before = list_spending_operations(self.db, {"start":ranges[0], "end":ranges[1], "currency":"RUB"}, "all")["rows"]
        import_csv(self.db, bank_csv(second, first), *ranges)
        after = list_spending_operations(self.db, {"start":ranges[0], "end":ranges[1], "currency":"RUB"}, "all")["rows"]
        self.assertEqual(before, after)
        self.assertEqual([row["posted"] for row in after], [None, None])

    def test_corrected_original_invalidates_refunds_without_erasing_links(self):
        ranges = ("2026-06-01", "2026-06-06")
        refund1 = bank_row("03.06.2026", "Первый возврат", "300", kind="Возврат")
        refund2 = bank_row("04.06.2026", "Второй возврат", "300", kind="Возврат")
        import_csv(self.db, bank_csv(bank_row("02.06.2026", "Покупка", "-1000"), refund1, refund2), *ranges)
        update_operation_details(self.db, 2, {"refundOf":1})
        update_operation_details(self.db, 3, {"refundOf":1})
        import_csv(self.db, bank_csv(bank_row("02.06.2026", "Покупка", "-400"), refund1, refund2), *ranges)
        summary = summarize_spending(self.db, *ranges, [], "RUB")
        self.assertEqual((summary["gross"], summary["refunds"], summary["net"]), (40000, 0, 40000))
        self.assertEqual(self.db.execute("SELECT count(*) FROM spending_operation_edit WHERE refund_of=1").fetchone()[0], 2)

    def test_explicit_fees_are_confirmed_and_estimates_has_its_own_journal(self):
        ranges = ("2026-06-01", "2026-06-06")
        legacy = list(bank_row("02.06.2026", "Списание", "-120"))
        legacy[-2:] = ["", ""]
        import_csv(self.db, bank_csv(bank_row("02.06.2026", "Комиссия", "-50", kind="Комиссия"),
                                     legacy, bank_row("03.06.2026", "Ошибка", "-120", status="Отказ")), *ranges)
        summary = summarize_spending(self.db, *ranges, [], "RUB")
        self.assertEqual((summary["gross"], summary["estimated"]["gross"]), (5000, 12000))
        filters = {"start":ranges[0], "end":ranges[1], "currency":"RUB"}
        self.assertEqual([row["merchant"] for row in list_spending_operations(self.db, filters, "expenses")["rows"]], ["Комиссия"])
        self.assertEqual([row["merchant"] for row in list_spending_operations(self.db, filters, "estimated")["rows"]], ["Списание"])
