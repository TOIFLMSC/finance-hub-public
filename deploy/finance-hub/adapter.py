"""Finance Hub adapter for the Ubuntu Pull CD controller."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

DB = "finance-hub.sqlite3"
EMPTY = ".empty-instance"
REQUIRED_TABLES = {"batch", "operation", "series", "decision"}
PRESERVED_TABLES = ("operation", "decision", "invest_operation", "export_receipt")


def readonly(path):
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=10)


def copy_database(source, destination):
    if source.is_symlink() or destination.is_symlink():
        raise ValueError("unexpected SQLite symlink")
    with closing(readonly(source)) as original, closing(sqlite3.connect(destination, timeout=10)) as target:
        original.backup(target)


def take_snapshot(data, destination):
    source = data / DB
    if source.exists() or source.is_symlink():
        copy_database(source, destination / DB)
        if (data / EMPTY).is_file():
            (destination / EMPTY).touch()
    else:
        with closing(sqlite3.connect(destination / DB)) as db:
            db.execute("PRAGMA user_version=0")
        (destination / EMPTY).touch()


def verify(folder):
    path = folder / DB
    if path.is_symlink():
        raise ValueError("unexpected SQLite symlink")
    with closing(readonly(path)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("invalid Finance Hub database")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if (folder / EMPTY).is_file() and not tables:
            return {}
        if not REQUIRED_TABLES <= tables:
            raise ValueError("missing Finance Hub tables")
        return {name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                for name in PRESERVED_TABLES if name in tables}


def runtime(release):
    return release / "runtime/bin/python"


def stage(release):
    for required in ("finance_hub.py", "requirements.txt", "web/index.html", "install-inputs"):
        if not (release / required).exists():
            raise ValueError("incomplete Finance Hub release")
    for source in release.glob("*.py"):
        compile(source.read_bytes(), str(source), "exec")
    subprocess.run([sys.executable, "-m", "venv", release / "runtime"], check=True)
    subprocess.run([runtime(release), "-m", "pip", "install", "--no-index", "--only-binary=:all:",
                    "--find-links", release / "install-inputs", "-r", release / "requirements.txt"], check=True)


def migrate(release, candidate):
    before = verify(candidate)
    subprocess.run([runtime(release), "-B", release / "finance_hub.py", "--database", candidate / DB,
                    "--prepare-database"], check=True)
    after = verify(candidate)
    if any(after.get(name) != count for name, count in before.items()):
        raise ValueError("migration changed existing Finance Hub record counts")
    (candidate / EMPTY).unlink(missing_ok=True)


def apply(source, data):
    if any((folder / ".restore-quarantine").exists() for folder in (source, data)):
        raise ValueError("quarantined data")
    empty = not verify(source)
    if empty:
        (data / EMPTY).touch()
    target = data / DB
    # SQLite backs up in place. chmod on an existing file would rewrite its ACL mask
    # and can fail when the application owns the file and the controller uses its group.
    try:
        with target.open("xb"):
            target.chmod(0o660)
    except FileExistsError:
        pass
    copy_database(source / DB, target)
    if not empty:
        (data / EMPTY).unlink(missing_ok=True)


def start(release, data):
    if (data / ".restore-quarantine").exists():
        raise ValueError("quarantined data")
    url = urlsplit(os.environ["PULL_CD_HEALTH_URL"])
    downloads = data / "downloads"
    downloads.mkdir(exist_ok=True)
    python = runtime(release)
    args = [python, "-B", "-u", release / "finance_hub.py", "--database", data / DB,
            "--port", str(url.port), "--downloads", downloads, "--bridge-upload"]
    if ca_file := os.environ.get("FINANCE_HUB_CA_PATH"):
        args.extend(("--invest-ca-file", ca_file))
    os.execv(python, args)


def main():
    command, *args = sys.argv[1:]
    paths = [Path(path) for path in args]
    if command == "verify":
        verify(*paths)
    elif command == "stage":
        stage(*paths)
    elif command == "migrate":
        migrate(*paths)
    elif command == "snapshot":
        take_snapshot(Path(os.environ["PULL_CD_DATA"]), *paths)
    elif command == "apply":
        apply(*paths, Path(os.environ["PULL_CD_DATA"]))
    elif command == "start":
        start(*paths, Path(os.environ["PULL_CD_DATA"]))
    elif command != "can-stop" or paths:
        raise ValueError("unknown Finance Hub adapter command")
    # All database writers belong to the app unit, which the controller stops first.


if __name__ == "__main__":
    main()
