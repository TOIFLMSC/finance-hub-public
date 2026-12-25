import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from finance_hub import connect
from ledger_sync import import_csv
from spending import (
    list_spending_operations,
    record_spending_receipt,
    spending_operation,
    summarize_spending,
    update_operation_details,
)
from subscription_forecast import linked_payments
from sync_service import SyncService

HEADER = ["Дата операции", "Имя счёта", "Описание", "Категория по-умолчанию", "Ваша категория", "Валюта операции",
          "Сумма операции", "Статус", "Учёт в аналитике", "Дата проведения", "Тип операции"]


def bank_csv(*rows, include_mcc=False):
    file = io.StringIO(newline="")
    writer = csv.writer(file, delimiter=";")
    writer.writerow([*HEADER, "MCC"] if include_mcc else HEADER)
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

    def receipt(self, first, last, identity="demo", observed=None):
        if observed is None:
            observed = datetime.combine(date.fromisoformat(last) + timedelta(days=1), time(), UTC)
        with self.db:
            self.db.execute("INSERT INTO export_receipt VALUES (?,?,?,?,?,?)",
                            (identity, int(observed.timestamp()), first, last, "demo", "{}"))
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

    def test_migrates_existing_bank_evidence_and_replays_csv_with_mcc(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "legacy.sqlite3"
        original = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        ranges = ("2026-06-01", "2026-06-06")
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE operation (id INTEGER PRIMARY KEY, occurred TEXT, account TEXT, merchant TEXT,
                    category TEXT, currency TEXT, cents INTEGER, status TEXT, in_analytics INTEGER);
                INSERT INTO operation VALUES (41,'2026-06-02T12:00:00','Демо','Демо','Покупки','RUB',-1000,'Ок',1);
                CREATE TABLE spending_bank_evidence (operation INTEGER PRIMARY KEY REFERENCES operation(id),
                    posted TEXT, kind TEXT, original TEXT, custom TEXT);
                INSERT INTO spending_bank_evidence VALUES (41,'2026-06-03','purchase','Покупки',NULL);
            """)
        query = "SELECT operation,posted,kind,mcc FROM spending_bank_evidence"
        with connect(path) as db:
            self.assertEqual(tuple(db.execute(query).fetchone()), (41,"2026-06-03","purchase",None))
            with db:
                db.execute("INSERT INTO series VALUES ('demo','Демо','Высокая','месяц','Пример')")
                db.execute("INSERT INTO link VALUES ('demo',41)")
            for code in ("123", "12345", "１２３４", " 0742 ", "", "0742"):
                stats = import_csv(db, bank_csv((*original,code), include_mcc=True), *ranges)
                self.assertEqual(stats, {"rows":1,"inserted":0,"updated":0,"unchanged":1})
                expected = "0742" if code == "0742" else None
                self.assertEqual(tuple(db.execute(query).fetchone()), (41,"2026-06-03","purchase",expected))
                self.assertEqual(linked_payments(db, "demo")["demo"][0]["mcc"], expected)
        with connect(path) as db:
            import_csv(db, bank_csv(original), *ranges)
            self.assertEqual(tuple(db.execute(query).fetchone()), (41,"2026-06-03","purchase","0742"))

    def test_mcc_backfill_preserves_rows_distinguished_by_existing_posting_dates(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        import_csv(self.db, bank_csv(first, second), *ranges)
        rows = ((*second,"7372"), (*first,"5818"))
        query = "SELECT operation,posted,mcc FROM spending_bank_evidence ORDER BY operation"
        for ordered in (rows, reversed(rows)):
            self.assertEqual(import_csv(self.db, bank_csv(*ordered, include_mcc=True), *ranges)["unchanged"], 2)
            self.assertEqual([tuple(row) for row in self.db.execute(query)], [(1,"2026-06-03","5818"),(2,"2026-06-04","7372")])

    def test_conflicting_mcc_backfill_stays_unknown_for_identical_rows(self):
        ranges = ("2026-06-01", "2026-06-06")
        payment = bank_row("02.06.2026", "Демо", "-10")
        import_csv(self.db, bank_csv(payment, payment), *ranges)
        rows = ((*payment,"7372"), (*payment,"5818"))
        query = "SELECT operation,posted,mcc FROM spending_bank_evidence ORDER BY operation"
        for ordered in (rows, reversed(rows)):
            self.assertEqual(import_csv(self.db, bank_csv(*ordered, include_mcc=True), *ranges)["unchanged"], 2)
            self.assertEqual([tuple(row) for row in self.db.execute(query)], [(1,"2026-06-02",None),(2,"2026-06-02",None)])

    def test_ambiguous_mcc_does_not_erase_previously_identified_bank_dates(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        import_csv(self.db, bank_csv(first, second), *ranges)
        missing_date = [*first[:-2], "", first[-1]]
        rows = ((*missing_date,"7372"), (*missing_date,"5818"))
        query = "SELECT operation,posted,mcc FROM spending_bank_evidence ORDER BY operation"
        for ordered in (rows, reversed(rows)):
            self.assertEqual(import_csv(self.db, bank_csv(*ordered, include_mcc=True), *ranges)["unchanged"], 2)
            self.assertEqual([tuple(row) for row in self.db.execute(query)], [(1,"2026-06-03",None),(2,"2026-06-04",None)])

    def test_replay_without_posting_dates_preserves_previously_identified_mcc(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        import_csv(self.db, bank_csv((*first,"5818"), (*second,"7372"), include_mcc=True), *ranges)
        query = "SELECT operation,posted,mcc FROM spending_bank_evidence ORDER BY operation"
        before = [(1,"2026-06-03","5818"),(2,"2026-06-04","7372")]
        self.assertEqual([tuple(row) for row in self.db.execute(query)], before)
        missing_date = [*first[:-2], "", first[-1]]
        rows = ((*missing_date,"7372"), (*missing_date,"5818"))
        for ordered in (rows, reversed(rows)):
            self.assertEqual(import_csv(self.db, bank_csv(*ordered, include_mcc=True), *ranges)["unchanged"], 2)
            self.assertEqual([tuple(row) for row in self.db.execute(query)], before)

    def test_confirmed_mcc_does_not_override_conflicting_posting_evidence(self):
        ranges = ("2026-06-01", "2026-06-06")
        def payment(posted):
            return bank_row("02.06.2026", "Демо", "-10", posted=posted)
        import_csv(self.db, bank_csv((*payment("03.06.2026"),"5818"), (*payment("04.06.2026"),"7372"), include_mcc=True), *ranges)
        import_csv(self.db, bank_csv((*payment("05.06.2026"),"7372"), (*payment("06.06.2026"),"5818"), include_mcc=True), *ranges)
        query = "SELECT operation,posted,mcc FROM spending_bank_evidence ORDER BY operation"
        self.assertEqual([tuple(row) for row in self.db.execute(query)], [(1,None,None),(2,None,None)])

    def test_ambiguous_optional_fields_do_not_attach_to_arbitrary_legacy_ids(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        legacy = list(first)
        legacy[-2] = ""
        import_csv(self.db, bank_csv(legacy, legacy), *ranges)
        import_csv(self.db, bank_csv(first, second), *ranges)
        before = list_spending_operations(self.db, {"start":ranges[0], "end":ranges[1], "currency":"RUB"}, "all")["rows"]
        import_csv(self.db, bank_csv(second, first), *ranges)
        after = list_spending_operations(self.db, {"start":ranges[0], "end":ranges[1], "currency":"RUB"}, "all")["rows"]
        self.assertEqual(before, after)
        self.assertEqual([row["posted"] for row in after], [None, None])

    def test_distinct_bank_evidence_keeps_row_ids_after_replay(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        import_csv(self.db, bank_csv(first, second), *ranges)
        query = "SELECT operation,posted FROM spending_bank_evidence ORDER BY operation"
        before = self.db.execute(query).fetchall()
        self.assertEqual([tuple(row) for row in before], [(1,"2026-06-03"),(2,"2026-06-04")])
        self.assertEqual(import_csv(self.db, bank_csv(second, first), *ranges)["unchanged"], 2)
        self.assertEqual(self.db.execute(query).fetchall(), before)

    def test_mixed_old_and_new_duplicates_stay_unconfirmed_on_every_replay(self):
        ranges = ("2026-06-01", "2026-06-06")
        first = bank_row("02.06.2026", "Демо", "-10", posted="03.06.2026")
        second = bank_row("02.06.2026", "Демо", "-10", posted="04.06.2026")
        legacy = list(first)
        legacy[-2] = ""
        import_csv(self.db, bank_csv(legacy), *ranges)
        update_operation_details(self.db, 1, {"category":"Моя категория"})
        query = "SELECT operation,posted FROM spending_bank_evidence ORDER BY operation"
        for incoming in ((first, second), (first, second), (second, first)):
            import_csv(self.db, bank_csv(*incoming), *ranges)
            self.assertEqual([tuple(row) for row in self.db.execute(query)], [(1,None),(2,None)])
        self.assertEqual(self.db.execute("SELECT category FROM spending_operation_edit WHERE operation=1").fetchone()[0], "Моя категория")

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

    def test_closed_month_uses_adjacent_equal_window(self):
        start, end = "2026-01-10", "2026-03-31"
        import_csv(self.db, bank_csv(bank_row("01.03.2026", "Покупка", "-8"), bank_row("31.03.2026", "Покупка", "-100")), start, end)
        self.receipt(start, end)
        result = summarize_spending(self.db, "2026-03-01", end, [], "RUB", today=date(2026,6,3))
        self.assertEqual((result["comparison"]["currentEnd"], result["comparison"]["currentNet"]), (end, 10800))
        self.assertEqual(result["comparison"]["start"], "2026-01-29")

    def test_morning_receipt_does_not_confirm_full_day(self):
        day = "2026-06-01"
        self.receipt(day, day, observed=datetime(2026,6,1,6,tzinfo=UTC))
        result = summarize_spending(self.db, day, day, [], "RUB", today=date(2026,6,2))
        self.assertIsNone(result["net"])
        self.assertIsNone(result["comparison"])
        self.assertEqual(result["coverage"]["state"], "partial")
        self.receipt(day, day, identity="after-close")
        self.assertEqual(summarize_spending(self.db, day, day, [], "RUB")["net"], 0)

    def test_legacy_receipt_after_midnight_does_not_confirm_its_final_day(self):
        with self.db:
            stamp = int(datetime(2026,6,1,21,1,tzinfo=UTC).timestamp())
            self.db.execute("INSERT INTO export_receipt VALUES (?,?,?,?,?,?)",
                            ("legacy", stamp, "2026-05-26", "2026-06-01", "demo", "{}"))
        self.assertIsNone(summarize_spending(self.db, "2026-06-01", "2026-06-01", [], "RUB")["net"])
        self.assertEqual(summarize_spending(self.db, "2026-05-31", "2026-05-31", [], "RUB")["net"], 0)

    def test_empty_bank_categories_match_exact_category_drilldown(self):
        source = list(bank_row("02.06.2026", "Покупка", "-8"))
        source[3] = ""
        start, end = "2026-06-01", "2026-06-06"
        import_csv(self.db, bank_csv(source), start, end)
        label = summarize_spending(self.db, start, end, [], "RUB")["categories"][0]["key"]
        result = list_spending_operations(self.db, {"start":start, "end":end, "currency":"RUB", "category":label}, "expenses")
        self.assertEqual(result["total"], 1)

    def test_refund_search_reaches_purchases_older_than_suggested_list(self):
        start, end = "2026-06-01", "2026-06-06"
        candidates = [bank_row("02.06.2026", "Самая ранняя", "-8"),
                      *[bank_row("03.06.2026", f"Демо {index}", "-10") for index in range(1,32)]]
        import_csv(self.db, bank_csv(*candidates, bank_row("04.06.2026", "Возврат", "1", kind="Возврат")), start, end)
        self.assertNotIn(1, [row["id"] for row in spending_operation(self.db, 33)["refundCandidates"]])
        self.assertEqual([row["id"] for row in spending_operation(self.db, 33, "ранняя")["refundCandidates"]], [1])
