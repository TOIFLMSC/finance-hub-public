"""Dedicated loopback listener. No private application imports or route forwarding."""
import ipaddress
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .auth import COOKIE, TRUST, Denied
from .cli import load
from .overview import overview
from .steps import Steps

DNS_NAME = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                      r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/access.js": ("access.js", "text/javascript; charset=utf-8"),
    "/access.css": ("access.css", "text/css; charset=utf-8"),
    "/Manrope.ttf": ("../web/Manrope.ttf", "font/ttf"),
}
GET = {"/access/state", "/access/overview", "/access/devices"}
POST = {"/access/" + action for action in ("start", "step", "active", "check", "sleep", "resume", "lock", "logout", "revoke")}
SECURITY = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
                                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "private, no-store, max-age=0",
    "Pragma": "no-cache", "X-Robots-Tag": "noindex, nofollow",
}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Denied(400)
    return result


def cookie_header(value, lifetime):
    return f"{COOKIE}={value}; Max-Age={lifetime}; Path=/; Secure; HttpOnly; SameSite=Strict"


class Portal(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, owner, database, *, host, port=18765):
        if not DNS_NAME.fullmatch(host):
            raise ValueError("Invalid portal host")
        self.owner = owner
        self.steps = Steps(owner)
        self.database = database
        self.host = host
        self.origin = "https://" + host
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(("127.0.0.1", port), Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle_expect_100(self):
        self.send_error(417)
        return False

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {})

    def reply(self, status, data, mime="application/json", cookie=None):
        self.close_connection = True
        payload = data if isinstance(data, bytes) else json.dumps(data, allow_nan=False).encode()
        self.send_response_only(status)
        for name, value in SECURITY.items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def validate(self):
        h = self.headers
        navigation = (self.command == "GET" and self.path == "/" and "Origin" not in h
                      and h.get("Sec-Fetch-Mode") == "navigate" and h.get("Sec-Fetch-Dest") == "document"
                      and h.get("Sec-Fetch-Site") == "same-site")
        if (self.request_version != "HTTP/1.1" or self.requestline.split()[1] != self.path
                or h.defects or len(h.keys()) != len({k.lower() for k in h})
                or h.get("Host") != self.server.host or h.get("Origin", self.server.origin) != self.server.origin
                or not navigation and h.get("Sec-Fetch-Site", "none") not in {"same-origin", "none"}
                or any(k.lower().startswith(("x-original-", "x-rewrite-", "x-http-")) for k in h)
                or any(k in h for k in ("Authorization", "Proxy-Authorization", "Forwarded", "X-Real-IP", "X-Finance-IP", "Transfer-Encoding",
                                        "Upgrade", "Expect", "Content-Encoding", "Range"))):
            raise Denied(403)
        forwarded = {k.lower() for k in h if k.lower().startswith("x-forwarded-")}
        if (forwarded != {"x-forwarded-proto", "x-forwarded-host", "x-forwarded-for"}
                or h["X-Forwarded-Proto"] != "https" or h["X-Forwarded-Host"] != self.server.host):
            raise Denied(403)
        try:
            self.address = str(ipaddress.ip_address(h["X-Forwarded-For"]))
        except ValueError:
            raise Denied(403) from None
        if self.command == "GET" and h.get("Content-Length", "0") != "0":
            raise Denied(400)
        if self.command == "GET" and self.path in ASSETS:
            return
        if self.path not in (GET if self.command == "GET" else POST):
            raise Denied(404)
        if h.get("X-Finance") != "1":
            raise Denied(403)
        if self.command == "POST":
            if h.get("Origin") != self.server.origin or h.get("Content-Type") != "application/json":
                raise Denied(403)
            if not re.fullmatch("[1-9][0-9]{0,3}", h.get("Content-Length", "")) or int(h["Content-Length"]) > 4096:
                raise Denied(413)

    def payload(self):
        if self.command == "GET":
            return {}
        size = int(self.headers["Content-Length"])
        raw = self.rfile.read(size)
        try:
            data = json.loads(raw.decode(), object_pairs_hook=unique)
        except (ValueError, RecursionError):
            raise Denied(400) from None
        if len(raw) != size or not isinstance(data, dict) or any(
                not isinstance(v, str) or not v.isprintable() for v in data.values()):
            raise Denied(400)
        return data

    def route(self):
        self.validate()
        if self.path in ASSETS:
            filename, mime = ASSETS[self.path]
            return self.reply(200, (Path(__file__).parent / filename).read_bytes(), mime)
        values = [v.partition("=")[2] for v in self.headers.get("Cookie", "").split(";")
                  if v.partition("=")[0].strip() == COOKIE]
        if len(values) > 1:
            raise Denied(403)
        cookie = values[0] if values else ""
        token = self.headers.get("X-Window", "")
        owner = self.server.owner
        action = self.path.removeprefix("/access/")
        data = self.payload()
        flow = self.headers.get("X-Flow", "")
        ticket = self.headers.get("X-Step", "")
        if action == "start":
            if data or ticket or token:
                raise Denied(400)
            return self.reply(200, self.server.steps.start(flow, cookie, self.address))
        if action == "state" and not flow and not ticket:
            return self.reply(200, {"mode": owner.mode(cookie)})
        if action in {"state", "step"}:
            if token:
                raise Denied(400)
            agent = self.headers.get("User-Agent", "")
            name = next((s for s in ("iPad", "iPhone", "Android", "Windows", "Macintosh", "Linux") if s in agent),
                        "Браузер")
            status, result, issued = self.server.steps.access(
                flow, ticket, cookie, self.address, data if action == "step" else None, name)
            return self.reply(status, result, cookie=cookie_header(issued, TRUST) if issued else None)
        if data.keys() != ({"target"} if action == "revoke" else set()):
            raise Denied(400)
        if action == "logout":
            result = self.server.steps.logout(cookie, token)
        else:
            result = owner.control(cookie, token, action, data.get("target", ""))
        if action == "overview":
            result = overview(self.server.database, owner.clock())
            owner.control(cookie, token, "check")
        renewed = None
        if action == "logout":
            renewed = cookie_header("", 0)
        elif action == "active":
            renewed = cookie_header(cookie, TRUST)
        return self.reply(200, result, cookie=renewed)

    def do_GET(self):
        try:
            self.route()
        except Denied as error:
            self.reply(error.status, {})
        except (TimeoutError, ConnectionError):
            self.close_connection = True
        except Exception:  # noqa: BLE001 - suppress private paths and payloads at the HTTP boundary
            self.reply(503, {})

    do_POST = do_GET


def main():
    if os.environ.get("FINANCE_TOINEX_ENABLED") != "1":
        raise SystemExit("Portal disabled")
    try:
        host = os.environ["FINANCE_TOINEX_HOST"]
        owner = load(os.environ["FINANCE_TOINEX_STATE"])
        database = Path(os.environ["FINANCE_TOINEX_DATABASE"])
        if not database.is_absolute() or not database.is_file() or database.samefile(owner.path):
            raise ValueError()
        with Portal(owner, database, host=host) as server:
            server.serve_forever()
    except Exception:  # noqa: BLE001 - never log secret or database paths
        raise SystemExit("Portal unavailable") from None


if __name__ == "__main__":
    main()
