"""All authentication decisions and their side effects share a SQLite write transaction."""
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from cryptography.fernet import Fernet, InvalidToken

OWNER_ID = "finance-hub-owner"
DAY = 86400
TRUST = 30 * DAY
LOCK = 300
COOKIE = "__Host-finance"
HASH = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
PIN = re.compile(r"[0-9]{6}")
FIELDS = {"full": {"login", "password", "code", "pin"}, "code": {"code", "pin"}, "pin": {"pin"}}


class Denied(Exception):
    def __init__(self, status=401):
        self.status = status


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def required(row, now):
    if not row or now - row["used"] >= TRUST or now < max(row["used"], row["verified"]):
        return "full"
    if now - row["used"] >= 7 * DAY or now - row["verified"] >= TRUST:
        return "code"
    return "pin"


def matches(encoded, value):
    try:
        return HASH.verify(encoded, value)
    except VerificationError:
        return False


def counter(secret, code, now):
    if PIN.fullmatch(code):
        otp = pyotp.TOTP(secret)
        for step in (now // 30, now // 30 - 1, now // 30 + 1):
            if secrets.compare_digest(otp.at(step * 30), code):
                return step
    return -1


def valid_credentials(login, password):
    return (1 <= len(login) <= 96 and login.isprintable()
            and 14 <= len(password) <= 512 and password.isprintable())


def valid_form(mode, data):
    return (data.keys() == FIELDS[mode] and all(isinstance(v, str) and len(v) <= 512 for v in data.values())
            and PIN.fullmatch(data["pin"]) and (mode == "pin" or re.fullmatch(r"[0-9]{6}|[0-9a-f]{24}", data["code"]))
            and (mode != "full" or valid_credentials(data["login"], data["password"])))


class Owner:
    def __init__(self, path, key, pepper, clock=time.time, *, create=False):
        if len(key) != 32 or len(pepper) != 32 or key == pepper:
            raise ValueError("Independent 32-byte keys required")
        self.path = Path(path).resolve()
        self.clock = clock
        self.seal = Fernet(base64.urlsafe_b64encode(key))
        self.pepper = pepper
        if create:
            with closing(sqlite3.connect(self.path)) as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS owner (
                        id INTEGER PRIMARY KEY CHECK(id=1), login TEXT, password TEXT, pin TEXT,
                        secret BLOB, last_counter INTEGER, guard BLOB);
                    CREATE TABLE IF NOT EXISTS recovery (code TEXT PRIMARY KEY);
                    CREATE TABLE IF NOT EXISTS device (
                        id TEXT PRIMARY KEY, token TEXT UNIQUE, name TEXT, used INTEGER,
                        verified INTEGER, failures INTEGER DEFAULT 0);
                    CREATE TABLE IF NOT EXISTS window (
                        token TEXT PRIMARY KEY, device TEXT REFERENCES device(id) ON DELETE CASCADE,
                        expires REAL, asleep INTEGER DEFAULT 0);
                    CREATE TABLE IF NOT EXISTS limits (bucket TEXT PRIMARY KEY, failures INTEGER, retry REAL);
                """)
        with self.tx() as db:
            row = db.execute("SELECT * FROM owner").fetchone()
            if row:
                self.seal.decrypt(row["secret"])
                if not hmac.compare_digest(row["guard"], self.pin(OWNER_ID)):
                    raise ValueError("Invalid pepper")
            elif not create:
                raise ValueError("Owner required")

    @contextmanager
    def tx(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def pin(self, value):
        return hmac.digest(self.pepper, value.encode(), "sha256")

    def configured(self):
        with self.tx() as db:
            return bool(db.execute("SELECT 1 FROM owner").fetchone())

    def factor(self, db, row, code, now):
        if len(code) == 24:
            return bool(db.execute("DELETE FROM recovery WHERE code=?", (digest(code),)).rowcount)
        step = counter(self.seal.decrypt(row["secret"]).decode(), code, now)
        return bool(db.execute("UPDATE owner SET last_counter=? WHERE last_counter<?", (step, step)).rowcount)

    def verify(self, db, mode, data, now):
        row = db.execute("SELECT * FROM owner").fetchone()
        if not row or not valid_form(mode, data):
            return False
        if mode == "full":
            password = matches(row["password"], data["password"])
            if not password or not secrets.compare_digest(row["login"].encode(), data["login"].encode()):
                return False
        return matches(row["pin"], self.pin(data["pin"])) and (
            mode == "pin" or self.factor(db, row, data["code"], now))

    def enroll(self, login, password, pin, secret, code, old=None):
        if not valid_credentials(login, password) or not PIN.fullmatch(pin):
            raise Denied()
        codes = [secrets.token_hex(12) for _ in range(8)]
        with self.tx() as db:
            now = self.clock()
            step = counter(secret, code, now)
            if step < 0:
                raise Denied()
            if db.execute("SELECT 1 FROM owner").fetchone():
                if not old or not self.verify(db, "full", old, now):
                    raise Denied()
            elif old:
                raise Denied()
            for table in ("device", "recovery", "limits"):
                db.execute(f"DELETE FROM {table}")
            db.execute("INSERT OR REPLACE INTO owner VALUES (1,?,?,?,?,?,?)", (
                login, HASH.hash(password), HASH.hash(self.pin(pin)), self.seal.encrypt(secret.encode()),
                step, self.pin(OWNER_ID)))
            db.executemany("INSERT INTO recovery VALUES (?)", [(digest(c),) for c in codes])
        return codes

    def revoke_all(self):
        with self.tx() as db:
            db.execute("DELETE FROM device")

    def device(self, db, cookie):
        if TOKEN.fullmatch(cookie):
            return db.execute("SELECT * FROM device WHERE token=?", (digest(cookie),)).fetchone()

    def mode(self, cookie):
        with self.tx() as db:
            return required(self.device(db, cookie), self.clock())

    def unlock(self, cookie, data, address, name):
        with self.tx() as db:
            now = self.clock()
            db.execute("DELETE FROM device WHERE used<=? OR used>?", (now - TRUST, now))
            db.execute("DELETE FROM window WHERE expires<=?", (now,))
            db.execute("DELETE FROM limits WHERE retry<?", (now - 3600,))
            row = self.device(db, cookie)
            mode = required(row, now)
            buckets = ["account", "ip:" + digest(address)]
            if row:
                buckets.append("device:" + row["id"])
            for bucket in buckets:
                if db.execute("SELECT 1 FROM limits WHERE bucket=? AND retry>?", (bucket, now)).fetchone():
                    raise Denied(429)
            if not self.verify(db, mode, data, now):
                db.executemany("""INSERT INTO limits VALUES (?,1,?)
                    ON CONFLICT(bucket) DO UPDATE SET failures=failures+1,
                    retry=?+min(300,1<<min(failures,9))""", [(b, now + 1, now) for b in buckets])
                if row:
                    db.execute("UPDATE device SET failures=failures+1 WHERE id=?", (row["id"],))
                    db.execute("DELETE FROM device WHERE failures>=5")
                return None
            db.executemany("DELETE FROM limits WHERE bucket=?", [(b,) for b in buckets])
            if row:
                device = row["id"]
                verified = row["verified"] if mode == "pin" else now
                db.execute("UPDATE device SET used=?,verified=?,failures=0 WHERE id=?", (now, verified, device))
            else:
                cookie, device = secrets.token_urlsafe(32), secrets.token_hex(12)
                db.execute("INSERT INTO device VALUES (?,?,?,?,?,0)", (device, digest(cookie), name, now, now))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO window VALUES (?,?,?,0)", (digest(token), device, now + LOCK))
            return cookie, token

    def order_ticket(self, cookie, window, account, ticket, *, issue):
        """The stock planner owns expiry, revalidation and atomic consumption."""
        self.control(cookie, window, "check")
        prefix = ("finance-order:" + digest(cookie) + ":" + digest(window) + ":" + digest(account) + ":").encode()
        if issue:
            if not TOKEN.fullmatch(ticket):
                raise Denied(503)
            return self.seal.encrypt(prefix + ticket.encode()).decode()
        try:
            data = self.seal.decrypt(ticket.encode(), ttl=45)
        except InvalidToken:
            raise Denied(403) from None
        if not data.startswith(prefix):
            raise Denied(403)
        return data[len(prefix):].decode()

    def preferences(self, cookie, token, data):
        self.control(cookie, token, "check")
        prefix = ("finance-settings:" + digest(cookie) + ":").encode()
        if data.keys() == {"save"} and len(data["save"].encode()) <= 16000:
            return {"sealed": self.seal.encrypt(prefix + data["save"].encode()).decode()}
        if data.keys() == {"open"}:
            try:
                raw = self.seal.decrypt(data["open"].encode())
            except InvalidToken:
                raise Denied(400) from None
            if not raw.startswith(prefix):
                raise Denied(403)
            return {"settings": raw[len(prefix):].decode()}
        raise Denied(400)

    def control(self, cookie, token, action, target=""):
        with self.tx() as db:
            now = self.clock()
            row = self.device(db, cookie)
            # Logout only destroys the device named by this cookie. It must also work
            # after window expiry and after the original response was lost.
            if action == "logout":
                if row:
                    db.execute("DELETE FROM device WHERE id=?", (row["id"],))
                return {}
            if required(row, now) != "pin" or not TOKEN.fullmatch(token):
                raise Denied()
            device = row["id"]
            key = digest(token)
            window = db.execute("SELECT * FROM window WHERE token=? AND device=?", (key, device)).fetchone()
            if not window or now >= window["expires"] or now < window["expires"] - LOCK:
                raise Denied()
            if window["asleep"] and action not in {"resume", "lock"}:
                raise Denied()
            if action == "sleep":
                db.execute("UPDATE window SET asleep=1,expires=? WHERE token=?", (now + LOCK, key))
            elif action in {"resume", "active"}:
                db.execute("UPDATE window SET asleep=0,expires=? WHERE token=?", (now + LOCK, key))
                if action == "active":
                    db.execute("UPDATE device SET used=? WHERE id=?", (now, device))
            elif action == "lock":
                db.execute("DELETE FROM window WHERE token=?", (key,))
            elif action in {"devices", "revoke"}:
                if action == "revoke":
                    if target == "others":
                        db.execute("DELETE FROM device WHERE id<>?", (device,))
                    elif target != device and re.fullmatch("[0-9a-f]{24}", target):
                        db.execute("DELETE FROM device WHERE id=?", (target,))
                    else:
                        raise Denied(400)
                return {"devices": [dict(d, current=d["id"] == device) for d in db.execute(
                    "SELECT id,name,used FROM device WHERE used>? ORDER BY used DESC", (now - TRUST,))]}
            elif action not in {"check", "overview"}:
                raise Denied(404)
            return {}
