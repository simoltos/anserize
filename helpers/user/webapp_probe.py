"""Verify the installed web-app launcher against a private HTTP endpoint."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import secrets
import signal
import subprocess
import time


def verify():
    if os.geteuid() == 0 or not Path("/run/anser-trial").is_dir():
        raise ValueError("The browser check requires the private user session.")
    token = "/" + secrets.token_hex(16)
    received = False

    class Probe(BaseHTTPRequestHandler):
        def do_GET(self):
            nonlocal received
            if self.path == token and "Firefox/" in self.headers.get("User-Agent", ""):
                received = True
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Probe) as server:
        server.timeout = 0.5
        url = f"http://127.0.0.1:{server.server_port}{token}"
        browser = subprocess.Popen(["/usr/bin/omarchy-launch-webapp", url], start_new_session=True,
                                   env=dict(os.environ, MOZ_HEADLESS="1"), stdin=subprocess.DEVNULL)
        try:
            until = time.monotonic() + 40
            while not received and time.monotonic() < until:
                server.handle_request()
                if browser.poll() not in (0, None):
                    break
            if not received:
                raise ValueError("Firefox did not open the URL passed to omarchy-launch-webapp.")
        finally:
            try:
                os.killpg(browser.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            browser.wait()
