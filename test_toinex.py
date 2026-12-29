import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import pyotp

from toinex.auth import COOKIE, DAY, LOCK, TRUST, Denied, digest
from toinex.cli import load, setup
from toinex.overview import overview
from toinex.portal import Portal, main
from toinex.steps import MAX_PER_IP, TTL, Steps

NOW = int(datetime.fromisoformat("2026-06-12T12:00:00+03:00").timestamp())
HOST = "finance.example.com"
PROXY = {"Host": HOST, "X-Forwarded-Proto": "https", "X-Forwarded-Host": HOST, "X-Forwarded-For": "192.0.2.1"}
LOGIN = {"login": "example", "password": "synthetic password", "pin": "123456"}
PIN = {"pin": LOGIN["pin"]}


def fixture(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE operation(id,occurred,account,merchant,category,currency,cents,status,in_analytics);
            CREATE TABLE spending_bank_evidence(operation,posted,kind,original,custom);
            CREATE TABLE spending_operation_edit(operation,category,refund_of);
            CREATE TABLE export_receipt(received);
            CREATE TABLE series(id,label);
            CREATE TABLE decision(id,status);
            CREATE TABLE subscription_review(series,kind,cancel_date,edited_at);
            CREATE TABLE invest_snapshot(slot,payload);
            INSERT INTO operation VALUES
              (1,'2026-06-01','hidden','secret','a','RUB',-12300,'Ок',1),
              (2,'2026-06-03','hidden','secret','a','RUB',300,'Ок',1),
              (3,'2026-06-04','hidden','secret','a','RUB',-1800,'Ок',1);
            INSERT INTO spending_bank_evidence VALUES
              (1,'2026-06-02','purchase',NULL,NULL),(2,'2026-06-03','refund',NULL,NULL),
              (3,'2026-06-04','transfer',NULL,NULL);
            INSERT INTO spending_operation_edit VALUES (2,NULL,1);
            INSERT INTO series VALUES ('a','secret'),('b','hidden'),('c','ignored');
            INSERT INTO decision VALUES ('a','confirmed'),('b','confirmed'),('c','review');
            INSERT INTO subscription_review VALUES ('a','subscription',NULL,'2026-06-11T23:00:00Z'),
                ('b','subscription','2026-06-01',NULL);
            INSERT INTO invest_snapshot VALUES ('latest','{}'),('complete',
                '{"total":{"currency":"RUB","value":"14200.99"},"asOf":"2026-06-11T23:00:00Z","account":"hidden"}');
        """)


class OwnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = NOW
        self.owner = load(self.root, create=True)
        self.owner.clock = lambda: self.now
        self.otp = pyotp.TOTP(pyotp.random_base32())
        self.codes = self.owner.enroll(*LOGIN.values(), self.otp.secret, self.otp.at(self.now))
        self.now += 30

    def unlock(self, data, cookie="", ip="127.0.0.1"):
        return self.owner.unlock(cookie, data, ip, "Linux")

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_private_files_with_default_umask(self):
        directory = self.root / "fresh"
        directory.mkdir(mode=0o700)
        previous = os.umask(0o022)
        try:
            load(directory, create=True)
        finally:
            os.umask(previous)
        for filename in ("totp.key", "pin.key", "owner.sqlite3"):
            self.assertEqual((directory / filename).stat().st_mode & 0o777, 0o600)

    def test_keys_and_rotation(self):
        self.assertEqual(len(set(self.codes)), 8)
        cookie, token = self.unlock(LOGIN | {"code": self.codes[0]})
        with self.owner.tx() as db:
            row = db.execute("SELECT * FROM owner").fetchone()
            self.assertTrue(row["password"].startswith("$argon2id$"))
            self.assertTrue(row["pin"].startswith("$argon2id$"))
            self.assertNotIn(self.otp.secret.encode(), row["secret"])
            self.assertEqual(db.execute("SELECT token FROM window").fetchone()[0], digest(token))
        key = self.root / "pin.key"
        original = key.read_bytes()
        for invalid in (b"", b"x" * 32, (self.root / "totp.key").read_bytes()):
            key.write_bytes(invalid)
            with self.assertRaises(ValueError):
                load(self.root)
        key.write_bytes(original)
        key.unlink()
        with self.assertRaises(FileNotFoundError):
            load(self.root)
        key.write_bytes(original)
        next_otp = pyotp.TOTP(pyotp.random_base32())
        with self.assertRaises(Denied):
            self.owner.enroll(*LOGIN.values(), next_otp.secret, next_otp.at(self.now))
        self.owner.enroll(*LOGIN.values(), next_otp.secret, next_otp.at(self.now), LOGIN | {"code": self.codes[1]})
        self.assertEqual(self.owner.mode(cookie), "full")
        self.assertIsNone(self.unlock(LOGIN | {"code": self.codes[2]}))

    def test_nonprintable_credentials_rejected_before_rotation(self):
        cookie, token = self.unlock(LOGIN | {"code": self.codes[0]})
        new_otp = pyotp.TOTP(pyotp.random_base32())
        old = LOGIN | {"code": self.codes[1]}
        for field, value in (("password", "a" * 13 + "\u00a0"), ("login", "owner\u00a0name")):
            with self.subTest(field=field), self.assertRaises(Denied):
                self.owner.enroll(*(LOGIN | {field: value}).values(), new_otp.secret, new_otp.at(self.now), old)
        self.owner.control(cookie, token, "check")
        self.assertIsNotNone(self.unlock(old))

    def test_cli_rotation_requests_current_code_after_slow_qr_scan(self):
        new_otp = pyotp.TOTP(pyotp.random_base32())
        cookie, _ = self.unlock(LOGIN | {"code": self.codes[0]})
        prompts = []

        def scan(*, compact):
            prompts.append("scan")
            self.now += 90

        def enter(prompt):
            if "код" in prompt.lower():
                prompts.append("old" if "резервный" in prompt else "new")
                otp = self.otp if "резервный" in prompt else new_otp
                return otp.at(self.now)
            return LOGIN["pin"] if "PIN" in prompt else LOGIN["password"]

        with (patch("builtins.input", side_effect=[LOGIN["login"], LOGIN["login"], "да"]),
              patch("builtins.print"), patch("toinex.cli.getpass.getpass", side_effect=enter),
              patch("toinex.cli.pyotp.random_base32", return_value=new_otp.secret),
              patch("toinex.cli.segno.make") as qr):
            qr.return_value.terminal.side_effect = scan
            setup(self.owner)

        self.assertEqual(prompts, ["scan", "new", "old"])
        self.assertEqual(self.owner.mode(cookie), "full")
        self.now += 30
        self.assertIsNotNone(self.unlock(LOGIN | {"code": new_otp.at(self.now)}))

    def test_staged_login_and_retry(self):
        steps = Steps(load(self.root))
        steps.owner.clock = lambda: self.now
        flow, ip = "a" * 64, "192.0.2.1"
        start = steps.start(flow, "", ip)
        self.assertEqual(start["mode"], "full")
        credentials = {"login": LOGIN["login"], "password": LOGIN["password"]}
        status, code, cookie = steps.access(flow, start["step"], "", ip, credentials)
        self.assertEqual((status, code["mode"], cookie), (200, "code", None))
        with self.assertRaises(Denied):
            steps.access(flow, start["step"], "", ip, credentials)
        with self.assertRaises(Denied):
            steps.access("b" * 64, code["step"], "", ip, {"code": self.codes[0]})
        status, pin, cookie = steps.access(flow, code["step"], "", ip, {"code": self.otp.at(self.now)})
        self.assertEqual((status, pin["mode"], cookie), (200, "pin", None))
        with self.owner.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM device").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM window").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT last_counter FROM owner").fetchone()[0], self.now // 30)
        self.now += 90
        status, retry, _ = steps.access(flow, pin["step"], "", ip, {"pin": "111111"})
        self.assertEqual((status, retry["mode"]), (401, "pin"))
        self.assertNotEqual(retry["step"], pin["step"])
        self.assertEqual(steps.access(flow, retry["step"], "", ip, PIN)[0], 429)
        self.now += 1
        status, result, cookie = steps.access(flow, retry["step"], "", ip, PIN)
        self.assertEqual(status, 200)
        self.owner.control(cookie, result["window"], "check")
        with self.assertRaises(Denied):
            steps.access(flow, retry["step"], "", ip, PIN)

    def test_password_and_recovery_retries_keep_current_step(self):
        steps = Steps(self.owner)
        flow, ip = "a" * 64, "192.0.2.1"
        credentials = {"login": LOGIN["login"], "password": LOGIN["password"]}
        current = steps.start(flow, "", ip)
        for mode, wrong, correct, delay, next_mode in (
            ("full", credentials | {"password": "incorrect password"}, credentials, 1, "code"),
            ("code", {"code": "0" * 24}, {"code": self.codes[0]}, 2, "pin"),
        ):
            status, retry, cookie = steps.access(flow, current["step"], "", ip, wrong)
            self.assertEqual((status, retry["mode"], cookie), (401, mode, None))
            self.assertNotEqual(retry["step"], current["step"])
            self.assertEqual(steps.access(flow, retry["step"], "", ip, correct)[0], 429)
            self.now += delay
            status, current, cookie = steps.access(flow, retry["step"], "", ip, correct)
            self.assertEqual((status, current["mode"], cookie), (200, next_mode, None))

    def test_step_expires_at_thirty_days_of_inactivity(self):
        steps = Steps(self.owner)
        cookie, _ = self.unlock(LOGIN | {"code": self.codes[0]})
        flow, ip = "a" * 64, "192.0.2.1"
        self.now += TRUST - 1
        start = steps.start(flow, cookie, ip)
        self.assertEqual(start["mode"], "code")
        _, pin, _ = steps.access(flow, start["step"], cookie, ip, {"code": self.codes[1]})
        self.now += 1
        with self.assertRaises(Denied) as error:
            steps.access(flow, pin["step"], cookie, ip, PIN)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(steps.start(flow, cookie, ip)["mode"], "full")

    def test_profile_rotation_invalidates_anonymous_attempt(self):
        steps = Steps(self.owner)
        flow, ip = "a" * 64, "192.0.2.1"
        start = steps.start(flow, "", ip)
        credentials = {"login": LOGIN["login"], "password": LOGIN["password"]}
        _, code, _ = steps.access(flow, start["step"], "", ip, credentials)
        _, pin, _ = steps.access(flow, code["step"], "", ip, {"code": self.codes[0]})
        replacement = pyotp.TOTP(pyotp.random_base32())
        self.owner.enroll(*LOGIN.values(), replacement.secret, replacement.at(self.now),
                          LOGIN | {"code": self.codes[1]})
        with self.assertRaises(Denied) as error:
            steps.access(flow, pin["step"], "", ip, PIN)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(steps.start(flow, "", ip)["mode"], "full")

    def test_step_limits_and_expiry(self):
        steps = Steps(self.owner)
        ip = "192.0.2.1"
        for n in range(MAX_PER_IP):
            steps.start(f"{n:064x}", "", ip)
        steps.logout("", "")
        self.assertEqual(len(steps.pending), MAX_PER_IP)
        steps.start("f" * 64, "", ip)
        self.assertEqual(len(steps.pending), MAX_PER_IP)
        self.assertNotIn(digest("0" * 64), steps.pending)
        self.now += TTL
        flow = "f" * 64
        start = steps.start(flow, "", ip)
        self.assertEqual(len(steps.pending), 1)
        self.now += TTL
        with self.assertRaises(Denied) as error:
            steps.access(flow, start["step"], "", ip)
        self.assertEqual(error.exception.status, 409)

    def test_step_revocation_and_time_boundary(self):
        steps = Steps(self.owner)
        cookie, _ = self.unlock(LOGIN | {"code": self.codes[0]})
        flow, ip = "a" * 64, "192.0.2.1"
        self.now += 7 * DAY - 1
        first = steps.start(flow, cookie, ip)
        self.assertEqual(first["mode"], "pin")
        self.now += 1
        with self.assertRaises(Denied):
            steps.access(flow, first["step"], cookie, ip, PIN)
        second = steps.start(flow, cookie, ip)
        self.assertEqual(second["mode"], "code")
        _, pin, _ = steps.access(flow, second["step"], cookie, ip, {"code": self.codes[1]})
        self.owner.revoke_all()
        with self.assertRaises(Denied):
            steps.access(flow, pin["step"], cookie, ip, PIN)
        self.assertEqual(steps.start(flow, cookie, ip)["mode"], "full")

    def test_step_trusted_reload_does_not_evict_verified_attempt(self):
        steps = Steps(self.owner)
        cookie, _ = self.unlock(LOGIN | {"code": self.codes[0]})
        ip = "192.0.2.1"
        self.now += 7 * DAY
        flow = "a" * 64
        issued = steps.start(flow, cookie, ip)
        _, pin, _ = steps.access(flow, issued["step"], cookie, ip, {"code": self.codes[1]})
        for n in range(MAX_PER_IP + 1):
            self.assertEqual(steps.start(f"{n:064x}", cookie, ip)["mode"], "code")
        self.assertEqual(len(steps.pending), MAX_PER_IP)
        self.assertEqual(steps.access(flow, pin["step"], cookie, ip, PIN)[0], 200)

    def test_step_binding_and_five_failures(self):
        steps = Steps(self.owner)
        cookie, _ = self.unlock(LOGIN | {"code": self.codes[0]})
        flow, ip = "a" * 64, "192.0.2.1"
        for bad_cookie, bad_ip in (("", ip), (cookie, "192.0.2.2")):
            issued = steps.start(flow, cookie, ip)
            with self.assertRaises(Denied) as error:
                steps.access(flow, issued["step"], bad_cookie, bad_ip, PIN)
            self.assertEqual(error.exception.status, 409)
        issued = steps.start(flow, cookie, ip)
        with self.assertRaises(Denied) as error:
            steps.access(flow, issued["step"], cookie, ip, LOGIN)
        self.assertEqual(error.exception.status, 400)
        for count in range(5):
            status, issued, _ = steps.access(flow, issued["step"], cookie, ip, {"pin": "111111"})
            self.assertEqual(status, 409 if count == 4 else 401)
            self.now += 32
        self.assertEqual(self.owner.mode(cookie), "full")
        self.assertNotIn(digest(flow), steps.pending)

    def test_step_concurrent_ticket_and_recovery(self):
        steps = Steps(self.owner)
        ip = "192.0.2.1"
        flow = "a" * 64
        start = steps.start(flow, "", ip)
        _, code, _ = steps.access(flow, start["step"], "", ip,
                                  {"login": LOGIN["login"], "password": LOGIN["password"]})

        def submit(_):
            try:
                return steps.access(flow, code["step"], "", ip, {"code": self.codes[0]})[0]
            except Denied as error:
                return error.status

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit, range(2))), [200, 409])
        with self.owner.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recovery").fetchone()[0], 7)

    def test_concurrent_replays(self):
        for code in (self.otp.at(self.now), self.codes[0]):
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(self.unlock, [LOGIN | {"code": code}] * 2))
            self.assertEqual(sum(bool(r) for r in results), 1)
            self.now += 30

    def test_time_boundaries(self):
        cookie, window = self.unlock(LOGIN | {"code": self.codes[0]})
        start = self.now
        self.now += LOCK - 1
        self.owner.control(cookie, window, "check")
        self.now += 1
        with self.assertRaises(Denied):
            self.owner.control(cookie, window, "check")
        self.now = start + 7 * DAY - 1
        self.assertEqual(self.owner.mode(cookie), "pin")
        self.now += 1
        self.assertEqual(self.owner.mode(cookie), "code")
        self.assertIsNone(self.unlock(PIN, cookie))
        self.now += 1
        self.unlock(PIN | {"code": self.codes[1]}, cookie)
        start = self.now
        for _ in range(5):
            self.now += 6 * DAY - 1
            self.unlock(PIN, cookie)
        self.now = start + TRUST - 1
        self.assertEqual(self.owner.mode(cookie), "pin")
        self.now += 1
        self.assertEqual(self.owner.mode(cookie), "code")
        self.now += TRUST
        self.assertEqual(self.owner.mode(cookie), "full")
        cookie, _ = self.unlock(LOGIN | {"code": self.codes[2]})
        self.now += TRUST - 1
        self.assertEqual(self.owner.mode(cookie), "code")
        self.now += 1
        self.assertEqual(self.owner.mode(cookie), "full")

    def test_background_and_revoke(self):
        cookie, token = self.unlock(LOGIN | {"code": self.codes[0]})
        other, other_token = self.unlock(LOGIN | {"code": self.codes[1]})
        self.owner.control(cookie, token, "sleep")
        for action in ("active", "overview", "check"):
            with self.assertRaises(Denied):
                self.owner.control(cookie, token, action)
        self.now += LOCK - 1
        self.owner.control(cookie, token, "resume")
        self.owner.control(cookie, token, "sleep")
        self.now += LOCK
        with self.assertRaises(Denied):
            self.owner.control(cookie, token, "resume")
        cookie, token = self.unlock(PIN, cookie)
        with self.assertRaises(Denied):
            self.owner.control(other, token, "overview")
        self.owner.control(cookie, token, "revoke", "others")
        self.assertEqual(self.owner.mode(other), "full")
        with self.assertRaises(Denied):
            self.owner.control(other, other_token, "check")
        self.owner.control(cookie, token, "lock")
        self.assertEqual(self.owner.mode(cookie), "pin")
        with self.assertRaises(Denied):
            self.owner.control(cookie, token, "overview")

    def test_active_and_individual_revocation(self):
        cookie, token = self.unlock(LOGIN | {"code": self.codes[0]})
        other, other_token = self.unlock(LOGIN | {"code": self.codes[1]})
        self.now += 200
        self.owner.control(cookie, token, "active")
        self.now += 200
        devices = self.owner.control(cookie, token, "devices")["devices"]
        self.assertEqual(len(devices), 2)
        self.assertTrue(devices[0]["current"])
        self.assertEqual(devices[0]["used"], self.now - 200)
        self.owner.control(cookie, token, "revoke", devices[1]["id"])
        self.assertEqual(self.owner.mode(other), "full")
        with self.assertRaises(Denied):
            self.owner.control(other, other_token, "check")
        self.now += 7 * DAY - 300
        self.assertEqual(self.owner.mode(cookie), "pin")
        self.now += 100
        self.assertEqual(self.owner.mode(cookie), "code")

    def test_limits_and_revocation(self):
        cookie, token = self.unlock(LOGIN | {"code": self.codes[0]})
        for _ in range(5):
            self.assertIsNone(self.unlock({"pin": "123450"}, cookie))
            with self.assertRaises(Denied) as error:
                self.unlock(PIN, cookie, "127.0.0.2")
            self.assertEqual(error.exception.status, 429)
            self.now += 32
        self.assertEqual(self.owner.mode(cookie), "full")
        with self.assertRaises(Denied):
            self.owner.control(cookie, token, "overview")


class PortalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "finance.sqlite3"
        fixture(self.db)
        self.owner = load(self.root, create=True)
        self.owner.clock = lambda: NOW
        otp = pyotp.TOTP(pyotp.random_base32())
        self.codes = self.owner.enroll(*LOGIN.values(), otp.secret, otp.at(NOW))
        self.server = Portal(self.owner, self.db, port=0, host=HOST)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, data=None, method=None, **headers):
        h = PROXY | {"X-Finance": "1", "Origin": "https://" + HOST, "Content-Type": "application/json"}
        h.update(headers)
        with closing(HTTPConnection(*self.server.server_address, timeout=5)) as conn:
            conn.request(method or ("POST" if data is not None else "GET"), path, data, h)
            res = conn.getresponse()
            body = res.read()
            self.assertIn("no-store", res.getheader("Cache-Control"))
            self.assertEqual(res.getheader("X-Frame-Options"), "DENY")
            self.assertIn("frame-ancestors 'none'", res.getheader("Content-Security-Policy"))
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
            return res.status, body, res.getheader("Set-Cookie")

    def test_disabled(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit):
            main()

    def test_host_configuration(self):
        env = {"FINANCE_TOINEX_ENABLED": "1", "FINANCE_TOINEX_STATE": str(self.root),
               "FINANCE_TOINEX_DATABASE": str(self.db)}
        with patch.dict(os.environ, env, clear=True), self.assertRaisesRegex(SystemExit, "Portal unavailable"):
            main()
        for invalid in ("", "localhost", "127.0.0.1", "Finance.example.com", "https://finance.example.com",
                        "finance.example.com:443", "finance.example.com.", "a..com", "-a.com", "a-.com",
                        "a" * 64 + ".com", "a." * 126 + "com", "x_y.com", "a.com\n", "пример.рф"):
            with self.subTest(host=invalid), self.assertRaises(ValueError):
                Portal(self.owner, self.db, port=0, host=invalid)
        with Portal(self.owner, self.db, port=0, host="reader-2.example.org") as server:
            self.assertEqual(server.origin, "https://reader-2.example.org")
        for header in ("X-Forwarded-Host", "X-Forwarded-Proto", "X-Forwarded-For"):
            with closing(HTTPConnection(*self.server.server_address)) as conn:
                conn.request("GET", "/", headers={k: v for k, v in PROXY.items() if k != header})
                self.assertEqual(conn.getresponse().status, 403)

    def test_nonprintable_credentials_rejected_at_login(self):
        for field, value in (("password", "a" * 13 + "\u00a0"), ("login", "owner\u00a0name")):
            with self.subTest(field=field):
                data = LOGIN | {"code": self.codes[0], field: value}
                self.assertEqual(self.request("/access/step", json.dumps(data))[0], 400)

    def test_navigation_and_denials(self):
        sibling = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        with closing(HTTPConnection(*self.server.server_address)) as conn:
            conn.request("GET", "/", headers=sibling | PROXY)
            self.assertEqual(conn.getresponse().status, 200)
        for path in ("/api/snapshot", "/api/spend/operations", "/api/protection/start", "/bridge", "/web/index.html",
                     "/access/overview?x=1", "//access/state", "/%2e%2e/", "/app.js"):
            self.assertIn(self.request(path)[0], (403, 404))
        for headers in (sibling, {"Host": HOST + ":443"}, {"Origin": "https://sibling.example.com"},
                        {"X-Finance": "0"}, {"Authorization": "Bearer secret"}, {"X-Forwarded-For": "192.0.2.1, 198.51.100.2"},
                        {"X-Forwarded-Proto": "http"}, {"X-Forwarded-Host": "sibling.example.com"}, {"X-Finance-IP": "203.0.113.3"}):
            self.assertEqual(self.request("/access/state", **headers)[0], 403)
        for method in ("HEAD", "OPTIONS", "PATCH", "PUT", "DELETE"):
            self.assertNotEqual(self.request("/", method=method)[0], 200)
        self.assertEqual(self.request("/access/step", b"{}" * 2049)[0], 413)
        self.assertEqual(self.request("/access/step", b'{"pin":"123456","pin":"123456"}')[0], 400)
        self.assertEqual(self.request("/access/step", b"{}", **{"Content-Type": "text/plain"})[0], 403)

    def test_projection_and_logout(self):
        original = self.db.read_bytes()
        self.assertEqual(self.request("/access/overview")[0], 401)
        self.assertEqual(self.request("/access/unlock", json.dumps(LOGIN | {"code": self.codes[0]}))[0], 404)
        headers = {"X-Flow": "a" * 64}
        status, result, cookie = self.request("/access/start", "{}", **headers)
        for mode, fields in (("full", {"login": LOGIN["login"], "password": LOGIN["password"]}),
                             ("code", {"code": self.codes[0]}), ("pin", PIN)):
            self.assertEqual((status, cookie, json.loads(result)["mode"]), (200, None, mode))
            headers["X-Step"] = json.loads(result)["step"]
            status, result, cookie = self.request("/access/step", json.dumps(fields), **headers)
        self.assertEqual(status, 200)
        self.assertTrue(cookie.startswith(COOKIE + "="))
        self.assertIn("Path=/; Secure; HttpOnly; SameSite=Strict", cookie)
        self.assertNotIn("Domain", cookie)
        h = {"Cookie": cookie.split(";")[0]}
        self.assertEqual(self.request("/access/overview", **h)[0], 401)
        h["X-Window"] = json.loads(result)["window"]
        status, body, _ = self.request("/access/overview", **h)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {
            "spending": {"from": "2026-06-01", "through": "2026-06-03", "net": 12000},
            "subscriptions": {"count": 1, "edited": "2026-06-12"},
            "investments": {"asOf": "2026-06-12T02:00:00+03:00", "total": "14200.99"},
            "received": None, "stale": True})
        self.assertEqual(original, self.db.read_bytes())
        self.assertIn("Max-Age=0", self.request("/access/logout", "{}", **h)[2])
        self.assertEqual(self.request("/access/overview", **h)[0], 401)

    def test_logout_after_expiry_and_lost_response(self):
        cookie, token = self.owner.unlock("", LOGIN | {"code": self.codes[0]}, "192.0.2.1", "Linux")
        other, other_token = self.owner.unlock("", LOGIN | {"code": self.codes[1]}, "192.0.2.2", "Linux")
        self.owner.clock = lambda: NOW + LOCK
        h = {"Cookie": COOKIE + "=" + cookie, "X-Window": token}
        self.assertEqual(self.request("/access/overview", **h)[0], 401)
        self.assertEqual(self.request("/access/revoke", json.dumps({"target": "others"}), **h)[0], 401)
        self.assertEqual(self.request("/access/logout", "{}", **h, Origin="https://sibling.example.com")[0], 403)
        self.assertEqual(self.request("/access/logout", "{}", **h, **{"X-Finance": "0"})[0], 403)
        self.assertEqual(self.request("/access/logout", json.dumps({"target": "others"}), **h)[0], 400)
        self.assertEqual(self.owner.mode(cookie), "pin")
        for headers in (h, h, {}):
            status, _, reset = self.request("/access/logout", "{}", **headers)
            self.assertEqual(status, 200)
            self.assertIn("Max-Age=0", reset)
        self.assertEqual(self.owner.mode(cookie), "full")
        self.assertEqual(self.owner.mode(other), "pin")
        self.assertEqual(self.request("/access/devices", **{"Cookie": COOKIE + "=" + other, "X-Window": other_token})[0], 401)
        _, fresh = self.owner.unlock(other, PIN, "192.0.2.2", "Linux")
        self.assertTrue(self.owner.control(other, fresh, "devices")["devices"][0]["current"])

    def test_freshness_and_unavailable_data(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO export_receipt VALUES (?)", (NOW - DAY,))
        self.assertTrue(overview(self.db, NOW)["stale"])
        self.assertFalse(overview(self.db, NOW - 1)["stale"])
        cookie, window = self.owner.unlock("", LOGIN | {"code": self.codes[0]}, "192.0.2.1", "Linux")
        self.db.unlink()
        status, body, _ = self.request("/access/overview", **{"Cookie": COOKIE + "=" + cookie, "X-Window": window})
        self.assertEqual((status, body), (503, b"{}"))
        self.assertFalse(self.db.exists())

    def test_missing_database_and_legacy_schema(self):
        with closing(sqlite3.connect(self.db)) as db:
            for table in ("invest_snapshot", "spending_bank_evidence", "subscription_review"):
                db.execute("DROP TABLE " + table)
        result = overview(self.db, NOW)
        self.assertEqual(result, {"spending": None, "subscriptions": None, "investments": None,
                                  "received": None, "stale": True})
        self.db.unlink()
        with self.assertRaises(FileNotFoundError):
            overview(self.db, NOW)
        self.assertFalse(self.db.exists())
