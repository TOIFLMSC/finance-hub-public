"""Local spending-export scheduler. Chrome polls while Finance Hub is running."""
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ledger_sync import import_csv
from spending import record_spending_receipt
from subscription_ai import enqueue_pending
from subscriptions import refresh_subscriptions

MOSCOW = timezone(timedelta(hours=3))
HOUR = 3600
LEASE = 10 * 60
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
JOB_CSV = re.compile(r"([0-9a-f]{32})\.csv")
ARCHIVE_CSV = re.compile(r"([0-9a-f]{32})(?:\.csv|\.[a-z0-9_]+\.csv\.part)")
LEGACY_CSV = re.compile(r"([0-9a-f]{64})\.csv")
LOG = logging.getLogger(__name__)
EXPORT_STAGES = {
    "open": "Фоновая вкладка не готова",
    "redirect": "Банк перенаправил вкладку с экрана операций",
    "no_export": "На странице операций не появилась кнопка экспорта",
    "products": "Не подтверждён выбор всех продуктов",
    "date_control": "Не появился выбор периода",
    "calendar": "Не открылся календарь",
    "start_date": "Календарь не подтвердил начальную дату",
    "end_date": "Календарь не подтвердил конечную дату",
    "endpoints": "Выбранные даты не совпали с заданием",
    "dates_apply": "Календарь не готов применить выбранные даты",
    "range_label": "Не подтверждён применённый период",
    "csv_menu": "В меню экспорта не появился CSV",
    "download": "Chrome не подтвердил загрузку файла CSV",
}


def downloads_folder():
    """Locate the current Windows user's Downloads folder, including redirection."""
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                value, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                return Path(os.path.expandvars(value))
        except OSError:
            pass
    return Path.home() / "Downloads"


def iso_time(timestamp):
    return None if timestamp is None else datetime.fromtimestamp(timestamp, MOSCOW).isoformat()


class SyncService:
    def __init__(self, database, *, downloads=None, clock=None, subscription_ai=False):
        self.database = Path(database)
        self.downloads = Path(downloads) if downloads is not None else downloads_folder()
        self.clock = clock or (lambda: datetime.now(MOSCOW))
        self.subscription_ai = subscription_ai
        now = self._now()
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS export_sync (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), state TEXT NOT NULL,
                next_check INTEGER NOT NULL, last_check INTEGER, bridge_seen INTEGER,
                active_id TEXT, job_start TEXT, job_end TEXT, last_id TEXT,
                last_success INTEGER, start TEXT, end TEXT, audit TEXT,
                counts TEXT, problem TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS export_receipt (
                job TEXT PRIMARY KEY, received INTEGER NOT NULL, start TEXT NOT NULL,
                end TEXT NOT NULL, digest TEXT NOT NULL, counts TEXT NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS export_pending (job TEXT PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO export_sync(singleton,state,next_check) VALUES(1,'waiting',?)", (now,))
            row = self._row(db)
            # Retain ownership of an in-flight export when upgrading the database.
            db.execute("""INSERT OR IGNORE INTO export_pending
                          SELECT active_id FROM export_sync WHERE active_id IS NOT NULL""")
            db.execute("""INSERT OR IGNORE INTO export_pending
                          SELECT last_id FROM export_sync WHERE state='error' AND last_id IS NOT NULL""")
            # A previous browser request may still deliver this exact export.
            # Preserve the entire lease, including the last bridge heartbeat.
            if not row["active_id"]:
                db.execute("UPDATE export_sync SET state='waiting',next_check=?,problem=NULL,bridge_seen=NULL", (now,))

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def _now(self):
        return int(self.clock().timestamp())

    @staticmethod
    def _row(db):
        return db.execute("SELECT * FROM export_sync WHERE singleton=1").fetchone()

    def _expire(self, db, now):
        # Release the lease for scheduling, but keep its ID and requested dates
        # so a completed download can still arrive until claim() replaces it.
        db.execute("""UPDATE export_sync SET state='unavailable',
                      problem='Chrome не подтвердил завершение выгрузки'
                      WHERE state='working' AND last_check<=?""", (now - LEASE,))

    @staticmethod
    def _status(row):
        return {**{key: row[key] for key in ("state", "start", "end", "problem")},
                **{key: iso_time(row[key]) for key in ("last_check", "last_success", "next_check", "bridge_seen")},
                "counts": json.loads(row["counts"]) if row["counts"] else None}

    def read_status(self, db):
        """Read-only projection of a stale lease without advancing the actual queue."""
        row = dict(self._row(db))
        if row["state"] == "working" and row["last_check"] <= self._now() - LEASE:
            row.update(state="unavailable", problem="Chrome не подтвердил завершение выгрузки")
        return self._status(row)

    def status(self):
        with self._db() as db:
            self._expire(db, self._now())
            return self._status(self._row(db))

    def request_now(self):
        now = self._now()
        with self._db() as db:
            self._expire(db, now)
            db.execute("""UPDATE export_sync SET state='waiting',next_check=?,problem=NULL
                          WHERE state!='working'""", (now,))
            return self._status(self._row(db))

    def claim(self):
        with self._db() as db:
            now = self._now()
            self._expire(db, now)
            db.execute("UPDATE export_sync SET bridge_seen=?", (now,))
            row = self._row(db)
            if row["state"] == "working" or row["next_check"] > now:
                return {}
            today = datetime.fromtimestamp(now, MOSCOW).date()
            start = today - timedelta(days=6)
            if row["end"]:
                start = min(start, date.fromisoformat(row["end"]) - timedelta(days=1))
            if row["audit"] and today - date.fromisoformat(row["audit"]) >= timedelta(days=7):
                start = min(start, today - timedelta(days=29))
            job = {"id": uuid.uuid4().hex, "start": start.isoformat(), "end": today.isoformat()}
            db.execute("INSERT INTO export_pending VALUES (?)", (job["id"],))
            db.execute("""UPDATE export_sync SET active_id=?,job_start=?,job_end=?,state='working',
                          last_check=?,next_check=?,problem=NULL""",
                       (job["id"], job["start"], job["end"], now, now + HOUR))
            self._rotate_exports(db, today, job["id"])
            return job

    def _download_path(self, row, filename):
        expected = row["active_id"] + ".csv"
        if filename != expected:
            raise ValueError("Неверное имя выгрузки")
        root = self.downloads.resolve(strict=True)
        # The extension names the download *before* Chrome writes it. No
        # filesystem location comes from the HTTP request.
        target = root / "FinanceHub" / expected
        if target.resolve(strict=True) != target or not target.is_file():
            raise ValueError("Некорректный путь выгрузки")

        return target

    @staticmethod
    def _read_download(target):
        with target.open("rb") as f:
            initial = os.fstat(f.fileno())
            if not 0 < initial.st_size <= MAX_DOWNLOAD_BYTES:
                raise ValueError("Некорректный размер выгрузки")
            data = f.read(MAX_DOWNLOAD_BYTES + 1)
            final = os.fstat(f.fileno())
            if len(data) != initial.st_size or final.st_mtime_ns != initial.st_mtime_ns:
                raise ValueError("Файл выгрузки ещё записывается")
        return data

    @property
    def _exports(self):
        return self.database.parent.resolve() / "exports"

    def _archive(self, blob, job, day):
        folder = self._exports / day.isoformat()
        if folder.resolve() != folder:
            raise ValueError("Некорректный путь архива выгрузок")
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / (job + ".csv")
        if final.exists():
            if final.resolve() != final or final.read_bytes() != blob:
                raise ValueError("Содержимое архивной копии изменилось")
            return
        with tempfile.NamedTemporaryFile(dir=folder, prefix=job + ".", suffix=".csv.part", delete=False) as temp:
            path = Path(temp.name)
            try:
                temp.write(blob)
                temp.flush()
                os.fsync(temp.fileno())
            except BaseException:
                temp.close()
                path.unlink(missing_ok=True)
                raise
        try:
            os.replace(path, final)
        finally:
            path.unlink(missing_ok=True)

    def _remove_download(self, leaf):
        self._unlink_export(self.downloads.resolve() / "FinanceHub" / leaf)

    @staticmethod
    def _owns_export(db, job):
        return db.execute("""SELECT job FROM export_pending WHERE job=?
                             UNION ALL SELECT job FROM export_receipt WHERE job=? LIMIT 1""",
                          (job, job)).fetchone() is not None

    @staticmethod
    def _unlink_export(path, *, before=None):
        try:
            if path.resolve() == path and path.is_file() and (before is None or path.stat().st_mtime < before):
                path.unlink(missing_ok=True)
        except (OSError, RuntimeError):
            LOG.warning("Не удалось удалить служебный файл выгрузки Finance Hub", exc_info=True)

    def _rotate_exports(self, db, today, active):
        cutoff = int(datetime.combine(today, datetime.min.time(), MOSCOW).timestamp())
        try:
            downloads = self.downloads.resolve() / "FinanceHub"
            if downloads.resolve() == downloads and downloads.is_dir():
                for path in downloads.iterdir():
                    match = JOB_CSV.fullmatch(path.name)
                    if match and match[1] != active and self._owns_export(db, match[1]):
                        self._unlink_export(path, before=cutoff)
        except (OSError, RuntimeError):
            LOG.warning("Не удалось проверить временные загрузки Finance Hub", exc_info=True)

        root = self._exports
        try:
            if root.resolve() != root or not root.is_dir():
                return
            for folder in root.iterdir():
                legacy = LEGACY_CSV.fullmatch(folder.name)
                if legacy:
                    received, = db.execute("SELECT max(received) FROM export_receipt WHERE digest=?",
                                           (legacy[1],)).fetchone()
                    if received is not None and received < cutoff:
                        self._unlink_export(folder)
                    continue
                try:
                    day = date.fromisoformat(folder.name)
                except ValueError:
                    continue
                if day.isoformat() != folder.name or day >= today or not folder.is_dir() or folder.resolve() != folder:
                    continue
                managed = False
                for path in folder.iterdir():
                    match = ARCHIVE_CSV.fullmatch(path.name)
                    if match and match[1] != active and self._owns_export(db, match[1]):
                        managed = True
                        self._unlink_export(path)
                if managed and not any(folder.iterdir()):
                    folder.rmdir()
        except (OSError, RuntimeError):
            LOG.warning("Не удалось полностью очистить папку выгрузок Finance Hub", exc_info=True)

    def finish(self, result, *, uploaded=None):
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            raise ValueError("Неверный ответ Chrome")  # noqa: TRY004 - keep the receipt validation contract
        outcome = result.get("status")
        if outcome not in ("downloaded", "login", "unavailable", "error"):
            raise ValueError("Неизвестный результат проверки")
        if uploaded is not None and (outcome != "downloaded" or not 0 < len(uploaded) <= MAX_DOWNLOAD_BYTES):
            raise ValueError("Некорректный размер выгрузки")
        upload_digest = hashlib.sha256(uploaded).hexdigest() if uploaded is not None else None
        archived = None
        with self._db() as db:
            now = self._now()
            self._expire(db, now)
            row = self._row(db)
            if upload_digest is not None:
                committed = db.execute("SELECT digest FROM export_receipt WHERE job=?", (result["id"],)).fetchone()
                if committed:
                    if committed["digest"] != upload_digest:
                        raise ValueError("Содержимое полученной выгрузки изменилось")
                    return self._status(row) | {"uploadReceived": True}
            if row["last_id"] == result["id"]:
                return self._status(row)
            if row["active_id"] != result["id"] or (row["state"] != "working" and outcome != "downloaded"):
                raise ValueError("Проверка уже завершилась или устарела")
            problem = {"error": "Chrome не смог получить файл выгрузки",
                       "unavailable": "Кабинет банка недоступен", "login": "Требуется вход в Т‑Банк"}.get(outcome)
            if outcome in ("unavailable", "error") and isinstance(result.get("stage"), str):
                problem = EXPORT_STAGES.get(result["stage"], problem)
            if outcome == "downloaded":
                db.execute("SAVEPOINT imported_export")
                try:
                    if uploaded is None:
                        target = self._download_path(row, result.get("filename"))
                        blob = self._read_download(target)
                    else:
                        blob = uploaded
                    self._archive(blob, row["active_id"], datetime.fromtimestamp(now, MOSCOW).date())
                    if uploaded is None:
                        archived = target.name
                    counts = import_csv(db, blob, row["job_start"], row["job_end"])
                    refresh_subscriptions(db)
                    if self.subscription_ai:
                        enqueue_pending(db, now)
                    digest = upload_digest or hashlib.sha256(blob).hexdigest()
                    first = date.fromisoformat(row["job_start"])
                    last = date.fromisoformat(row["job_end"])
                    audit = last.isoformat() if not row["audit"] or (last - first).days >= 29 else row["audit"]
                    db.execute("INSERT INTO export_receipt VALUES (?,?,?,?,?,?)",
                               (result["id"], now, row["job_start"], row["job_end"], digest, json.dumps(counts)))
                    record_spending_receipt(db, result["id"], row["job_start"], row["job_end"], row["last_check"])
                    db.execute("""UPDATE export_sync SET last_success=?,start=?,end=?,audit=?,counts=?""",
                               (now, row["job_start"], row["job_end"], audit, json.dumps(counts)))
                    outcome = "ok"
                except (ValueError, OSError, sqlite3.Error, ArithmeticError) as exc:
                    db.execute("ROLLBACK TO imported_export")
                    if upload_digest is not None and isinstance(exc, (OSError, sqlite3.Error)):
                        raise
                    outcome = "error"
                    problem = str(exc) if isinstance(exc, ValueError) else "Не удалось прочитать или сохранить выгрузку"
                finally:
                    db.execute("RELEASE imported_export")
            db.execute("""UPDATE export_sync SET state=?,problem=?,active_id=NULL,last_id=?,bridge_seen=?""",
                       (outcome, problem, result["id"], now))
            if outcome in ("ok", "login"):
                db.execute("DELETE FROM export_pending WHERE job=?", (result["id"],))
            status = self._status(self._row(db))
        if archived:
            try:
                self._remove_download(archived)
            except (OSError, RuntimeError):
                LOG.warning("Не удалось убрать временную загрузку Finance Hub", exc_info=True)
        if upload_digest is not None and outcome == "ok":
            return status | {"uploadReceived": True}
        return status
