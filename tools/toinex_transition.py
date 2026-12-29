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


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def package(destination):
    subprocess.run([sys.executable, "-B", ROOT / "deploy/finance-hub/package_release.py", destination],
                   check=True, cwd=ROOT)


def stage_linux(destination):
    """Use the previous main tree, never the candidate's list of files or a historical pin."""
    import ast
    import re

    base = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD^1"], cwd=ROOT, text=True).strip()

    def source(name):
        return subprocess.check_output(["git", "show", base + ":" + name], cwd=ROOT)

    spec = ast.parse(source("deploy/finance-hub/package_release.py"))
    modules, = [ast.literal_eval(node.value) for node in spec.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "RUNTIME_MODULES" for t in node.targets)]
    if not all(re.fullmatch(r"[a-z_][a-z0-9_]*", name) for name in modules):
        raise ValueError("Invalid previous runtime")
    names = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", base, "--", "web", "toinex"],
                                    cwd=ROOT, text=True).splitlines()
    files = [name + ".py" for name in modules] + ["requirements.txt"]
    files += [name for name in names if re.fullmatch(
        r"(?:web/[a-zA-Z0-9_-]+\.(?:js|css|html|ico|ttf|txt)|toinex/[a-zA-Z0-9_-]+\.(?:py|html|css|js))", name)]
    previous = {name: source(name) for name in files}
    destination.mkdir()
    replace(destination, previous)
    verify_runtime(destination, {name: checksum(data) for name, data in previous.items()})


def portal_files(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes()
            for name in ("web", "toinex") for path in (folder / name).iterdir() if path.is_file()}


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
        previous = root / "previous"
        stage_linux(previous)
        old = portal_files(previous)
        expected = {name: checksum(data) for name, data in old.items()}
        replace(runtime, old)
        verify_runtime(runtime, expected)
        cookie = login(runtime, profile, {"now": NOW, "cookie": "", "steps": [
            {"login": LOGIN["login"], "password": LOGIN["password"]}, {"code": codes[0]}, {"pin": LOGIN["pin"]}]})
        session = {"now": NOW, "cookie": cookie, "steps": [{"pin": LOGIN["pin"]}]}
        state = {file.name: file.stat().st_ino for file in profile.iterdir()}
        release = root / "release"
        package(release)
        candidate = portal_files(release)
        verify_runtime(runtime, expected)
        backup = root / "backup"
        shutil.copytree(runtime, backup)
        for name in old.keys() - candidate.keys():
            (runtime / name).unlink()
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
        verify_runtime(backup, expected)
        for name in candidate.keys() - old.keys():
            (runtime / name).unlink()
        replace(runtime, {name: (backup / name).read_bytes() for name in old})
        verify_runtime(runtime, expected)
        assert login(runtime, profile, session) == cookie
        assert runtime.stat().st_ino == identity
        assert {file.name: file.stat().st_ino for file in profile.iterdir()} == state
        assert {file.relative_to(runtime).as_posix() for file in runtime.rglob("*") if file.is_file()} == old.keys()
        print("Old login → new PIN → restored PIN. Previous package, profile and runtime identity verified.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--stage-linux":
        stage_linux(Path(sys.argv[2]))
    else:
        (ROOT / ".tools").mkdir(exist_ok=True)
        main()
