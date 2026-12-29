"""Optional, local-only endpoint inside the existing Finance Hub process."""
import json
import os
import socket
import socketserver
import sqlite3
import stat
import threading
from contextlib import closing, contextmanager
from pathlib import Path

from finance_hub import Handler, snapshot

from . import workspace
from .auth import Denied


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Denied(400)
    return result


class OwnerHandler(Handler):
    timeout = 5

    @contextmanager
    def read_database(self):
        path = Path(self.server.database).resolve(strict=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            yield db

    def do_GET(self):
        self.close_connection = True
        try:
            self.dispatch()
        except Denied as error:
            self.reply(error.status, {"error": "disabled"} if error.status == 403 else {})
        except (ValueError, RecursionError):
            self.reply(400, {})
        except (OSError, sqlite3.Error):
            self.reply(503, {})

    do_POST = do_GET

    def read_json(self, limit):
        return self.approved_data

    def dispatch(self):
        headers = self.headers
        allowed = {"host", "connection", "accept-encoding"}
        if self.command == "POST":
            allowed |= {"content-length", "content-type"}
        names = [name.lower() for name in headers]
        if (self.request_version != "HTTP/1.1" or headers.defects or len(set(names)) != len(names)
                or set(names) - allowed or headers.get("Host") != "finance-owner"
                or headers.get("Connection") != "close"):
            raise Denied(403)
        self.path = workspace.target(self.command, self.path)
        route = self.path.partition("?")[0]
        data = {}
        if self.command == "POST":
            if headers.get("Content-Type") != "application/json":
                raise Denied(403)
            size = int(headers.get("Content-Length", "0"))
            if not 0 < size <= workspace.WRITE[route]:
                raise Denied(413)
            body = self.rfile.read(size)
            data = json.loads(body, object_pairs_hook=unique)
            if len(body) != size or not isinstance(data, dict):
                raise Denied(400)
        workspace.authorize(self.command, self.path, data, self.server.grants)
        self.show_plan = "plan" in self.server.grants
        self.allow_orders = "orders" in self.server.grants
        self.server = self.server.application
        if self.command == "POST":
            # Only the already authorized object reaches the normal business handlers.
            self.approved_data = data
            if route == workspace.PLAN:
                self.headers["X-Finance-Action"] = "replenishment"
            return self.write_dashboard()
        if route == "/api/invest/status":
            return self.reply(200, self.server.invest_updates.status())
        if route in {"/api/snapshot", "/api/sync"}:
            with self.read_database() as db:
                data = snapshot(db) if route == "/api/snapshot" else self.server.sync.read_status(db)
                return self.reply(200, data)
        if route in {"/api/spend/subscriptions", "/api/spend/subscription"}:
            return self.read_subscriptions()
        if route.startswith("/api/spend/"):
            return self.read_spending()
        return self.read_investment()


class OwnerSocket(socketserver.ThreadingMixIn, getattr(socketserver, "UnixStreamServer", socketserver.BaseServer)):
    # Only Linux can start this endpoint. Importing the handler is also needed for Windows tests.
    daemon_threads = False

    def __init__(self, application, grants, uid):
        if not hasattr(socketserver, "UnixStreamServer"):
            raise OSError("Unix socket required")
        self.application = application
        self.grants = grants
        self.uid = uid
        self.slots = threading.BoundedSemaphore(6)
        super().__init__(workspace.SOCKET, OwnerHandler)

    def server_close(self):
        super().server_close()
        if getattr(self, "identity", None):
            path = Path(workspace.SOCKET)
            if path.exists() and (path.lstat().st_dev, path.lstat().st_ino) == self.identity:
                path.unlink()
        if getattr(self, "lock_fd", None) is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def verify_request(self, request, client_address):
        try:
            workspace.check_peer(request, self.uid)
        except (Denied, OSError):
            return False
        return self.slots.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass


def bind_socket(application, grants, uid, app_uid, group):
    import fcntl

    path = Path(workspace.SOCKET)
    lock = os.open(path.with_name("operations.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            old = path.lstat()
        except FileNotFoundError:
            old = None
        if old is not None:
            if not stat.S_ISSOCK(old.st_mode) or old.st_uid != app_uid or old.st_gid != group:
                raise ValueError("Foreign owner socket")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    if not os.path.samestat(old, path.lstat()):
                        raise ValueError("Owner socket changed")
                    path.unlink()
                else:
                    raise ValueError("Active owner socket")
        server = OwnerSocket(application, grants, uid)
        server.lock_fd = lock
        return server
    except BaseException:
        os.close(lock)
        raise


def service_grants(policy):
    grants = workspace.permissions(policy)
    if ("FINANCE_HUB_ORDER_TOKEN_PATH" in os.environ and "investment-refresh" in grants
            and "reconcile-orders" not in grants):
        raise ValueError("Broker reconciliation requires separate approval")
    return grants


def start(application, policy):
    import pwd

    grants = service_grants(policy)
    uid = pwd.getpwnam("finance-toinex").pw_uid
    app_uid = pwd.getpwnam("pca-finance-hub").pw_uid
    directory = Path(workspace.SOCKET).parent.lstat()
    group = pwd.getpwnam("finance-toinex").pw_gid
    if (os.geteuid() != app_uid or not stat.S_ISDIR(directory.st_mode) or directory.st_uid != app_uid
            or directory.st_gid != group or stat.S_IMODE(directory.st_mode) != 0o2710 or uid <= 0 or uid == app_uid):
        raise ValueError("Invalid owner socket identity")
    server = bind_socket(application, grants, uid, app_uid, group)
    try:
        info = Path(workspace.SOCKET).lstat()
        server.identity = (info.st_dev, info.st_ino)
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != app_uid or info.st_gid != group:
            raise ValueError("Invalid owner socket")
        os.chmod(workspace.SOCKET, 0o660)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
    except BaseException:
        server.server_close()
        raise
