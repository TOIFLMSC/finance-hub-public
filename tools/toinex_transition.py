"""Offline upgrade and rollback rehearsal. Only disposable copies, no service commands."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pyotp

from toinex.cli import load

ROOT = Path(__file__).resolve().parents[1]
BASE = "391386ecc5b5c7fb7e76ba112ce0a375feb535d4"


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def source(name):
    return subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)


def stage_linux(destination):
    """Extract just the previous runtime from its pinned Git tree for the disposable VM."""
    from runpy import run_path

    modules = run_path(str(ROOT / "deploy/finance-hub/package_release.py"))["RUNTIME_MODULES"]
    files = [name + ".py" for name in modules] + ["requirements.txt", "web/OFL.txt"]
    files += [file.relative_to(ROOT).as_posix() for file in (ROOT / "web").iterdir()
              if file.suffix in (".js", ".css", ".html", ".ico", ".ttf")]
    files += ["toinex/" + name for name in ("__init__.py", "access.css", "access.js", "auth.py", "cli.py",
                                           "index.html", "overview.py", "portal.py", "steps.py")]
    previous = {name: source(name) for name in files}
    destination.mkdir()
    replace(destination, previous)
    verify_runtime(destination, {name: checksum(data) for name, data in previous.items()})


def verify_runtime(folder, files):
    for name, digest in files.items():
        file = folder / name
        if not file.is_file() or file.is_symlink() or checksum(file.read_bytes()) != digest:
            raise ValueError("Runtime mismatch")


def replace(folder, files):
    for name, data in files.items():
        dest = folder / name
        dest.parent.mkdir(exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".new")
        with tmp.open("xb") as stream:
            stream.write(data)
        os.replace(tmp, dest)


def login(runtime, path, session):
    # Load each installed version independently. The test cookie travels only in the pipe.
    code = """
import sys, json
from toinex.cli import load
from toinex.steps import Steps
owner = load(sys.argv[1])
session = json.load(sys.stdin)
owner.clock = lambda: session["now"]
steps = Steps(owner)
cookie = session["cookie"]
flow = "0" * 64
address = "192.0.2.1"
state = steps.start(flow, cookie, address)
assert state["mode"] == ("pin" if cookie else "full")
for fields in session["steps"]:
    status, state, issued = steps.access(flow, state["step"], cookie, address, fields, "Synthetic")
    assert status == 200
owner.control(issued, state["window"], "check")
print(issued)
"""
    env = os.environ | {"PYTHONPATH": os.pathsep.join(str(Path(p).resolve()) for p in sys.path if p)}
    result = subprocess.run([sys.executable, "-B", "-c", code, str(path)], cwd=runtime, text=True, env=env,
                            input=json.dumps(session), capture_output=True, check=True, timeout=20)
    return result.stdout.strip()


def main():
    from pins import FILES

    from test_toinex import LOGIN, NOW

    with tempfile.TemporaryDirectory(dir=ROOT / ".tools") as temp:
        root = Path(temp)
        runtime = root / "app"
        runtime.mkdir()
        identity = runtime.stat().st_ino
        profile = root / "profile"
        profile.mkdir(mode=0o700)
        otp = pyotp.TOTP(pyotp.random_base32())
        owner = load(profile, create=True)
        owner.clock = lambda: NOW
        codes = owner.enroll(*LOGIN.values(), otp.secret, otp.at(NOW))
        old = {name: source(name) for name in FILES}
        replace(runtime, old)
        verify_runtime(runtime, FILES)
        cookie = login(runtime, profile, {"now": NOW, "cookie": "", "steps": [
            {"login": LOGIN["login"], "password": LOGIN["password"]}, {"code": codes[0]}, {"pin": LOGIN["pin"]}]})
        session = {"now": NOW, "cookie": cookie, "steps": [{"pin": LOGIN["pin"]}]}
        state = {file.name: file.stat().st_ino for file in profile.iterdir()}
        candidate = {}
        for folder in ("toinex", "web"):
            for file in (ROOT / folder).iterdir():
                if file.suffix not in (".py", ".js", ".css", ".html", ".ico", ".ttf", ".txt"):
                    continue
                name = file.relative_to(ROOT).as_posix()
                data = file.read_bytes()
                if file.suffix not in (".ttf", ".ico"):
                    data = data.replace(b"\r\n", b"\n")
                if folder == "web" and data != source(name):
                    raise ValueError("Changed original client")
                candidate[name] = data
        verify_runtime(runtime, FILES)
        backup = root / "backup"
        shutil.copytree(runtime, backup)
        replace(runtime, candidate)
        verify_runtime(runtime, {name: checksum(data) for name, data in candidate.items()})
        assert login(runtime, profile, session) == cookie
        # The rehearsal never starts a host-side channel. Assert the same fail-closed result
        # that the coordinator must verify before restarting the previous portal.
        from unittest.mock import patch

        from toinex import workspace
        from toinex.auth import Denied

        with patch.object(workspace, "SOCKET", str(root / "absent.sock")):
            try:
                workspace.execute("GET", "/api/snapshot", {})
            except Denied as error:
                assert error.status == 503
            else:
                raise ValueError("Owner channel still available")
        verify_runtime(backup, FILES)
        for name in candidate.keys() - old.keys():
            (runtime / name).unlink()
        replace(runtime, {name: (backup / name).read_bytes() for name in old})
        verify_runtime(runtime, FILES)
        assert login(runtime, profile, session) == cookie
        assert runtime.stat().st_ino == identity
        assert {file.name: file.stat().st_ino for file in profile.iterdir()} == state
        assert {file.relative_to(runtime).as_posix() for file in runtime.rglob("*") if file.is_file()} == old.keys()
        print("Old login → new PIN → restored PIN. Original pins, profile and runtime identity verified.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--stage-linux":
        stage_linux(Path(sys.argv[2]))
    else:
        sys.path.insert(0, str(ROOT.parent / "finance-release-01"))
        main()
