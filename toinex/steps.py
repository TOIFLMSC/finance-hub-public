"""Single-use login steps. No credentials or unfinished sessions in persistent storage."""
import re
import secrets
import threading
from dataclasses import dataclass

from .auth import (
    LOCK,
    PIN,
    TOKEN,
    TRUST,
    Denied,
    digest,
    matches,
    required,
    valid_credentials,
)

TTL = 180
MAX_PENDING = 32
MAX_PER_IP = 4
MAX_FAILURES = 5
FIELDS = {"full": {"login", "password"}, "code": {"code"}, "pin": {"pin"}}


@dataclass
class Pending:
    binding: tuple
    initial: str
    mode: str
    started: float
    ticket: str = ""
    confirmed: float | None = None
    failures: int = 0

    def respond(self):
        ticket = secrets.token_urlsafe(32)
        self.ticket = digest(ticket)
        return {"mode": self.mode, "step": ticket}


class Steps:
    def __init__(self, owner):
        self.owner = owner
        self.pending = {}
        self.lock = threading.Lock()

    def context(self, db, cookie, address, now):
        row = self.owner.device(db, cookie)
        profile = db.execute("SELECT * FROM owner").fetchone()
        if not profile:
            raise Denied()
        # The salted hash changes on every enrollment, including a same-password rotation.
        binding = (digest(cookie), address, row["id"] if row else None, digest(profile["password"]))
        return row, profile, binding, required(row, now)

    def start(self, flow, cookie, address):
        if not re.fullmatch("[0-9a-f]{64}", flow):
            raise Denied(400)
        with self.lock, self.owner.tx() as db:
            now = self.owner.clock()
            self.pending = {k: p for k, p in self.pending.items() if 0 <= now - p.started < TTL}
            key = digest(flow)
            _, _, binding, mode = self.context(db, cookie, address, now)
            self.reserve(key, binding, mode)
            pending = Pending(binding, mode, mode, now)
            self.pending[key] = pending
            return pending.respond()

    def reserve(self, key, binding, mode):
        address = binding[1]
        others = {k: p for k, p in self.pending.items() if k != key}
        local = {k: p for k, p in others.items() if p.binding[1] == address}
        if len(local) >= MAX_PER_IP:
            candidates = local
        elif len(others) >= MAX_PENDING:
            candidates = others
        else:
            return
        # A reload can replace an unused attempt of the same device.
        for old, pending in candidates.items():
            if pending.binding == binding and pending.mode == pending.initial:
                del self.pending[old]
                return
        # Never evict a confirmed step or another trusted device.
        for old, pending in candidates.items():
            if pending.mode == "full" and (mode != "full" or pending.binding[1] == address):
                del self.pending[old]
                return
        raise Denied(429)

    def access(self, flow, ticket, cookie, address, data=None, name=""):
        if not re.fullmatch("[0-9a-f]{64}", flow) or not TOKEN.fullmatch(ticket):
            raise Denied(409)
        with self.lock, self.owner.tx() as db:
            key = digest(flow)
            pending = self.pending.get(key)
            if not pending or not secrets.compare_digest(pending.ticket, digest(ticket)):
                raise Denied(409)
            now = self.owner.clock()
            row, profile, binding, initial = self.context(db, cookie, address, now)
            if (pending.binding != binding or pending.initial != initial
                    or not 0 <= now - pending.started < TTL):
                del self.pending[key]
                raise Denied(409)
            if data is None:
                return 200, {"mode": pending.mode}, None
            if data.keys() != FIELDS[pending.mode]:
                raise Denied(400)
            # Consume before verification. A failed commit cannot resurrect a ticket.
            del self.pending[key]
            result = self.advance(db, pending, row, profile, cookie, address, data, name, now)
            if pending.ticket:
                self.pending[key] = pending
            return result

    def logout(self, cookie, token):
        with self.lock:
            result = self.owner.control(cookie, token, "logout")
            if TOKEN.fullmatch(cookie):
                self.pending = {k: p for k, p in self.pending.items() if p.binding[0] != digest(cookie)}
            return result

    def advance(self, db, pending, row, profile, cookie, address, data, name, now):
        buckets = ["account", "ip:" + digest(address)]
        if row:
            buckets.append("device:" + row["id"])
        db.execute("DELETE FROM limits WHERE retry<?", (now - 3600,))
        for bucket in buckets:
            if db.execute("SELECT 1 FROM limits WHERE bucket=? AND retry>?", (bucket, now)).fetchone():
                return 429, {}, None
        pending.ticket = ""
        if not self.verify(db, profile, pending.mode, data, now):
            db.executemany("""INSERT INTO limits VALUES (?,1,?)
                ON CONFLICT(bucket) DO UPDATE SET failures=failures+1,
                retry=?+min(300,1<<min(failures,9))""", [(b, now + 1, now) for b in buckets])
            pending.failures += 1
            if row:
                db.execute("UPDATE device SET failures=failures+1 WHERE id=?", (row["id"],))
                if row["failures"] + 1 >= MAX_FAILURES:
                    db.execute("DELETE FROM device WHERE id=?", (row["id"],))
                    return 409, {}, None
            if pending.failures >= MAX_FAILURES:
                return 409, {}, None
            return 401, pending.respond(), None
        if pending.mode == "full":
            pending.mode = "code"
        elif pending.mode == "code":
            pending.mode = "pin"
            pending.confirmed = now
        else:
            db.executemany("DELETE FROM limits WHERE bucket=?", [(b,) for b in buckets])
            return self.finish(db, row, cookie, name, now, pending.confirmed)
        return 200, pending.respond(), None

    def verify(self, db, profile, mode, data, now):
        if mode == "full":
            return (valid_credentials(data["login"], data["password"])
                    and matches(profile["password"], data["password"])
                    and secrets.compare_digest(profile["login"].encode(), data["login"].encode()))
        if mode == "code":
            return bool(re.fullmatch("[0-9]{6}|[0-9a-f]{24}", data["code"])
                        and self.owner.factor(db, profile, data["code"], now))
        return bool(PIN.fullmatch(data["pin"]) and matches(profile["pin"], self.owner.pin(data["pin"])))

    def finish(self, db, row, cookie, name, now, confirmed):
        db.execute("DELETE FROM window WHERE expires<=?", (now,))
        db.execute("DELETE FROM device WHERE used<=? OR used>?", (now - TRUST, now))
        if row and required(row, now) != "full":
            device = row["id"]
            verified = confirmed if confirmed is not None else row["verified"]
            db.execute("UPDATE device SET used=?,verified=?,failures=0 WHERE id=?", (now, verified, device))
        else:
            cookie, device = secrets.token_urlsafe(32), secrets.token_hex(12)
            db.execute("INSERT INTO device VALUES (?,?,?,?,?,0)", (device, digest(cookie), name, now, confirmed))
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO window VALUES (?,?,?,0)", (digest(token), device, now + LOCK))
        return 200, {"window": token}, cookie
