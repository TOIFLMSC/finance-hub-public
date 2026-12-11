import csv
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from finance_hub import Handler, connect, import_snapshot, main, set_decision, snapshot
from invest_client import InvestError


class HostedRuntimeTests(unittest.TestCase):
    def test_release_health_keeps_the_legacy_local_launcher_contract(self):
        handler = object.__new__(Handler)
        handler.headers = {"Host": "127.0.0.1:8765"}
        handler.server = SimpleNamespace(server_port=8765, release_revision="a" * 40)
        with patch.object(handler, "reply") as reply:
            handler.path = "/healthz"
            handler.do_GET()
            reply.assert_called_with(200, {"status": "ok", "revision": "a" * 40})
            handler.path = "/api/health"
            handler.do_GET()
            reply.assert_called_with(200, {"application": "finance-hub"})
            handler.headers["Host"] = "finance.example"
            handler.do_GET()
            reply.assert_called_with(403, {})

    def test_runtime_credential_rejects_multiline_and_oversize_secrets(self):
        from invest_credentials import load_runtime_token

        with tempfile.TemporaryDirectory() as folder:
            secret = Path(folder) / "token"
            secret.write_bytes(b"synthetic-token\n")
            self.assertEqual(load_runtime_token(secret), "synthetic-token")
            for content in (b"", b"synthetic\nother", b"x" * 8193, b"broken\xff"):
                with self.subTest(content_size=len(content)):
                    secret.write_bytes(content)
                    with self.assertRaises(InvestError):
                        load_runtime_token(secret)


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.bank = self.folder / "bank.csv"
        self.series = self.folder / "series.csv"
        self.db = self.folder / "ledger.sqlite3"
        self.row = {"Имя счёта": "Карта", "Дата операции": "05.11.2026 10:00:00",
                    "Описание": "Кино", "Статус": "Ок", "Сумма операции": "-399,00",
                    "Валюта операции": "RUB", "Категория по-умолчанию": "Кино",
                    "Ваша категория": "", "Учёт в аналитике": "Да"}
        self.candidate = {"Серия": "S001", "Основание проверки": "Выраженный повтор",
                          "Периодичность": "месяц", "Критерий выбора": "Пример",
                          "Номера записей CSV (от 1 без заголовка)": "1, 2",
                          "Наблюдений": "2", "Последняя сумма": "399,00",
                          "Списано по выбранным строкам": "798,00", "Валюта операции": "RUB"}
        write_csv(self.bank, [self.row, self.row, dict(self.row, Статус="Ошибка")])
        write_csv(self.series, [self.candidate])

    def test_decision_survives_reopen_and_reimport(self):
        with connect(self.db) as db:
            import_snapshot(db, self.bank, self.series)
            key = snapshot(db)["series"][0]["id"]
            set_decision(db, key, "confirmed")
        with connect(self.db) as db:
            import_snapshot(db, self.bank, self.series)
            result = snapshot(db)
            self.assertEqual(len(result["operations"]), 3)
            self.assertEqual(result["series"][0]["status"], "confirmed")
            self.assertEqual(len(result["series"][0]["operations"]), 2)

    def test_broken_reference_preserves_previous_snapshot(self):
        with connect(self.db) as db:
            import_snapshot(db, self.bank, self.series)
            before = snapshot(db)
            write_csv(self.series, [dict(self.candidate, **{"Номера записей CSV (от 1 без заголовка)": "1, 3"})])
            with self.assertRaises(ValueError):
                import_snapshot(db, self.bank, self.series)
            self.assertEqual(before, snapshot(db))

    def run_server(self, path):
        with (patch("sys.argv", ["finance_hub.py", "--database", str(path)]),
              patch("finance_hub.ThreadingHTTPServer") as server_factory, redirect_stdout(io.StringIO())):
            main()
        return server_factory.return_value

    def test_first_start_creates_empty_database_without_private_exports(self):
        path = self.folder / "new" / "ledger.sqlite3"
        server = self.run_server(path)
        server.serve_forever.assert_called_once()
        with connect(path) as db:
            self.assertEqual(snapshot(db), {"operations": [], "series": []})
        sync = server.sync.status()
        self.assertIsNone(sync["start"])
        self.assertIsNone(sync["end"])
        self.assertIsNone(sync["last_success"])

    def test_prepare_database_initializes_runtime_tables_without_starting_writers(self):
        argv = ["finance_hub.py", "--database", str(self.db), "--prepare-database"]
        with patch("sys.argv", argv), patch("finance_hub.ThreadingHTTPServer") as server_factory:
            main()
        server_factory.assert_not_called()
        with connect(self.db) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        self.assertTrue({"operation", "decision", "export_receipt", "invest_operation", "invest_reference"} <= tables)

    def test_explicit_bootstrap_preserves_a_populated_database(self):
        arguments = ["finance_hub.py", "--database", str(self.db), "--import-bank", str(self.bank),
                     "--import-candidates", str(self.series)]
        with patch("sys.argv", arguments):
            main()
        with connect(self.db) as db:
            set_decision(db, snapshot(db)["series"][0]["id"], "confirmed")
            before = snapshot(db)
        write_csv(self.bank, [dict(self.row, Описание="Другой продавец"), self.row])
        with (patch("sys.argv", arguments), redirect_stdout(io.StringIO()),
              patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit)):
            main()
        self.bank.unlink()
        self.series.unlink()
        self.run_server(self.db)
        with connect(self.db) as db:
            self.assertEqual(snapshot(db), before)

    def test_malformed_initial_csv_keeps_database_empty_and_allows_retry(self):
        bank = self.bank.read_bytes()
        series = self.series.read_bytes()

        def without_last_cell(data):
            header, *rows = data.splitlines()
            return b"\n".join([header, *(row.rsplit(b";", 1)[0] for row in rows)]) + b"\n"

        invalid_flag = bank.replace(";Да\r\n".encode(), b";?\r\n")
        self.assertNotEqual(bank, invalid_flag)
        malformed = {"bank row": (without_last_cell(bank), series),
                     "analytics flag": (invalid_flag, series),
                     "candidate row": (bank, without_last_cell(series))}
        with connect(self.db) as db:
            for case, (bank_blob, candidate_blob) in malformed.items():
                with self.subTest(case=case):
                    self.bank.write_bytes(bank_blob)
                    self.series.write_bytes(candidate_blob)
                    with self.assertRaises(ValueError):
                        import_snapshot(db, self.bank, self.series, require_empty=True)
                    self.assertEqual(snapshot(db), {"operations": [], "series": []})
            self.bank.write_bytes(bank)
            self.series.write_bytes(series)
            import_snapshot(db, self.bank, self.series, require_empty=True)
            self.assertEqual(len(snapshot(db)["operations"]), 3)

    def test_real_reimport_keeps_decision_when_bank_rows_are_reordered(self):
        with connect(self.db) as db:
            import_snapshot(db, self.bank, self.series)
            set_decision(db, snapshot(db)["series"][0]["id"], "review")
            write_csv(self.bank, [dict(self.row, Статус="Ошибка"), self.row, self.row])
            write_csv(self.series, [dict(self.candidate, **{"Номера записей CSV (от 1 без заголовка)": "2, 3"})])
            import_snapshot(db, self.bank, self.series)
            self.assertEqual(snapshot(db)["series"][0]["status"], "review")

    def test_empty_candidate_file_leaves_verified_batch_untouched(self):
        with connect(self.db) as db:
            import_snapshot(db, self.bank, self.series)
            before = snapshot(db)
            self.series.write_text("", encoding="utf-8")
            with self.assertRaises(ValueError):
                import_snapshot(db, self.bank, self.series)
            self.assertEqual(before, snapshot(db))
