"""Verify that the packaged Linux release starts after staging and cleanup."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from adapter import migrate, stage, take_snapshot, verify


def available_port():
    with socket.socket() as service:
        service.bind(("127.0.0.1", 0))
        return service.getsockname()[1]


def get(url):
    with urlopen(url, timeout=1) as response:
        return response.read()


def check(source, revision):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        staged = shutil.copytree(source, root / "incoming")
        stage(staged)
        release = staged.rename(root / revision)
        shutil.rmtree(release / "install-inputs")
        data = root / "data"
        data.mkdir()
        take_snapshot(root / "absent", data)
        migrate(release, data)
        verify(data)
        base = f"http://127.0.0.1:{available_port()}"
        env = os.environ | {"PULL_CD_DATA": str(data), "PULL_CD_HEALTH_URL": base + "/healthz",
                           "PULL_CD_REVISION": revision}
        adapter = Path(__file__).with_name("adapter.py")
        with subprocess.Popen([sys.executable, adapter, "start", release], env=env) as server:
            try:
                running = time.monotonic() + 15
                while True:
                    try:
                        health = json.loads(get(base + "/healthz"))
                        break
                    except URLError:
                        if server.poll() is not None or time.monotonic() >= running:
                            raise
                        time.sleep(.15)
                if health != {"status":"ok", "revision":revision}:
                    raise ValueError("unexpected Finance Hub health response")
                if b"Finance Hub" not in get(base + "/"):
                    raise ValueError("missing Finance Hub index")
                for asset in (release / "web").iterdir():
                    if asset.is_file() and asset.name != "index.html" and not get(base + "/" + asset.name):
                        raise ValueError(f"empty asset: {asset.name}")
                if "operations" not in json.loads(get(base + "/api/snapshot")):
                    raise ValueError("invalid read API response")
            finally:
                if server.poll() is None:
                    server.terminate()
                    server.wait(timeout=10)


if __name__ == "__main__":
    check(Path(sys.argv[1]), sys.argv[2])
