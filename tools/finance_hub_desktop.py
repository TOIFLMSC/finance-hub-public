"""Loopback tunnel and CSV relay for a locally authenticated SSH transport."""

import json
import re
import select
import socketserver
import threading
import webbrowser
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from finance_hub import BRIDGE_ORIGIN
from sync_service import SyncService, downloads_folder

HOST = "127.0.0.1"
PORT = 8765
UPLOAD_PORT = 8766


class Tunnel(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def forward_handler(transport):
    class Forward(socketserver.BaseRequestHandler):
        def handle(self):
            with transport().open_channel("direct-tcpip", (HOST, PORT), self.client_address, timeout=10) as channel:
                peers = {channel: self.request, self.request: channel}
                while True:
                    ready, _, _ = select.select(list(peers), [], [], 30)
                    for endpoint in ready:
                        chunk = endpoint.recv(65536)
                        if not chunk:
                            return
                        peers[endpoint].sendall(chunk)

    return Forward


class Upload(BaseHTTPRequestHandler):
    def send_status(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != "/upload":
            return self.send_status(404)
        if self.headers.get("Host") != f"{HOST}:{UPLOAD_PORT}" or self.headers.get("Origin") != BRIDGE_ORIGIN:
            return self.send_status(403)
        try:
            self.connection.settimeout(8)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2048 or self.headers.get_content_type() != "application/json":
                return self.send_status(400)
            data = json.loads(self.rfile.read(size))
            job = data.get("id", "") if isinstance(data, dict) else ""
            if not isinstance(job, str) or not re.fullmatch(r"[a-f0-9]{32}", job):
                return self.send_status(400)
            if data.get("status") != "downloaded" or data.get("filename") != job + ".csv":
                return self.send_status(400)
            target = self.server.downloads.resolve() / "FinanceHub" / (job + ".csv")
            if target.resolve(strict=True) != target or not target.is_file():
                return self.send_status(400)
            blob = SyncService._read_download(target)
        except (ValueError, FileNotFoundError):
            return self.send_status(400)
        except OSError:
            return self.send_status(503)
        connection = HTTPConnection(HOST, PORT, timeout=12)
        try:
            connection.request("POST", "/api/bridge/upload", blob,
                               {"Origin": BRIDGE_ORIGIN, "Content-Type": "text/csv", "X-Finance-Hub-Job": job})
            upstream = connection.getresponse()
            payload = upstream.read(65536)
            status = upstream.status
            if status == 200 and json.loads(payload).get("uploadReceived") is True:
                target.unlink(missing_ok=True)
            return self.send_status(status if status in {200, 400, 409} else 503)
        except (HTTPException, OSError, ValueError):
            return self.send_status(503)
        finally:
            connection.close()

    def log_message(self, _format, *_args):
        pass


def relay_server(downloads):
    relay = ThreadingHTTPServer((HOST, UPLOAD_PORT), Upload)
    relay.downloads = downloads if downloads is not None else downloads_folder()
    return relay


def run(transport, *, downloads=None):
    with (Tunnel((HOST, PORT), forward_handler(transport)) as tunnel,
          relay_server(downloads) as relay):
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        try:
            webbrowser.open(f"http://{HOST}:{PORT}/")
            tunnel.serve_forever()
        finally:
            relay.shutdown()


if __name__ == "__main__":
    with relay_server(None) as server:
        server.serve_forever()
