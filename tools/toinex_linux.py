"""Synthetic rehearsal in a disposable Ubuntu VM with no production users or services."""
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import pyotp

from finance_hub import BRIDGE_ORIGIN, connect
from toinex.cli import load
from tools.toinex_transition import replace, verify_runtime

ROOT = Path(__file__).resolve().parents[1]
APP, OWNER, GATE, OTHER, GROUP, CONTROLLER = 61101, 61102, 61103, 61104, 61105, 61106
HOST = "finance.example.com"
GRANTS = "read,operations,subscriptions,statement,quote,investment-refresh,plan,strategy-read,strategy-market,strategy-save"
PROXY = "/usr/lib/systemd/systemd-socket-proxyd"
MARKER = "--offline-disposable-vm"
HOSTED = "--github-hosted"


def require(value, label):
    if not value:
        raise RuntimeError(label)


def command(*args):
    return subprocess.run(args, capture_output=True, text=True,
                          timeout=45, check=True).stdout.strip()


def run_as(uid, group, fn):
    child = os.fork()
    if child == 0:
        try:
            os.setgroups([])
            os.setgid(group)
            os.setuid(uid)
            fn()
        except (OSError, ValueError, RuntimeError, sqlite3.Error, http.client.HTTPException):
            os._exit(1)
        os._exit(0)
    require(os.waitpid(child, 0)[1] == 0, "UID probe failed")


def check_environment():
    hosted = sys.argv[1:] == [HOSTED] and os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    require((sys.argv[1:] == [MARKER] or hosted) and sys.platform == "linux" and os.geteuid() == 0,
            "Isolated Linux VM required")
    require(ROOT.is_relative_to("/opt") and Path(sys.executable) == ROOT / "runtime/bin/python",
            "Use the isolated runtime under /opt")
    release = Path("/etc/os-release").read_text().splitlines()
    require("ID=ubuntu" in release and 'VERSION_ID="24.04"' in release, "Ubuntu 24.04 required")
    require(sys.version_info[:2] == (3, 12) and Path("/proc/1/comm").read_text().strip() == "systemd",
            "Python 3.12 and systemd required")
    require(Path(PROXY).is_file() and all(shutil.which(n) for n in ("getfacl", "setfacl", "systemd-run", "systemd-sysusers")),
            "Missing Linux tools")
    require(not any(Path(n).exists() for n in ("/opt/finance-toinex", "/run/finance-toinex.sock",
            "/var/lib/pull-cd-finance-hub", "/var/lib/finance-toinex", "/etc/finance-toinex")), "Existing installation")
    import grp
    import pwd

    if not hosted:
        require({path.name for path in Path("/sys/class/net").iterdir()} == {"lo"}, "Disconnect VM network")
    ids = (APP, OWNER, GATE, OTHER, GROUP, CONTROLLER)
    require(not any(p.pw_uid in ids for p in pwd.getpwall()), "UID collision")
    require(not any(g.gr_gid in ids for g in grp.getgrall()), "GID collision")
    require(not any(name.startswith(("FINANCE_", "PULL_CD_", "OPENAI_")) for name in os.environ),
            "Unexpected integration environment")
    # PID 1 resolves User= before mounting a service's private filesystem.
    # Create locked, home-less fixture identities only inside the throwaway VM.
    users = {"pca-finance-hub": (APP, GROUP), "finance-toinex": (OWNER, OWNER),
             "pcd-finance-hub": (CONTROLLER, GROUP)}
    require(not any(p.pw_name in users for p in pwd.getpwall()), "User collision")
    require(not any(g.gr_name in (*users, "finance-lab", "finance-gate") for g in grp.getgrall()), "Group collision")
    command("systemd-sysusers", "--inline", f"g finance-lab {GROUP}", f"g finance-gate {GATE}",
            f"g finance-toinex {OWNER}",
            *(f"u {name} {uid}:{gid} - /nonexistent /usr/sbin/nologin" for name, (uid, gid) in users.items()))
    for name, identity in users.items():
        user = pwd.getpwnam(name)
        require((user.pw_uid, user.pw_gid) == identity and user.pw_shell == "/usr/sbin/nologin", "Fixture identity")


def mode(path, uid, group, bits):
    os.chown(path, uid, group)
    path.chmod(bits)


def rights(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode), command("getfacl", "-cn", path))


def installed(folder):
    files = [folder / "requirements.txt", folder / "spending.py"]
    for name in ("toinex", "web"):
        files.extend((folder / name).iterdir())
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in files if p.is_file()}


def access(data, db):
    def probe():
        require(os.access(data, os.X_OK) and not os.access(data, os.R_OK) and not os.access(data, os.W_OK), "Directory rights")
        require(os.access(db, os.R_OK) and not os.access(db, os.W_OK), "Database rights")
        require(not os.access(data / "unrelated", os.R_OK), "Adjacent file readable")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            require(conn.execute("SELECT count(*) FROM operation").fetchone()[0] >= 1, "SQL read")
    run_as(OWNER, OWNER, probe)


def export_state(db):
    with closing(sqlite3.connect(db)) as conn:
        return (conn.execute("SELECT * FROM export_sync").fetchone(),
                conn.execute("SELECT job FROM export_pending ORDER BY job").fetchall())


def apply_cycles(work, db, before):
    from adapter import apply, migrate, take_snapshot, verify

    source = work / "snapshot"
    candidate = work / "candidate"
    source.mkdir(parents=True)
    candidate.mkdir()
    active = export_state(db)
    require(active[0] is not None and active[1], "Missing active export")
    take_snapshot(db.parent, source)
    take_snapshot(source, candidate)
    migrate(ROOT, candidate)
    require(export_state(candidate / db.name) == active, "Migration changed active export")
    with closing(sqlite3.connect(candidate / db.name)) as conn, conn:
        conn.execute("UPDATE operation SET merchant='Modified'")
    for staged, expected in ((candidate, "Modified"), (source, "Original")):
        run_as(CONTROLLER, GROUP, lambda staged=staged: apply(staged, db.parent))
        verify(db.parent)
        require(rights(db) == before, "Database inode or ACL changed")
        require(export_state(db) == active, "Apply or snapshot rollback changed active export")
        access(db.parent, db)
        with closing(sqlite3.connect(db)) as conn:
            require(conn.execute("SELECT merchant FROM operation").fetchone()[0] == expected, "Rollback data")
    print("PASS SQLite apply and snapshot rollback, exact ACL and inode")


class Gateway:
    def __init__(self, path, cookie=""):
        self.path = path
        self.cookie = cookie
        self.token = ""

    def call(self, path, body=None, extra=None):
        h = {"Host": HOST, "X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https",
             "X-Forwarded-For": "192.0.2.1", "X-Finance": "1", "Origin": "https://" + HOST}
        if self.cookie:
            h["Cookie"] = self.cookie
        if self.token:
            h["X-Window"] = self.token
        if extra:
            h.update(extra)
        method = "GET"
        if body is not None:
            method = "POST"
            h["Content-Type"] = "application/json"
            body = json.dumps(body)
        with closing(http.client.HTTPConnection("localhost", timeout=10)) as conn:
            conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.sock.settimeout(10)
            conn.sock.connect(str(self.path))
            conn.request(method, path, body, h)
            response = conn.getresponse()
            if response.getheader("Set-Cookie"):
                self.cookie = response.getheader("Set-Cookie").split(";")[0]
            return response.status, response.read()

    def login(self, credentials):
        self.token = ""
        headers = {"X-Flow": secrets.token_hex(32)}
        status, raw = self.call("/access/start", {}, headers)
        require(status == 200, "Login start")
        for mode, fields in credentials:
            state = json.loads(raw)
            require(state["mode"] == mode, "Unexpected authentication stage")
            headers["X-Step"] = state["step"]
            status, raw = self.call("/access/step", fields, headers)
            require(status == 200, "Login stage")
        self.token = json.loads(raw)["window"]


class Lab:
    def __init__(self, root):
        self.root = root
        self.name = "finance-lab-" + secrets.token_hex(5)
        self.portal = self.name + "-portal"
        self.service = self.name + "-main"
        self.proxy = self.name + "-proxy"
        self.gate = root / "gateway.sock"
        self.ops = root / "ops" / "operations.sock"
        self.runtime = root / "app"
        self.previous = ROOT / "previous"
        self.profile = root / "profile"
        self.data = root / "pull" / "data"
        self.database = self.data / "finance-hub.sqlite3"
        self.python = sys.executable
        self.units = []

    def setup(self):
        self.root.chmod(0o711)
        for directory in (self.runtime, self.profile, self.data, self.ops.parent):
            directory.mkdir(parents=True)
        mode(self.ops.parent, APP, OWNER, 0o2710)
        self.profile.chmod(0o700)
        with connect(self.database) as db, db:
            db.execute("INSERT INTO operation VALUES (1, '2026-06-12T10:00:00', 'Demo', 'Original', 'Demo', 'RUB', -12500, 'Ок', 1)")
        (self.data / "unrelated").write_text("test")
        mode(self.data / "unrelated", APP, GROUP, 0o600)
        for path in (self.data.parent, self.data, self.database):
            directory = path.is_dir()
            mode(path, APP, GROUP, 0o770 if directory else 0o660)
            command("setfacl", "-m", f"u:{OWNER}:" + ("--x" if directory else "r--"), path)
        # Use a deliberately distinct ACL mask to catch even a successful chmod.
        command("setfacl", "-m", "m::rwx", self.database)
        self.before = rights(self.database)
        self.directories = [rights(path) for path in (self.data.parent, self.data)]
        access(self.data, self.database)
        self.old = installed(self.previous)
        self.new = installed(ROOT)
        replace(self.runtime, self.old)
        self.inode = self.runtime.stat().st_ino
        self.login = {"login": "demo", "password": secrets.token_urlsafe(24)}
        self.pin = {"pin": "123456"}
        self.otp = pyotp.TOTP(pyotp.random_base32())
        self.codes = load(self.profile, create=True).enroll(*self.login.values(), self.pin["pin"], self.otp.secret, self.otp.now())
        for p in self.profile.iterdir():
            mode(p, OWNER, OWNER, 0o600)
        mode(self.profile, OWNER, OWNER, 0o700)
        self.profile_inodes = {p.name: p.stat().st_ino for p in self.profile.iterdir()}

    def start(self, name, uid, group, directory, args, properties, env=None, sock=None):
        params = ["systemd-run", "--unit=" + name, "--property=Type=exec",
                  "--property=ProtectSystem=strict", "--property=ProtectHome=yes", "--property=NoNewPrivileges=yes",
                  "--property=PrivateTmp=yes", "--property=PrivateDevices=yes", "--property=IPAddressDeny=any",
                  "--property=IPAddressAllow=localhost", "--property=RestrictAddressFamilies=AF_INET AF_UNIX",
                  "--property=RuntimeMaxSec=180", "--property=StandardOutput=null", "--property=StandardError=null", "--working-directory=" + str(directory)]
        if uid:
            params += [f"--uid={uid}", f"--gid={group}"]
        params += ["--property=" + x for x in properties]
        params += ["--setenv=" + k + "=" + str(v) for k, v in (env or {}).items()]
        params += ["--socket-property=" + x for x in (sock or ())]
        self.units.append(name + ".service")
        if sock:
            self.units.append(name + ".socket")
        try:
            command(*params, *args)
        except subprocess.CalledProcessError as error:
            # Report only the transient unit's error, without dumping its environment.
            status = command("systemctl", "show", "-p", "LoadState,Result,ExecMainStatus", name + ".service")
            raise RuntimeError(f"Cannot start {name}: {error.stderr.strip()[:320]} {status}") from None

    def stop(self, *names):
        targets = [unit for unit in self.units if unit.split(".")[0] in names]
        for unit in reversed(targets):
            loaded = command("systemctl", "show", "-p", "LoadState", "--value", unit)
            if loaded != "not-found":
                command("systemctl", "stop", unit)
            self.units.remove(unit)

    def pid(self, name):
        pid = int(command("systemctl", "show", "-p", "MainPID", "--value", name + ".service"))
        require(pid > 0, "Inactive rehearsal unit")
        return pid

    def wait(self, check):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                if check():
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(.2)
        status = [command("systemctl", "show", "-p", "ActiveState,Result,ExecMainStatus", unit)
                  for unit in self.units]
        raise RuntimeError(f"Rehearsal startup timeout: {status}")

    def start_main(self, *, old=False):
        env = {"PULL_CD_REVISION": ("b" if old else "a") * 40}
        env["FINANCE_OWNER_GRANTS"] = GRANTS
        code = "import sys,finance_hub; from toinex import workspace; workspace.SOCKET=sys.argv.pop(1); finance_hub.main()"
        args = [self.python, "-B", "-c", code, str(self.ops)]
        args += ["--database", str(self.database),
                "--downloads", str(self.data / "downloads"), "--port", "8765"]
        writable = f"{self.data} -{self.ops.parent}"
        self.start(self.service, APP, GROUP, self.previous if old else ROOT, args,
                   [f"ReadWritePaths={writable}", "UMask=0007"], env)
        if not self.ops.parent.exists():
            self.wait(lambda: self.local("/healthz")[0] == 200)
            return
        def ready():
            if not self.ops.is_socket() or stat.S_IMODE(self.ops.stat().st_mode) != 0o660:
                return False
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                probe.connect(str(self.ops))
            return True
        self.wait(ready)
        s = self.ops.stat()
        require((s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (APP, OWNER, 0o660), "Operations socket rights")

    def local(self, path, body=None):
        with closing(http.client.HTTPConnection("127.0.0.1", 8765, timeout=3)) as client:
            if body is None:
                client.request("GET", path)
            else:
                client.request("POST", path, json.dumps(body), {"Origin": BRIDGE_ORIGIN, "Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())

    def start_portal(self):
        env = {"FINANCE_TOINEX_ENABLED": "1", "FINANCE_TOINEX_HOST": HOST,
               "FINANCE_TOINEX_STATE": self.profile, "FINANCE_TOINEX_DATABASE": self.database}
        code = "import sys; from toinex import workspace,portal; workspace.SOCKET=sys.argv[1]; portal.main()"
        args = [self.python, "-B", "-c", code, str(self.ops)]
        self.start(self.portal, OWNER, OWNER, self.runtime, args,
                   ["PrivateNetwork=yes", "UMask=0077", f"ReadWritePaths={self.profile}"], env)
        self.start(self.proxy, None, None, self.root, [PROXY, "127.0.0.1:18765"],
                   ["PrivateNetwork=yes", "DynamicUser=yes", f"JoinsNamespaceOf={self.portal}.service",
                    f"After={self.portal}.service", f"BindsTo={self.portal}.service"],
                   sock=[f"ListenStream={self.gate}", "SocketUser=0", f"SocketGroup={GATE}",
                    "SocketMode=0660", "RemoveOnStop=yes"])
        self.wait(self.gate.is_socket)
        self.wait(lambda: Gateway(self.gate).call("/")[0] == 200)
        portal, proxy = self.pid(self.portal), self.pid(self.proxy)
        ns = os.readlink(f"/proc/{portal}/ns/net")
        require(ns == os.readlink(f"/proc/{proxy}/ns/net") and ns != os.readlink("/proc/self/ns/net"), "Network namespace")
        require(Path(f"/proc/{portal}").stat().st_uid == OWNER, "Wrong portal identity")
        require(not any(line.split()[1].endswith(":494D") for line in Path("/proc/net/tcp").read_text().splitlines()[1:]),
                "Host publishes 18765")
        gate_stat = self.gate.stat()
        require((gate_stat.st_uid, gate_stat.st_gid, stat.S_IMODE(gate_stat.st_mode)) == (0, GATE, 0o660), "Gateway socket")
        run_as(GATE, GATE, lambda: require(Gateway(self.gate).call("/")[0] == 200, "Gateway denied"))
        def denied():
            try:
                Gateway(self.gate).call("/")
            except PermissionError:
                return
            raise ValueError("Foreign gateway access")
        run_as(OTHER, OTHER, denied)
        rows = Path(f"/proc/{portal}/net/tcp").read_text().splitlines()[1:]
        require(not any(line.split()[1].endswith(":223D") for line in rows), "Port 8765 inside portal")
        require(any(line.split()[1].endswith(":494D") and line.split()[3] == "0A" for line in rows),
                "Missing isolated portal listener")
        require(self.local("/healthz")[0] == 200, "Main listener outside portal unavailable")
        def wrong_peer():
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(3)
                conn.connect(str(self.ops))
                require(conn.recv(1) == b"", "Foreign UID accepted")
        run_as(OTHER, OWNER, wrong_peer)
        print("PASS isolated portal, shared proxy namespace and gateway permissions")

    def run(self):
        self.setup()
        gateway = Gateway(self.gate)
        self.start_main(old=True)
        self.start_portal()
        gateway.login([("full", self.login), ("code", {"code": self.codes[0]}), ("pin", self.pin)])
        require(gateway.call("/api/snapshot")[0] == 200, "Old owner access")
        self.stop(self.proxy, self.portal, self.service)
        # A clean shutdown retains operations.lock. SIGTERM may also leave
        # operations.sock. Preserve the entire fixture and let bind_socket
        # validate and recover a stale socket on the next real start.
        suspended = self.root / "ops-suspended"
        original = self.ops.parent
        contents = {item.name: item.lstat().st_ino for item in original.iterdir()}
        require({"operations.lock"} <= contents.keys() <= {"operations.lock", "operations.sock"},
                "Unexpected owner socket directory")
        original.rename(suspended)
        try:
            self.start_main()
            require(self.local("/api/spend/operation?id=1")[0] == 200, "Local API without owner directory")
            require(not self.ops.exists(), "Unexpected owner socket")
        finally:
            self.stop(self.service)
            suspended.rename(original)
        require({item.name: item.lstat().st_ino for item in original.iterdir()} == contents, "Owner files changed")
        self.start_main()
        from portal_sync import packaged, reconcile

        revision = (ROOT / "REVISION").read_text().strip()
        target = packaged(ROOT, revision)
        target.pop("requirements.txt")
        previous = {name: data for name, data in self.old.items() if "/" in name}
        require(self.old["requirements.txt"] == self.new["requirements.txt"], "Review changed portal dependencies")
        reconcile(self.runtime, target, previous, lambda: None, lambda: None,
                  lambda files: verify_runtime(self.runtime, {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}))
        replace(self.runtime, {"spending.py": self.new["spending.py"]})
        verify_runtime(self.runtime, {name: hashlib.sha256(data).hexdigest() for name, data in self.new.items()})
        self.start_portal()
        gateway.token = ""
        require(gateway.call("/workspace")[0] == 303, "Anonymous workspace")
        require(gateway.call("/api/snapshot")[0] == 401, "Access before PIN")
        gateway.login([("pin", self.pin)])
        require(gateway.call("/api/snapshot")[0] == 200, "Dashboard after PIN")
        require(gateway.call("/api/bridge/job", {})[0] == 404, "Bridge exposed")
        require(gateway.call("/api/invest/replenishment", {"action": "confirm"})[0] == 403, "Trade enabled")
        require(gateway.call("/api/spend/operation", {"id": 1, "category": "Updated"})[0] == 200, "Write failed")
        require(gateway.call("/access/lock", {})[0] == 200 and gateway.call("/api/snapshot")[0] == 401, "Lock failed")
        gateway.login([("pin", self.pin)])
        require(json.loads(gateway.call("/api/spend/operation?id=1")[1])["localCategory"] == "Updated", "Lost category")
        require(gateway.call("/api/sync", {})[0] == 200, "Statement request")
        status, job = self.local("/api/bridge/job", {})
        require(status == 200 and job.get("id"), "Local synthetic export")
        active = export_state(self.database)
        self.stop(self.proxy, self.portal, self.service)
        apply_cycles(self.root, self.database, self.before)
        self.start_main()
        require(export_state(self.database) == active, "Active export changed on restart")
        require(rights(self.database) == self.before, "Database ACL drift on restart")
        require(self.local("/api/bridge/job", {}) == (200, {}), "Duplicate export after restart")
        status, result = self.local("/api/bridge/result", {"id": job["id"], "status": "login"})
        require(status == 200 and result["state"] == "login", "Original export lost after restart")
        print("PASS active export, heartbeat, no duplicate claim and completion after restart")
        self.start_portal()
        gateway.login([("pin", self.pin)])
        require(gateway.call("/api/snapshot")[0] == 200, "Restart after SIGTERM")
        self.stop(self.service)
        require(gateway.call("/api/snapshot")[0] == 503, "Channel still available")
        require(gateway.call("/access/overview")[0] == 404, "Legacy overview bypasses channel")
        def disabled():
            try:
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(3)
                    conn.connect(str(self.ops))
            except (ConnectionRefusedError, FileNotFoundError):
                return
            raise ValueError("Owner UID retains channel")
        run_as(OWNER, OWNER, disabled)
        self.stop(self.proxy, self.portal)
        for name in self.new.keys() - self.old.keys():
            (self.runtime / name).unlink()
        replace(self.runtime, self.old)
        verify_runtime(self.runtime, {name: hashlib.sha256(data).hexdigest() for name, data in self.old.items()})
        self.start_main(old=True)
        status, row = self.local("/api/spend/operation?id=1")
        require(status == 200 and row["localCategory"] == "Updated", "Previous server lost the change")
        self.start_portal()
        gateway.login([("pin", self.pin)])
        require(gateway.call("/access/overview")[0] == 404 and gateway.call("/api/snapshot")[0] == 200, "Old portal")
        require(installed(self.runtime) == self.old, "Unexpected files after rollback")
        require(self.inode == self.runtime.stat().st_ino and
                self.profile_inodes == {p.name: p.stat().st_ino for p in self.profile.iterdir()}, "Profile identity")
        require(rights(self.database) == self.before, "ACL after code rollback")
        require([rights(path) for path in (self.data.parent, self.data)] == self.directories, "Directory ACL drift")
        access(self.data, self.database)
        with closing(sqlite3.connect(self.database)) as db:
            require(db.execute("SELECT category FROM spending_operation_edit").fetchone()[0] == "Updated", "Lost write")
        print("PASS staged authentication, owner operation, restart, channel shutdown, both versions restored and retained write")


def main():
    check_environment()
    sys.path.insert(0, str(ROOT / "deploy" / "finance-hub"))
    with tempfile.TemporaryDirectory(prefix="finance-rehearsal-", dir="/run") as folder:
        lab = Lab(Path(folder))
        try:
            lab.run()
        finally:
            failed = sys.exc_info()[0] is not None
            try:
                lab.stop(lab.proxy, lab.portal, lab.service)
            except (OSError, subprocess.SubprocessError):
                print("Cleanup failed. Destroy the disposable VM.", file=sys.stderr)
                if not failed:
                    raise


if __name__ == "__main__":
    main()
