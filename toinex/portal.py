"""Dedicated loopback listener for the authenticated Finance Hub dashboard."""
import ipaddress
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import workspace
from .auth import COOKIE, TOKEN, TRUST, Denied
from .cli import load
from .steps import Steps

DNS_NAME = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                      r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/access.js": ("access.js", "text/javascript; charset=utf-8"),
    "/access.css": ("access.css", "text/css; charset=utf-8"),
    "/workspace.js": ("workspace.js", "text/javascript; charset=utf-8"),
    "/favicon.ico": ("../web/favicon.ico", "image/x-icon"),
    "/Manrope.ttf": ("../web/Manrope.ttf", "font/ttf"),
}
for name in ("app", "dashboard", "strategy", "replenishment", "invest-journal", "invest-analytics",
             "invest-analysis", "invest-home", "invest-home-tools", "invest-chart-details", "investments",
             "spending", "subscription-review"):
    ASSETS[f"/{name}.js"] = (f"../web/{name}.js", "text/javascript; charset=utf-8")
for name in ("styles", "dashboard", "replenishment"):
    ASSETS[f"/{name}.css"] = (f"../web/{name}.css", "text/css; charset=utf-8")
GET = {"/access/state", "/access/devices"}
POST = {"/access/" + action for action in ("preferences", "start", "step", "active", "check", "sleep", "resume", "lock", "logout", "revoke")}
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

    def __init__(self, owner, database, *, host, port=18765, orders=False):
        if not DNS_NAME.fullmatch(host):
            raise ValueError("Invalid portal host")
        self.owner = owner
        self.steps = Steps(owner)
        self.database = database
        self.orders = orders
        self.api_slots = threading.BoundedSemaphore(6)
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
            if name == "Referrer-Policy" and self.path == "/":
                # A no-referrer form navigation sends Origin: null in Chromium.
                value = "same-origin"
            if name == "Content-Security-Policy" and self.path == "/":
                value = value.replace("form-action 'none'", "form-action 'self'") + "; frame-src 'self'; img-src 'self'"
            if self.path == "/workspace" and status == 200:
                if name == "Content-Security-Policy":
                    value = value.replace("frame-ancestors 'none'", "frame-ancestors 'self'") + "; img-src 'self' data:"
                if name == "X-Frame-Options":
                    value = "SAMEORIGIN"
            self.send_header(name, value)
        if status == 303:
            self.send_header("Location", "/")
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
        if self.path == "/workspace":
            if self.command == "GET":
                return
            if (self.command != "POST" or h.get("Origin") != self.server.origin
                    or h.get("Sec-Fetch-Dest") != "iframe" or h.get("Sec-Fetch-Site") != "same-origin"
                    or h.get("Content-Type") != "application/x-www-form-urlencoded"):
                raise Denied(403)
            if h.get("Content-Length") != "50":
                raise Denied(400)
            return
        if self.command == "GET" and self.path in ASSETS:
            return
        if self.path.startswith("/api/"):
            self.target = workspace.target(self.command, self.path)
        elif self.path not in (GET if self.command == "GET" else POST):
            raise Denied(404)
        if h.get("X-Finance") != "1":
            raise Denied(403)
        if self.command == "POST":
            if h.get("Origin") != self.server.origin or h.get("Content-Type") != "application/json":
                raise Denied(403)
            limit = 32768 if self.path == "/access/preferences" else workspace.WRITE.get(self.path, 4096)
            if not re.fullmatch("[1-9][0-9]{0,5}", h.get("Content-Length", "")) or int(h["Content-Length"]) > limit:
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
        if len(raw) != size or not isinstance(data, dict):
            raise Denied(400)
        if self.path.startswith("/access/") and any(not isinstance(v, str) or not v.isprintable() for v in data.values()):
            raise Denied(400)
        return data

    def dashboard(self, cookie, token):
        owner = self.server.owner
        owner.control(cookie, token, "check")
        if not self.server.api_slots.acquire(blocking=False):
            raise Denied(429)
        try:
            data = self.payload()
            owner.control(cookie, token, "check")
            if self.server.orders and self.target.partition("?")[0] == workspace.PLAN:
                result = self.plan(cookie, token, data)
            else:
                result = workspace.execute(self.command, self.target, data)
            owner.control(cookie, token, "check")
            return self.reply(*result)
        finally:
            self.server.api_slots.release()

    def plan(self, cookie, token, data):
        owner = self.server.owner
        workspace.authorize(self.command, self.target, data, workspace.GRANTS)
        action = data.get("action")
        if action in ("prepare", "confirm", "cancel") and self.headers.get("X-Finance-Action") != "replenishment":
            raise Denied(403)
        if action in ("confirm", "cancel"):
            data["token"] = owner.order_ticket(cookie, token, data["account"], data["token"], issue=False)
        status, payload, mime = workspace.execute(self.command, self.target, data, orders=True)
        if status == 200 and action == "prepare":
            result = json.loads(payload)
            result["token"] = owner.order_ticket(cookie, token, data["account"], result["token"], issue=True)
            return status, result, mime
        return status, payload, mime

    def route(self):
        self.validate()
        if self.path in ASSETS:
            filename, mime = ASSETS[self.path]
            payload = (Path(__file__).parent / filename).read_bytes()
            return self.reply(200, payload, mime)
        values = [v.partition("=")[2] for v in self.headers.get("Cookie", "").split(";")
                  if v.partition("=")[0].strip() == COOKIE]
        if len(values) > 1:
            raise Denied(403)
        cookie = values[0] if values else ""
        if self.path == "/workspace":
            if self.command == "GET":
                return self.reply(303, {})
            field, _, token = self.rfile.read(50).decode("ascii", errors="replace").partition("=")
            if field != "window" or not TOKEN.fullmatch(token):
                raise Denied(400)
            self.server.owner.control(cookie, token, "check")
            page = (Path(__file__).parent.parent / "web/index.html").read_bytes()
            page = page.replace(b"<head>", b'<head><script src="/workspace.js"></script>', 1)
            return self.reply(200, page, "text/html; charset=utf-8")
        token = self.headers.get("X-Window", "")
        if self.path.startswith("/api/"):
            return self.dashboard(cookie, token)
        owner = self.server.owner
        action = self.path.removeprefix("/access/")
        data = self.payload()
        flow = self.headers.get("X-Flow", "")
        ticket = self.headers.get("X-Step", "")
        if action == "preferences":
            return self.reply(200, owner.preferences(cookie, token, data))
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
        orders = os.environ.get("FINANCE_TOINEX_TRADING") or "0"
        if orders not in ("0", "1"):
            raise ValueError("Invalid orders setting")
        with Portal(owner, database, host=host, orders=orders == "1") as server:
            server.serve_forever()
    except Exception:  # noqa: BLE001 - never log secret or database paths
        raise SystemExit("Portal unavailable") from None


if __name__ == "__main__":
    main()
