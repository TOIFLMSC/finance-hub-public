import hashlib
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from finance_hub import connect
from sync_service import SyncService


class SyncServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.downloads = self.folder / "downloads"
        (self.downloads / "FinanceHub").mkdir(parents=True)
        self.db = self.folder / "private" / "test.sqlite3"
        self.db.parent.mkdir()
        with connect(self.db):
            pass
        self.now = datetime(2026, 12, 3, 12, tzinfo=timezone(timedelta(hours=3)))
        self.service = self.new_service()

    def new_service(self):
        return SyncService(self.db, downloads=self.downloads, clock=lambda: self.now)

    def finish(self, job, **data):
        return self.service.finish({"id": job["id"], **data})

    def test_hourly_login_and_restart_do_not_overlap_an_active_job(self):
        job = self.service.claim()
        self.assertEqual((job["start"], job["end"]), ("2026-11-27", "2026-12-03"))
        self.assertEqual(self.service.request_now()["state"], "working")
        with closing(sqlite3.connect(self.db)) as db:
            before = db.execute("SELECT * FROM export_sync").fetchone()
            self.assertIsNotNone(before)
            self.service = self.new_service()
            self.assertEqual(db.execute("SELECT * FROM export_sync").fetchone(), before)
        self.assertEqual(self.service.claim(), {})
        self.assertEqual(self.finish(job, status="login")["state"], "login")
        self.now += timedelta(minutes=59)
        self.assertEqual(self.service.claim(), {})
        self.now += timedelta(minutes=1)
        retry = self.service.claim()
        self.assertNotEqual(job["id"], retry["id"])
        self.finish(retry, status="unavailable")
        self.service.request_now()
        self.assertIn("id", self.service.claim())

    def test_one_claim_wins_when_workers_race(self):
        with ThreadPoolExecutor(4) as pool:
            claimed = list(pool.map(lambda _: self.service.claim(), range(8)))
        self.assertEqual(sum(bool(job) for job in claimed), 1)

    def test_tunnel_upload_imports_without_a_server_download_and_retries_once(self):
        job = self.service.claim()
        receipt = {"id": job["id"], "status": "downloaded"}
        with patch("sync_service.import_csv", return_value={}) as importer:
            status = self.service.finish(receipt, uploaded=b"tunneled synthetic CSV")
            self.assertEqual(status["state"], "ok")
            self.assertTrue(status["uploadReceived"])
            self.service = self.new_service()
            self.assertTrue(self.service.finish(receipt, uploaded=b"tunneled synthetic CSV")["uploadReceived"])
            importer.assert_called_once()
        self.assertFalse(any((self.downloads / "FinanceHub").iterdir()))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT job FROM export_receipt").fetchall(), [(job["id"],)])

    def test_tunnel_upload_can_retry_after_a_temporary_disk_failure(self):
        job = self.service.claim()
        receipt = {"id": job["id"], "status": "downloaded"}
        with patch.object(self.service, "_archive", side_effect=OSError), self.assertRaises(OSError):
            self.service.finish(receipt, uploaded=b"tunneled synthetic CSV")
        with patch("sync_service.import_csv", return_value={}):
            self.assertTrue(self.service.finish(receipt, uploaded=b"tunneled synthetic CSV")["uploadReceived"])

    def test_expired_result_cannot_modify_new_job(self):
        old = self.service.claim()
        self.now += timedelta(minutes=20)
        self.assertEqual(self.service.status()["state"], "unavailable")
        self.assertEqual(self.service.claim(), {})
        self.now += timedelta(hours=1)
        active = self.service.claim()
        with self.assertRaises(ValueError):
            self.finish(old, status="login")
        with self.assertRaises(ValueError):
            self.finish(old, status="downloaded", filename=self.place_file(old))
        self.assertEqual(self.service.status()["state"], "working")
        self.assertEqual(self.finish(active, status="login")["state"], "login")

    def test_downloaded_result_survives_lease_expiry_and_restart_until_replaced(self):
        job = self.service.claim()
        self.now += timedelta(minutes=12)
        self.assertEqual(self.service.status()["state"], "unavailable")
        self.assertEqual(self.service.claim(), {})
        self.service = self.new_service()
        with self.assertRaises(ValueError):
            self.finish(job, status="error")
        self.assertEqual(self.success(job)["state"], "ok")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT job FROM export_receipt").fetchall(), [(job["id"],)])

    def test_manual_request_can_replace_an_expired_lease(self):
        old = self.service.claim()
        self.now += timedelta(minutes=12)
        self.assertEqual(self.service.request_now()["state"], "waiting")
        new = self.service.claim()
        self.assertNotEqual(old["id"], new["id"])
        with self.assertRaises(ValueError):
            self.finish(old, status="downloaded", filename=self.place_file(old))

    def place_file(self, job):
        leaf = job["id"] + ".csv"
        (self.downloads / "FinanceHub" / leaf).write_bytes(b"test CSV")
        return leaf

    def success(self, job):
        counts = {"rows": 2, "inserted": 0, "updated": 0, "unchanged": 2}
        leaf = self.place_file(job)
        with patch("sync_service.import_csv", return_value=counts) as merge:
            result = self.finish(job, status="downloaded", filename=leaf)
            self.assertEqual(merge.call_args.args[1:], (b"test CSV", job["start"], job["end"]))
            self.assertEqual(result["counts"], counts)
            self.finish(job, status="downloaded", filename=leaf)
            self.assertEqual(merge.call_count, 1)
        return result

    def test_success_even_without_new_rows_then_weekly_and_gap(self):
        initial = self.success(self.service.claim())
        self.assertEqual(initial["end"], "2026-12-03")
        self.assertEqual(initial["state"], "ok")
        archives = list((self.db.parent / "exports" / initial["end"]).glob("*.csv"))
        self.assertEqual([path.read_bytes() for path in archives], [b"test CSV"])
        self.now += timedelta(hours=1)
        second = self.success(self.service.claim())
        self.assertGreater(second["last_success"], initial["last_success"])
        self.now += timedelta(days=7)
        audit = self.service.claim()
        self.assertEqual(audit["start"], "2026-11-11")
        self.success(audit)
        self.now += timedelta(days=50)
        self.service = self.new_service()
        resumed = self.service.claim()
        self.assertLess(resumed["start"], audit["end"])
        self.assertEqual(resumed["end"], self.now.date().isoformat())

    def test_failed_merge_is_atomic_and_leaves_prior_coverage(self):
        original = self.success(self.service.claim())
        self.now += timedelta(days=1)
        job = self.service.claim()
        def broken_merge(db, *args):
            db.execute("CREATE TABLE example_is_rolled_back (val TEXT)")
            raise ValueError("invalid test input")
        with patch("sync_service.import_csv", side_effect=broken_merge):
            result = self.finish(job, status="downloaded", filename=self.place_file(job))
        self.assertEqual(result["state"], "error")
        self.assertEqual(result["last_success"], original["last_success"])
        self.assertEqual(result["end"], original["end"])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='example_is_rolled_back'").fetchone())

    def test_rejects_other_file_without_calling_importer(self):
        job = self.service.claim()
        with patch("sync_service.import_csv") as merge:
            result = self.finish(job, status="downloaded", filename="../statement.csv")
            self.assertEqual(result["state"], "error")
            merge.assert_not_called()

    def test_archives_real_merge_and_duplicate_before_and_after_restart(self):
        from finance_hub import connect, import_snapshot, set_decision, snapshot
        from test_finance_hub import ImportTests, write_csv

        fixture = ImportTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with connect(self.db) as db:
            import_snapshot(db, fixture.bank, fixture.series)
            series_id = snapshot(db)["series"][0]["id"]
            set_decision(db, series_id, "confirmed")
        job = self.service.claim()
        new_row = dict(fixture.row, **{"Дата операции": "03.12.2026 08:14:00"})
        leaf = job["id"] + ".csv"
        write_csv(self.downloads / "FinanceHub" / leaf, [new_row, new_row])
        self.assertEqual(self.finish(job, status="downloaded", filename=leaf)["counts"]["inserted"], 2)
        self.service = self.new_service()
        retried = self.service.claim()
        leaf = retried["id"] + ".csv"
        write_csv(self.downloads / "FinanceHub" / leaf, [new_row, new_row])
        self.assertEqual(self.finish(retried, status="downloaded", filename=leaf)["counts"]["unchanged"], 2)
        with connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM operation").fetchone()[0], 5)
            self.assertEqual(snapshot(db)["series"][0]["status"], "confirmed")
            self.assertEqual(db.execute("SELECT COUNT(DISTINCT digest), COUNT(*) FROM export_receipt").fetchone()[:],
                             (1, 2))

    def test_rotation_at_first_job_of_new_moscow_day_preserves_receipts(self):
        first = self.service.claim()
        self.success(first)
        day = self.db.parent / "exports" / first["end"]
        leaf = first["id"] + ".csv"
        self.assertEqual((day / leaf).read_bytes(), b"test CSV")
        self.assertFalse((self.downloads / "FinanceHub" / leaf).exists())
        spare = day / "my-keep.csv"
        spare.write_bytes(b"unrelated")
        self.now += timedelta(hours=1)
        self.success(self.service.claim())
        self.assertEqual(len(list(day.glob("*.csv"))), 3)
        # Simulate files kept by the previous version of the app.
        legacy = day.parent / (hashlib.sha256(b"test CSV").hexdigest() + ".csv")
        legacy.write_bytes(b"test CSV")
        self.place_file(first)
        stamp = self.now.timestamp()
        os.utime(self.downloads / "FinanceHub" / leaf, (stamp, stamp))
        self.now += timedelta(days=1)
        self.service.status()
        self.assertTrue((day / leaf).exists())
        self.assertTrue(self.service.claim())
        self.assertEqual(list(day.glob("*.csv")), [spare])
        self.assertFalse(legacy.exists())
        self.assertFalse((self.downloads / "FinanceHub" / leaf).exists())
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM export_receipt").fetchone()[0], 2)

    def test_rotation_cleans_failed_download_without_receipt_or_archive(self):
        self.now = self.now.replace(hour=23, minute=59)
        job = self.service.claim()
        stage = self.downloads / "FinanceHub"
        failed = stage / (job["id"] + ".csv")
        failed.touch()
        stamp = self.now.timestamp()
        os.utime(failed, (stamp, stamp))
        self.assertEqual(self.finish(job, status="downloaded", filename=failed.name)["state"], "error")
        foreign = stage / ("f" * 32 + ".csv")
        foreign.write_bytes(b"unrelated")
        os.utime(foreign, (stamp, stamp))

        self.service.request_now()
        self.finish(self.service.claim(), status="login")
        self.assertTrue(failed.exists())
        self.now += timedelta(minutes=1)
        self.service = self.new_service()
        self.assertTrue(self.service.claim())
        self.assertEqual(list(stage.iterdir()), [foreign])

    def test_rotation_preserves_active_download_across_moscow_midnight(self):
        self.now = self.now.replace(hour=23, minute=59)
        job = self.service.claim()
        leaf = self.place_file(job)
        self.now += timedelta(minutes=1)
        self.assertEqual(self.service.claim(), {})
        self.assertTrue((self.downloads / "FinanceHub" / leaf).exists())
        self.success(job)
        self.assertTrue((self.db.parent / "exports" / self.now.date().isoformat() / leaf).exists())

    def test_rotation_cleans_expired_download_once_new_job_replaces_its_lease(self):
        self.now = self.now.replace(hour=23, minute=59)
        expired = self.service.claim()
        staged = self.downloads / "FinanceHub" / self.place_file(expired)
        stamp = self.now.timestamp()
        os.utime(staged, (stamp, stamp))

        self.now += timedelta(hours=1)
        self.assertTrue(self.service.claim())
        self.assertFalse(staged.exists())

    def test_rotation_removes_interrupted_archive_copy_and_preserves_unowned_csv(self):
        job = self.service.claim()
        archive = self.db.parent / "exports" / job["end"]
        archive.mkdir(parents=True)
        temporary = archive / (job["id"] + ".abc123_z.csv.part")
        temporary.write_bytes(b"interrupted archive copy")
        foreign = archive / ("f" * 32 + ".csv")
        foreign.write_bytes(b"unrelated")
        self.finish(job, status="error")

        self.now += timedelta(days=1)
        self.assertTrue(self.service.claim())
        self.assertFalse(temporary.exists())
        self.assertEqual(foreign.read_bytes(), b"unrelated")

    def test_import_updates_existing_reviewed_series_and_finds_new_repeat(self):
        from finance_hub import connect, import_snapshot, set_decision, snapshot
        from ledger_sync import import_csv
        from test_finance_hub import ImportTests, write_csv

        fixture = ImportTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def payment(merchant, when, price):
            return dict(fixture.row, **{"Описание": merchant, "Дата операции": when + " 10:00:00",
                                       "Сумма операции": price, "Категория по-умолчанию": "Цифровые товары"})

        old = [payment("Сервис А", day, "-399") for day in ("02.10.2026", "02.11.2026")]
        other = [payment("Сервис Б", day, "-299") for day in ("02.10.2026", "02.11.2026")]
        write_csv(fixture.bank, old)
        with connect(self.db) as db:
            import_snapshot(db, fixture.bank, fixture.series)
            key = snapshot(db)["series"][0]["id"]
            set_decision(db, key, "rejected")
            write_csv(fixture.bank, [old[0], other[0]])
            import_csv(db, fixture.bank.read_bytes(), "2026-10-02", "2026-10-02")
            write_csv(fixture.bank, [old[1], other[1]])
            import_csv(db, fixture.bank.read_bytes(), "2026-11-02", "2026-11-02")

        for _ in range(2):
            job = self.service.claim()
            leaf = job["id"] + ".csv"
            write_csv(self.downloads / "FinanceHub" / leaf,
                      [payment("Сервис А", "02.12.2026", "-399"), payment("Сервис Б", "02.12.2026", "-299")])
            self.assertEqual(self.finish(job, status="downloaded", filename=leaf)["state"], "ok")
            with connect(self.db) as db:
                series = sorted(snapshot(db)["series"], key=lambda row: row["label"])
                self.assertEqual(len(series), 2)
                first, second = series
                self.assertEqual((first["id"], first["status"], len(first["operations"])), (key, "rejected", 3))
                self.assertEqual((second["status"], second["cadence"], len(second["operations"])),
                                 ("candidate", "месяц", 3))
            self.now += timedelta(hours=1)

    def test_failed_candidate_refresh_rolls_back_ledger_and_retains_csv_for_the_day(self):
        from finance_hub import snapshot
        from test_finance_hub import ImportTests, write_csv

        fixture = ImportTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        job = self.service.claim()
        leaf = job["id"] + ".csv"
        staged = self.downloads / "FinanceHub" / leaf
        write_csv(staged, [dict(fixture.row, **{"Дата операции": "03.12.2026 12:15:00"})])
        received = staged.read_bytes()
        with patch("sync_service.refresh_subscriptions", side_effect=sqlite3.OperationalError("test failure")):
            self.assertEqual(self.finish(job, status="downloaded", filename=leaf)["state"], "error")
        self.assertEqual((self.db.parent / "exports" / job["end"] / leaf).read_bytes(), received)
        self.assertFalse(staged.exists())
        with connect(self.db) as db:
            self.assertFalse(snapshot(db)["operations"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM export_receipt").fetchone()[0], 0)

    def test_merged_suggestion_does_not_overwrite_reviewed_series(self):
        from finance_hub import set_decision, snapshot
        from subscriptions import refresh_subscriptions

        with connect(self.db) as db:
            with db:
                db.executemany("INSERT INTO operation VALUES (?,?,?,?,?,?,?,?,?)",
                               [(i, f"2026-{month}-02T10:00:00", "Карта", "Сервис", "Цифровые товары",
                                 "RUB", -39900, "Ок", 1) for i, month in enumerate(("10", "11", "12"), 1)])
                db.executemany("INSERT INTO series VALUES (?,?,?,?,?)",
                               [(key, "Сервис", "На проверку", "месяц", "Импорт") for key in ("a", "b")])
                db.executemany("INSERT INTO link VALUES (?,?)", [("a", 1), ("b", 2)])
            set_decision(db, "a", "confirmed")
            set_decision(db, "b", "rejected")
            with db:
                refresh_subscriptions(db)
            result = {s["id"]: (s["status"], s["operations"]) for s in snapshot(db)["series"]}
            self.assertEqual(result.pop("a"), ("confirmed", [1]))
            self.assertEqual(result.pop("b"), ("rejected", [2]))
            self.assertEqual(list(result.values()), [("candidate", [3])])
