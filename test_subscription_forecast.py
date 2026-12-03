import tempfile
import unittest
from datetime import date
from pathlib import Path

from finance_hub import connect, set_decision
from ledger_sync import import_csv
from spending import BankEvidence, save_bank_evidence
from subscription_forecast import (
    ReviewConflict,
    forecast_subscriptions,
    save_subscription_review,
    subscription_review,
)
from subscriptions import refresh_subscriptions
from test_spending import bank_csv, bank_row


class SubscriptionReviewTests(unittest.TestCase):
    def setUp(self):
        setup = tempfile.TemporaryDirectory()
        self.addCleanup(setup.cleanup)
        self.database = Path(setup.name) / "subscriptions.sqlite3"
        self.db = self.enterContext(connect(self.database))

    def record(self, value, day, label="Local subscription"):
        with self.db:
            return self.db.execute("INSERT INTO operation(occurred,account,merchant,category,currency,cents,status,in_analytics) "
                "VALUES (?,'demo',?,'Цифровые товары','RUB',?,'Ок',1)", (day + "T10:00:00", label, -value)).lastrowid

    def create(self, **values):
        return save_subscription_review(self.db, {"action":"create", "label":"Local subscription", "kind":"subscription",
            "amount":360000, "currency":"RUB", "cadence":"год", "nextDate":"2027-01-10", **values})

    def test_annual_payment_has_one_charge_and_monthly_equivalent(self):
        result = self.create()
        forecast = forecast_subscriptions(self.db, date(2027, 1, 1))
        self.assertEqual([(row["id"],row["date"],row["cents"]) for row in forecast["calendar"]],
                         [(result["id"],"2027-01-10",360000)])
        self.assertEqual(forecast["totals"]["RUB"]["monthly"], 30000)

    def test_post_cancel_charge_reopens_review_without_restoring_forecast(self):
        first = self.record(30000, "2026-08-07")
        for day in ("2026-09-07", "2026-10-07"):
            self.record(30000, day)
        with self.db:
            refresh_subscriptions(self.db)
        key = self.db.execute("SELECT seq FROM link WHERE op=?", (first,)).fetchone()[0]
        set_decision(self.db, key, "confirmed")
        item = subscription_review(self.db, key)
        save_subscription_review(self.db, {"action":"cancel", "id":key, "version":item["version"], "date":"2026-10-31"})
        self.record(30000, "2026-11-07")
        with self.db:
            refresh_subscriptions(self.db)
        updated = subscription_review(self.db, key)
        self.assertEqual(updated["warning"], "charge_after_cancel")
        self.assertEqual(updated["cancelDate"], "2026-10-31")
        self.assertEqual(forecast_subscriptions(self.db, date(2026, 12, 1))["calendar"], [])

    def test_legacy_review_survives_migration_and_repeated_csv(self):
        first = self.record(30000, "2026-08-07")
        with self.db:
            self.db.execute("INSERT INTO series VALUES ('legacy','Демо','На проверку','месяц','Старое решение')")
            self.db.execute("INSERT INTO link VALUES ('legacy',?)", (first,))
            self.db.execute("INSERT INTO decision VALUES ('legacy','review')")
        before = subscription_review(self.db, "legacy")
        with self.db:
            refresh_subscriptions(self.db)
            refresh_subscriptions(self.db)
        self.assertEqual(subscription_review(self.db,"legacy")["status"], "review")
        self.assertEqual(subscription_review(self.db,"legacy")["version"], before["version"])
        self.assertEqual(self.db.execute("SELECT op FROM link WHERE seq='legacy'").fetchone()[0], first)

    def test_stale_editor_cannot_override_legacy_manual_decision(self):
        item = self.create()
        set_decision(self.db, item["id"], "rejected")
        with self.assertRaises(ReviewConflict):
            save_subscription_review(self.db, {"action":"update", "id":item["id"], "version":item["version"], "category":"Прочее"})

    def test_manual_unlink_is_preserved_when_detector_sees_payment_again(self):
        payment = self.record(30000, "2026-12-01")
        item = self.create()
        action = {"action":"link", "id":item["id"], "version":item["version"], "operation":payment}
        item = save_subscription_review(self.db, action)
        self.assertEqual([row["id"] for row in item["payments"]], [payment])
        save_subscription_review(self.db, action | {"action":"unlink", "version":item["version"]})
        with self.db:
            refresh_subscriptions(self.db)
        self.assertEqual(subscription_review(self.db,item["id"])["payments"], [])
        self.assertIsNone(self.db.execute("SELECT seq FROM link WHERE op=?", (payment,)).fetchone())

    def test_monthly_schedule_recovers_anchor_after_short_month(self):
        self.create(nextDate="2027-01-31", cadence="месяц")
        results = forecast_subscriptions(self.db, date(2027,1,1), months=3)
        self.assertEqual([row["date"] for row in results["calendar"]], ["2027-01-31","2027-02-28","2027-03-31"])

    def test_detected_history_recovers_anchor_after_short_month(self):
        for day in ("2026-12-31", "2027-01-31", "2027-02-28"):
            payment = self.record(30000, day)
        with self.db:
            refresh_subscriptions(self.db)
        key = self.db.execute("SELECT seq FROM link WHERE op=?", (payment,)).fetchone()[0]
        set_decision(self.db, key, "confirmed")
        result = forecast_subscriptions(self.db, date(2027,3,1), months=1)
        self.assertEqual([row["date"] for row in result["calendar"]], ["2027-03-31"])

    def test_annual_equivalent_remains_when_short_forecast_does_not_include_due_date(self):
        self.create(nextDate="2027-06-10")
        result = forecast_subscriptions(self.db, date(2027,1,1), months=1)
        self.assertIsNone(result["totals"]["RUB"]["actual"])
        self.assertEqual(result["totals"]["RUB"]["monthly"], 30000)
        self.assertEqual(result["calendar"], [])

    def test_fact_uses_posted_date_and_the_same_payment_replaces_nearby_expectation(self):
        item = self.create()
        op = self.record(360000, "2027-01-08")
        with self.db:
            save_bank_evidence(self.db, op, BankEvidence("2027-01-09", "purchase", "Демо", None))
        save_subscription_review(self.db, {"action":"link", "id":item["id"], "version":item["version"], "operation":op})
        before = forecast_subscriptions(self.db, date(2027,1,8), months=1)
        self.assertIsNone(before["totals"]["RUB"]["actual"])
        after = forecast_subscriptions(self.db, date(2027,1,9), months=1)
        self.assertEqual(after["totals"]["RUB"]["actual"], 360000)
        self.assertEqual(after["calendar"], [])

    def test_bank_category_correction_makes_open_editor_stale(self):
        item = self.create()
        row = list(bank_row("02.12.2026", "Local subscription", "-399"))
        window = ("2026-12-01", "2026-12-03")
        import_csv(self.db, bank_csv(row), *window)
        item = save_subscription_review(self.db, {"action":"link", "id":item["id"], "version":item["version"], "operation":1})
        row[3] = "Категория исправлена"
        import_csv(self.db, bank_csv(row), *window)
        with self.db:
            refresh_subscriptions(self.db)
        self.assertGreater(subscription_review(self.db,item["id"])["version"], item["version"])
        with self.assertRaises(ReviewConflict):
            save_subscription_review(self.db, {"action":"update", "id":item["id"], "version":item["version"], "category":"Устарело"})

    def test_analytics_eligibility_correction_and_transfer_do_not_count_as_paid(self):
        item = self.create()
        row = list(bank_row("02.12.2026", "Local subscription", "-399"))
        window = ("2026-12-01", "2026-12-03")
        import_csv(self.db, bank_csv(row), *window)
        item = save_subscription_review(self.db, {"action":"link", "id":item["id"], "version":item["version"], "operation":1})
        self.assertEqual(forecast_subscriptions(self.db,date(2026,12,3))["totals"]["RUB"]["actual"], 39900)
        for included, kind in (("Нет", "Покупка"), ("Да", "Перевод")):
            row[8], row[10] = included, kind
            import_csv(self.db, bank_csv(row), *window)
            with self.db:
                refresh_subscriptions(self.db)
            current = subscription_review(self.db, item["id"])
            self.assertGreater(current["version"], item["version"])
            item = current
            result = forecast_subscriptions(self.db,date(2026,12,3))["totals"]["RUB"]
            self.assertIsNone(result["actual"])
            self.assertEqual(result["observed"], 0)
