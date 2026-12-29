"""Only dashboard operations are available to an unlocked owner window."""
import json
import socket
import struct
from http.client import HTTPConnection
from urllib.parse import parse_qsl, urlencode

from .auth import Denied

SPENDING_FIELDS = {"start", "end", "account", "currency", "mode", "merchant", "category", "kind", "status", "q", "page"}
READ = {
    "/api/snapshot": set(), "/api/sync": set(),
    "/api/spend/overview": SPENDING_FIELDS,
    "/api/spend/operations": SPENDING_FIELDS,
    "/api/spend/operation": {"id", "q"}, "/api/spend/subscription": {"id", "q"},
    "/api/spend/subscriptions": {"start", "months"},
    "/api/invest/status": set(), "/api/invest/overview": set(), "/api/invest/portfolio": {"account"},
    "/api/invest/quote": {"instrument"}, "/api/invest/replenishment": {"account"},
    "/api/invest/analytics": {"account", "from", "to"}, "/api/invest/payouts": {"account", "from", "to"},
    "/api/invest/analysis": {"account", "from", "to", "rate"},
    "/api/invest/home/activity": {"account"},
    "/api/invest/operations": {"account", "from", "to", "instrument", "kind", "state", "page"},
    "/api/invest/operations.csv": {"account", "from", "to", "instrument", "kind", "state"},
    "/api/invest/report": {"account", "from", "to"},
    "/api/invest/market": {"instrument", "from", "to"},
}
WRITE = {
    "/api/sync": 2, "/api/invest/refresh": 2, "/api/decision": 1024,
    "/api/spend/operation": 2048, "/api/spend/subscription": 4096,
    "/api/invest/replenishment": 131072,
    "/api/invest/operations/refresh": 2048, "/api/invest/analytics/refresh": 2048,
    "/api/invest/analysis/refresh": 2048, "/api/invest/payouts/refresh": 2048,
    "/api/invest/home/events/refresh": 2048, "/api/invest/report": 2048, "/api/invest/market": 2048,
}
PLAN = "/api/invest/replenishment"
MAX_RESPONSE = 32 * 1024 * 1024


def target(method, path):
    route, sep, query = path.partition("?")
    if method == "POST" and route in WRITE and not sep:
        return route
    if method != "GET" or route not in READ:
        raise Denied(404)
    if not query:
        return route
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=20)
    except ValueError:
        raise Denied(400) from None
    seen = set()
    for key, value in pairs:
        if (key not in READ[route] or len(value) > 200 or not value.isprintable()
                or key in seen and not (key == "account" and route.startswith("/api/spend/"))):
            raise Denied(400)
        seen.add(key)
    return route + "?" + urlencode(pairs)


SOCKET = "/run/finance-hub-owner/operations.sock"
GRANTS = frozenset({"read", "operations", "subscriptions", "statement", "quote", "investment-refresh",
                    "plan", "strategy-read", "strategy-market", "strategy-save", "orders", "reconcile-orders"})


def permissions(value):
    grants = frozenset(value.split(","))
    if "read" not in grants or grants - GRANTS:
        raise ValueError("Invalid owner access policy")
    if "reconcile-orders" in grants and "investment-refresh" not in grants:
        raise ValueError("Missing reconciliation dependencies")
    if "orders" in grants and not {"plan", "investment-refresh"} <= grants:
        raise ValueError("Missing order dependencies")
    if "strategy-save" in grants and not {"strategy-market", "investment-refresh"} <= grants:
        raise ValueError("Missing strategy dependencies")
    if "strategy-market" in grants and "strategy-read" not in grants:
        raise ValueError("Missing strategy read")
    if "strategy-read" in grants and "plan" not in grants:
        raise ValueError("Missing plan read")
    return grants


def authorize(method, path, data, grants):
    route = path.partition("?")[0]
    if method == "GET":
        permission = {PLAN: "plan", "/api/invest/quote": "quote"}.get(route, "read")
    elif route == PLAN:
        permission = {"prepare": "orders", "confirm": "orders", "cancel": "orders",
                      "manage": "strategy-read", "search": "strategy-market", "inspect": "strategy-market",
                      "propose": "strategy-market", "apply": "strategy-save"}.get(data.get("action"))
    else:
        permission = {"/api/spend/operation": "operations", "/api/spend/subscription": "subscriptions",
                      "/api/decision": "subscriptions", "/api/sync": "statement"}.get(route, "investment-refresh")
    if permission not in grants:
        raise Denied(403)
    if permission == "orders":
        fields = {"account", "action", "plan" if data["action"] == "prepare" else "token"}
        if data.keys() != fields or not all(isinstance(v, str) and 0 < len(v) <= 1024 for v in data.values()):
            raise Denied(400)
    if method == "POST" and WRITE[route] == 2 and data:
        raise Denied(400)


def check_peer(connection, uid):
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    if uid <= 0 or struct.unpack("3i", raw)[1] != uid:
        raise Denied(403)


class OwnerConnection(HTTPConnection):
    def __init__(self):
        super().__init__("finance-owner", timeout=15)

    def connect(self):
        import pwd

        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)
        check_peer(self.sock, pwd.getpwnam("pca-finance-hub").pw_uid)


def execute(method, path, data, *, orders=False):
    """Use the dedicated Unix endpoint. No IP address, redirects, browser headers or TCP fallback."""
    path = target(method, path)
    route = path.partition("?")[0]
    authorize(method, path, data, GRANTS if orders else GRANTS - {"orders"})
    body = None
    headers = {"Connection": "close"}
    if method == "POST":
        headers["Content-Type"] = "application/json"
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(body) > WRITE[route]:
            raise Denied(413)
    client = OwnerConnection()
    if orders and route == PLAN and data.get("action") in {"prepare", "confirm"}:
        client.timeout = 60
    try:
        client.request(method, path, body=body, headers=headers)
        response = client.getresponse()
        payload = response.read(MAX_RESPONSE + 1)
        if len(payload) > MAX_RESPONSE or response.status not in {200, 201, 202, 400, 403, 404, 409, 429, 503}:
            raise Denied(503)
        if route == "/api/invest/operations.csv" and response.status == 200:
            if response.headers.get_content_type() != "text/csv":
                raise Denied(503)
            return 200, payload, "text/csv; charset=utf-8"
        if response.headers.get_content_type() != "application/json":
            raise Denied(503)
        if route == PLAN and not orders and isinstance(result := json.loads(payload), dict) and "trading" in result:
            result["trading"] = False
            payload = json.dumps(result, allow_nan=False).encode()
        return response.status, payload, "application/json; charset=utf-8"
    except (OSError, ImportError, AttributeError, KeyError):
        raise Denied(503) from None
    finally:
        client.close()
