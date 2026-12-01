"""Manage signed extensions with Firefox's local WebDriver BiDi session."""

from contextlib import contextmanager
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time

import gi

gi.require_version("Soup", "3.0")
from gi.repository import GLib, Soup


class FirefoxSession:
    def __init__(self, address):
        self.socket = None
        self.error = None
        self.reply = None
        self.number = 0
        self.client = Soup.Session()
        message = Soup.Message.new("GET", address + "/session")
        self.client.websocket_connect_async(message, None, None, 0, None, self.connected)
        self.wait(lambda: self.socket is not None)

    def connected(self, client, result):
        try:
            self.socket = client.websocket_connect_finish(result)
            self.socket.connect("message", self.message)
            self.socket.connect("closed", self.closed)
        except GLib.Error as exc:
            self.error = str(exc)

    def closed(self, connection):
        self.error = "Firefox closed its WebDriver connection."

    def message(self, connection, kind, data):
        reply = json.loads(data.get_data())
        if reply.get("id") == self.number:
            self.reply = reply

    def wait(self, ready):
        deadline = time.monotonic() + 40
        context = GLib.MainContext.default()
        while not ready():
            if self.error:
                raise RuntimeError(self.error)
            if time.monotonic() >= deadline:
                raise TimeoutError("Firefox did not complete the extension operation.")
            if not context.iteration(False):
                time.sleep(0.02)

    def command(self, method, **params):
        self.number += 1
        self.reply = None
        self.socket.send_text(json.dumps({"id": self.number, "method": method, "params": params}))
        self.wait(lambda: self.reply is not None)
        if self.reply["type"] != "success":
            raise ValueError(f"{method}: {self.reply.get('message', self.reply['type'])}")
        return self.reply["result"]


@contextmanager
def open_profile(profile):
    # Firefox owns the write lock for the entire browser session.
    with (profile / ".parentlock").open("a") as lock:
        try:
            fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Close Firefox for this profile and apply again: {profile}") from None

    with tempfile.TemporaryDirectory() as runtime, tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            ["firefox", "--headless", "--no-remote", "--new-instance", "--profile", profile,
             "--remote-debugging-port", "0", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            env={**os.environ, "XDG_RUNTIME_DIR": runtime},
        )
        try:
            deadline = time.monotonic() + 40
            while process.poll() is None and time.monotonic() < deadline:
                output = os.pread(log.fileno(), 65536, 0)
                address = re.search(rb"WebDriver BiDi listening on (ws://127\.0\.0\.1:[0-9]+)", output)
                if address:
                    break
                time.sleep(0.1)
            else:
                raise ValueError(f"Cannot start Firefox for {profile}. Close this profile and try again.")
            session = FirefoxSession(address[1].decode())
            session.command("session.new", capabilities={})
            try:
                yield session
            finally:
                session.command("browser.close")
                process.wait(timeout=30)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
