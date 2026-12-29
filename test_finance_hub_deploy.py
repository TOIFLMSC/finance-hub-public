import importlib.util
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from finance_hub import connect

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("finance_hub_adapter", ROOT / "deploy/finance-hub/adapter.py")


class FinanceHubDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.adapter = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(self.adapter)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.live = self.root / "live"
        self.snapshot = self.root / "snapshot"
        self.live.mkdir()
        self.snapshot.mkdir()
        self.database = self.live / self.adapter.DB

    def test_sqlite_snapshot_includes_wal_and_can_restore_an_earlier_version(self):
        with connect(self.database) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO decision VALUES ('control', 'confirmed')")
            writer.commit()
            self.adapter.take_snapshot(self.live, self.snapshot)
            self.adapter.verify(self.snapshot)
            writer.execute("UPDATE decision SET status='dismissed'")
            writer.commit()
        for _ in range(2):
            self.adapter.apply(self.snapshot, self.live)
        with connect(self.database) as db:
            self.assertEqual(db.execute("SELECT status FROM decision").fetchone()[0], "confirmed")

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_apply_keeps_existing_database_identity_and_mode(self):
        with connect(self.database):
            pass
        self.database.chmod(0o640)
        before = self.database.stat()
        self.adapter.take_snapshot(self.live, self.snapshot)
        self.adapter.apply(self.snapshot, self.live)
        after = self.database.stat()
        self.assertEqual((after.st_dev, after.st_ino, after.st_uid, after.st_gid),
                         (before.st_dev, before.st_ino, before.st_uid, before.st_gid))
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o640)

    def test_first_snapshot_is_explicit_and_migrates_with_the_application(self):
        self.adapter.take_snapshot(self.live, self.snapshot)
        self.adapter.verify(self.snapshot)
        with patch.object(self.adapter, "runtime", return_value=Path(sys.executable)):
            self.adapter.migrate(ROOT, self.snapshot)
            self.adapter.migrate(ROOT, self.snapshot)
        with closing(sqlite3.connect(self.snapshot / self.adapter.DB)) as db:
            self.assertIsNotNone(db.execute("SELECT name FROM sqlite_schema WHERE name='invest_snapshot'").fetchone())
        self.assertFalse((self.snapshot / self.adapter.EMPTY).exists())
        self.adapter.verify(self.snapshot)

    def test_invalid_or_quarantined_input_is_not_applied_to_live_data(self):
        with connect(self.database) as db, db:
            db.execute("INSERT INTO decision VALUES ('control', 'confirmed')")
        archived = self.snapshot / self.adapter.DB
        archived.write_bytes(b"not sqlite")
        with self.assertRaises((ValueError, sqlite3.Error)):
            self.adapter.apply(self.snapshot, self.live)
        archived.unlink()
        self.adapter.take_snapshot(self.live, self.snapshot)
        (self.snapshot / ".restore-quarantine").touch()
        self.adapter.verify(self.snapshot)
        with self.assertRaises(ValueError):
            self.adapter.apply(self.snapshot, self.live)
        with connect(self.database) as db:
            self.assertEqual(db.execute("SELECT status FROM decision").fetchone()[0], "confirmed")

    def test_retry_after_rollback_of_a_first_install_still_accepts_an_empty_snapshot(self):
        self.adapter.take_snapshot(self.live, self.snapshot)
        candidate = self.root / "candidate"
        candidate.mkdir()
        with connect(candidate / self.adapter.DB):
            pass
        self.adapter.apply(candidate, self.live)
        self.adapter.apply(self.snapshot, self.live)
        retry = self.root / "retry"
        retry.mkdir()
        self.adapter.take_snapshot(self.live, retry)
        self.assertEqual(self.adapter.verify(retry), {})
        self.adapter.apply(candidate, self.live)
        self.assertFalse((self.live / self.adapter.EMPTY).exists())

    def test_bundle_includes_runtime_and_every_static_file_only(self):
        from finance_hub import STATIC

        release = self.root / "release"
        subprocess.run([sys.executable, ROOT / "deploy/finance-hub/package_release.py", release], check=True)
        self.assertTrue(all((release / filename).is_file() for filename, _ in STATIC.values()))
        self.assertTrue((release / "invest_history.py").is_file())
        self.assertEqual({path.name for path in (release / "toinex").iterdir()},
                         {"__init__.py", "auth.py", "cli.py", "overview.py", "portal.py", "steps.py",
                          "access.js", "access.css", "index.html", "workspace.py", "workspace.js", "owner_socket.py"})
        self.assertFalse((release / "test_finance_hub.py").exists())
