"""Reconcile both Finance Hub clients after a successful Pull CD poll. Linux only.

Run as a restricted oneshot or in an attended release window. Never execute or import the downloaded package
in this process. No controller, database, credentials or proxy configuration writes.
"""
import base64
import hashlib
import http.client
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

CD = Path("/var/lib/pull-cd-finance-hub")
SITE = Path("/opt/finance-toinex")
GATE = Path("/run/finance-toinex.sock")
OPS = Path("/run/finance-hub-owner/operations.sock")
PORTAL = "finance-toinex.service"
FILE = re.compile(r"(?:toinex/[a-zA-Z0-9_-]+\.(?:js|css|html|py)|web/[a-zA-Z0-9_-]+\.(?:js|css|html|ico|ttf|txt))")
REQUIRED = {"toinex/portal.py", "toinex/auth.py", "toinex/access.js", "toinex/index.html",
            "toinex/workspace.js", "web/index.html", "web/app.js", "web/favicon.ico"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def packaged(release, revision):
    require(re.fullmatch("[a-f0-9]{40}", revision), "invalid release SHA")
    require(release.resolve(strict=True) == release, "indirect release")
    manifest = release / "SHA256SUMS"
    require(not manifest.is_symlink() and manifest.is_file(), "missing release manifest")
    files = {}
    for row in manifest.read_text("ascii").splitlines():
        expected, sep, name = row.partition("  ./")
        require(sep and re.fullmatch("[a-f0-9]{64}", expected), "invalid manifest")
        if name not in {"REVISION", "requirements.txt"} and not name.startswith(("toinex/", "web/")):
            continue
        require(name not in files and (name in {"REVISION", "requirements.txt"} or FILE.fullmatch(name)),
                "unsupported or duplicate portal file")
        path = release / name
        require(path.resolve(strict=True) == path and path.is_file(), "indirect release file")
        data = path.read_bytes()
        require(digest(data) == expected, "portal digest mismatch")
        files[name] = data
    require(files.pop("REVISION").decode("ascii").strip() == revision, "wrong release")
    require(REQUIRED <= files.keys(), "missing portal files")
    return files


def assets(files):
    return {("/" if name == "toinex/index.html" else "/" + name.split("/")[1]): data
            for name, data in files.items() if FILE.fullmatch(name)
            and name != "web/index.html" and not name.endswith((".py", ".txt"))}


def installed(site):
    result = {}
    for directory in (site, site / "toinex", site / "web"):
        require(directory.resolve(strict=True) == directory and directory.is_dir(), "indirect runtime")
        if sys.platform == "linux":
            info = directory.stat()
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "unsafe runtime directory")
        if directory == site:
            continue
        for path in directory.iterdir():
            name = path.relative_to(site).as_posix()
            require(FILE.fullmatch(name) and not path.is_symlink() and path.is_file(), "unknown runtime file")
            if sys.platform == "linux":
                info = path.stat()
                require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "unsafe runtime file")
            result[name] = path.read_bytes()
    return result


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            if sys.platform == "linux":
                info = path.stat()
                os.fchown(stream.fileno(), info.st_uid, info.st_gid)
                os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
                for attribute in os.listxattr(path):
                    if attribute == "system.posix_acl_access":
                        os.setxattr(temp, attribute, os.getxattr(path, attribute))
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temp, path)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)


def reconcile(site, target, previous, stop, start, verify):
    """Only manage previously installed files. A new layout or runtime needs a reviewed migration."""
    current = installed(site)
    require(current.keys() == target.keys(), "portal layout change requires coordinated deployment")
    if current == target:
        verify(target)
        return False
    require(current == previous, "portal differs from both approved releases")
    changed = [name for name in target if current[name] != target[name]]
    # A single, dynamically read asset can be swapped without invalidating unlocked windows.
    restart = len(changed) > 1 or changed[0].endswith(".py")
    if restart:
        stop()
    try:
        for name in changed:
            atomic(site / name, target[name])
        require(installed(site) == target, "post-install mismatch")
        if restart:
            start()
        verify(target)
    except Exception:
        if restart:
            stop()
        for name in changed:
            atomic(site / name, current[name])
        require(installed(site) == current, "portal rollback mismatch")
        if restart:
            start()
        verify(current)
        raise
    return True


def response(host, path, *, public=False, origin=None):
    headers = {"Host": host, "X-Finance": "1"}
    if origin:
        headers["Origin"] = origin
    if public:
        client = http.client.HTTPSConnection(host, timeout=5)
    else:
        headers.update({"X-Forwarded-Host": host, "X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.1"})
        client = http.client.HTTPConnection("localhost", timeout=3)
    with closing(client):
        if not public:
            client.sock = socket.socket(socket.AF_UNIX)
            client.sock.settimeout(3)
            client.sock.connect(str(GATE))
        client.request("GET", path, headers=headers)
        reply = client.getresponse()
        return reply.status, reply.read(16 * 1024 * 1024)


def check(host, files, *, public=False):
    for path, data in assets(files).items():
        require(response(host, path, public=public) == (200, data), f"mismatched response: {path}")
    require(response(host, "/api/snapshot", public=public)[0] == 401, "anonymous read allowed")
    require(response(host, "/", public=public, origin="https://wrong.invalid")[0] == 403, "foreign origin allowed")



def systemctl(*args):
    return subprocess.check_output(["/usr/bin/systemctl", "--no-ask-password", *args],
                                   text=True, timeout=45).strip()


def ready(host, files):
    deadline = time.monotonic() + 15
    while True:
        try:
            check(host, files)
            return
        except (OSError, http.client.HTTPException, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.3)


REVIEWED = Path(__file__).resolve().parents[1] / "pull-cd/controller.py"


def guarded_poll(revision, *, controller=Path("/usr/local/lib/pull-cd/finance-hub/controller.py"),
                 reviewed=REVIEWED,
                 marker=Path("/run/finance-hub-release/requested")):
    """Do not start a timer's ordinary unpinned poll from the coordinated release command."""
    require(re.fullmatch("[0-9a-f]{40}", revision), "invalid requested SHA")
    unit = "pull-cd-deploy@finance-hub.service"
    require(not controller.is_symlink() and controller.read_bytes() == reviewed.read_bytes(),
            "installed controller needs the reviewed release guard")
    command = systemctl("show", "-p", "ExecStart", "--value", unit)
    require(f"argv[]=/usr/bin/python3 -B {controller} /etc/pull-cd/finance-hub/project.json poll ;" in command,
            "unexpected deploy service")
    require(systemctl("show", "-p", "ActiveState", "--value", unit) in {"inactive", "failed"},
            "controller already running")
    with marker.open("x", encoding="ascii") as stream:
        stream.write(revision + "\n")
        stream.flush()
        marker.chmod(0o644)
    try:
        subprocess.run(["/usr/bin/systemctl", "--no-ask-password", "start", unit], check=True, timeout=1900)
    finally:
        marker.unlink(missing_ok=True)


def deploy(mode, revision, release, site, poll, admitted, stop, start, local, public):
    # The coordinator provides a separately verified, unpacked CI artifact, outside CD state.
    target = packaged(release, revision)
    require(target.pop("requirements.txt") == (site / "requirements.txt").read_bytes(),
            "portal dependencies require review")
    before = installed(site)
    require(before.keys() == target.keys(), "portal layout change requires coordinated deployment")
    if mode == "--deploy":
        with admitted(None) as (current, live, previous):
            require(before == live or (current == revision and before == previous),
                    "unrecognized portal changes before poll")
        if current != revision:
            poll()
    with admitted(revision) as (current, live, previous):
        require(current == revision and live == target, "Pull CD and approved CI artifact differ")
        require(installed(site) == before, "portal changed during delivery")
        if before != target:
            require(mode == "--deploy", "portal update pending")
            reconcile(site, target, previous, stop, start, local)
        else:
            local(target)
        public(target)


def automatic(feed, unpack, state, receipt, deliver, recover):
    """Independently validate a successful main artifact before authorizing the regular poll."""
    live = state["live"]
    require(re.fullmatch("[a-f0-9]{40}", live), "missing current revision")
    if state["phase"] != "idle":
        # Only the existing controller can finish an interrupted journal transition.
        require(state["phase"] != "blocked", "controller requires operator recovery")
        recover(live)
        return
    sha = feed.tip()
    last = receipt.read_text("ascii").strip() if receipt.is_file() else None
    if last == live == sha:
        print("Already verified", live)
        return
    # A previous poll may already have admitted B while the portal is still A.
    # Finish B from its own successful push before C can prune A or overwrite previous.
    repair = last != live and live != sha
    if repair:
        sha = live
    if sha == state.get("rejected"):
        raise ValueError("rejected revision requires a new release")
    artifact = feed.artifact(sha)
    if artifact is None:
        print("Waiting for completed push CI", sha)
        return
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        source = root / "candidate"
        archive = feed.download(artifact, root)
        unpack(archive, source, sha)
        if not repair:
            require(feed.tip() == sha, "main advanced during download")
        deliver(sha, source, repair)
    temp = receipt.with_suffix(".next")
    temp.write_text(sha + "\n", encoding="ascii")
    os.replace(temp, receipt)
    print("Verified server, socket and HTTPS", sha)


def main():
    import fcntl
    import grp
    import pwd
    from contextlib import contextmanager

    account = "pcd-finance-hub"
    if sys.argv[1] == "--read":
        require(os.getuid() == pwd.getpwnam(account).pw_uid, "unexpected reader identity")
        sha = sys.argv[2]
        files = packaged(CD / "releases" / sha, sha)
        print(json.dumps({name: base64.b64encode(data).decode("ascii") for name, data in files.items()}))
        return

    def load(sha):
        require(re.fullmatch("[a-f0-9]{40}", sha), "invalid release SHA")
        payload = subprocess.check_output(
            ["/usr/bin/python3", "-I", "-B", __file__, "--read", sha],
            user=account, group=account, extra_groups=[], env={}, timeout=30,
        )
        files = {name: base64.b64decode(data, validate=True) for name, data in json.loads(payload).items()}
        require(files.pop("requirements.txt") == (SITE / "requirements.txt").read_bytes(),
                "portal dependencies require review")
        return files

    def read_state():
        return json.loads(subprocess.check_output(
            ["/usr/bin/cat", CD / "state.json"], user=account, group=account, extra_groups=[], env={}, timeout=5))

    if sys.argv[1] == "--auto":
        mode, host, gateway, proxy = sys.argv[1:]
    else:
        mode, revision, source, host, gateway, proxy = sys.argv[1:]
    require(mode in {"--deploy", "--check", "--auto"} and re.fullmatch(r"[a-z0-9.-]+", host)
            and re.fullmatch(r"finance-toinex(?:-[a-z0-9-]+)?\.socket", gateway)
            and re.fullmatch(r"finance-toinex-[a-z0-9-]+\.service", proxy), "invalid settings")
    require(os.getuid() == 0 and sys.flags.isolated, "use root-owned isolated Python")
    units = [PORTAL, gateway, proxy]

    def preflight():
        require(Path("/etc/finance-toinex/enabled").is_file(), "portal disabled")
        for unit in units:
            systemctl("is-active", "--quiet", unit)
        for path, user, group in ((GATE, "root", "caddy"), (OPS, "pca-finance-hub", "finance-toinex")):
            info = path.lstat()
            require(stat.S_ISSOCK(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o660
                    and info.st_uid == pwd.getpwnam(user).pw_uid and info.st_gid == grp.getgrnam(group).gr_gid,
                    "socket identity mismatch")

    @contextmanager
    def admitted(expected):
        with os.fdopen(os.open(CD / "lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = read_state()
            live = state["live"]
            require(state["phase"] == "idle" and (expected is None or live == expected), "controller not idle at requested SHA")
            with closing(http.client.HTTPConnection("127.0.0.1", 8765, timeout=3)) as app:
                app.request("GET", "/healthz")
                reply = app.getresponse()
                require(reply.status == 200 and json.loads(reply.read(4096)) == {"status": "ok", "revision": live},
                        "main service mismatch")
            preflight()
            files = load(live)
            yield live, files, load(state["previous"]) if installed(SITE) != files else None

    def public(files):
        check(host, files, public=True)
        preflight()

    def deliver(sha, candidate, repair=False):
        preflight()
        if repair:
            require(read_state()["live"] == sha, "admitted revision changed during recovery")
        def poll():
            require(not repair, "repair must not deploy")
            guarded_poll(sha)

        deploy("--check" if mode == "--check" else "--deploy", sha, candidate, SITE, poll, admitted,
               lambda: systemctl("stop", *reversed(units)),
               lambda: systemctl("start", *units), lambda files: ready(host, files), public)
        print("Finance Hub portal verified", sha)

    if mode == "--auto":
        # This directory is installed and maintained by the administrator, never by Pull CD.
        sys.path.insert(0, str(REVIEWED.parent))
        from pull_release import GitHub, unpack

        token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "github-token").read_text().strip()
        feed = GitHub("TOIFLMSC/finance-hub-public", "main", "ci.yml", "finance-hub", token)
        automatic(feed, unpack, read_state(), Path("/var/lib/finance-hub-release/verified"), deliver, guarded_poll)
    else:
        deliver(revision, Path(source))


if __name__ == "__main__":
    main()
