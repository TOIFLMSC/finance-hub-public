"""Local-only browser smoke test. The temporary listener and all data die with the run."""
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pyotp

from test_toinex import HOST, LOGIN, NOW, fixture
from toinex.cli import load
from toinex.portal import Handler, Portal

ROOT = Path(__file__).resolve().parents[1]


class LocalProxy(Handler):
    """Simulate the loopback gateway for a disposable browser using HTTP on localhost."""
    def validate(self):
        local = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get_all("Host") == [local]:
            self.headers.replace_header("Host", self.server.host)
        if self.headers.get_all("Origin") == ["http://" + local]:
            self.headers.replace_header("Origin", self.server.origin)
        self.headers["X-Forwarded-Host"] = self.server.host
        self.headers["X-Forwarded-Proto"] = "https"
        self.headers["X-Forwarded-For"] = self.client_address[0]
        super().validate()


def main():
    (ROOT / ".tools").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".tools") as folder:
        root = Path(folder)
        database = root / "finance.sqlite3"
        fixture(database)
        owner = load(root, create=True)
        owner.clock = lambda: NOW
        otp = pyotp.TOTP(pyotp.random_base32())
        codes = owner.enroll(*LOGIN.values(), otp.secret, otp.at(NOW))
        with Portal(owner, database, port=0, host=HOST) as server:
            server.RequestHandlerClass = LocalProxy
            local_url = f"http://127.0.0.1:{server.server_port}"
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                env = os.environ | {"TMP": folder, "TEMP": folder, "TMPDIR": folder}
                subprocess.run(["node", ROOT / "tools/toinex_browser.mjs", local_url],
                               input="\n".join(codes), text=True, check=True, env=env, timeout=300)
            finally:
                server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
