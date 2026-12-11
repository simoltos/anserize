"""Record command output while preserving terminal formatting and the caller's controlling tty."""

from contextlib import ExitStack
import errno
import os
import selectors
import signal
import subprocess
import sys
import termios


def forward(fd, data):
    remaining = memoryview(data)
    while remaining:
        try:
            written = os.write(fd, remaining)
        except OSError:
            # A closed display must not stop the update or its transcript.
            return False
        remaining = remaining[written:]
    return True


def run_recorded(argv, log, *, stderr_only=False, **options):
    streams = {"stderr": sys.stderr.fileno()}
    if stderr_only:
        options["stdout"] = sys.stdout.fileno()
    else:
        streams["stdout"] = sys.stdout.fileno()
        if os.path.samestat(os.fstat(streams["stdout"]), os.fstat(streams["stderr"])):
            del streams["stderr"]
            options["stderr"] = subprocess.STDOUT

    with ExitStack() as processes, ExitStack() as readers, ExitStack() as writers:
        ready = readers.enter_context(selectors.DefaultSelector())
        terminals = {}
        for name, dest in streams.items():
            tty = os.isatty(dest)
            source, writer = os.openpty() if tty else os.pipe()
            readers.callback(os.close, source)
            writers.callback(os.close, writer)
            if tty:
                # The actual terminal processes newlines when we forward them.
                # Use the pty for output only. sudo still sees the original tty.
                attrs = termios.tcgetattr(dest)
                attrs[1] &= ~termios.OPOST
                termios.tcsetattr(writer, termios.TCSANOW, attrs)
                terminals[source] = dest
            ready.register(source, selectors.EVENT_READ, dest)
            options[name] = writer

        def resize(*_):
            for source, dest in terminals.items():
                try:
                    termios.tcsetwinsize(source, termios.tcgetwinsize(dest))
                except (OSError, termios.error):
                    pass  # The caller may have disconnected.

        if terminals:
            previous = signal.signal(signal.SIGWINCH, resize)
            readers.callback(signal.signal, signal.SIGWINCH, previous)
            resize()

        proc = processes.enter_context(subprocess.Popen(argv, **options))
        writers.close()
        disconnected = set()
        while ready.get_map():
            done = proc.poll() is not None
            events = ready.select(0 if done else 0.1)
            if done and not events:
                # A background service can inherit the output descriptors.
                break
            for key, _ in events:
                try:
                    data = os.read(key.fd, 65536)
                except OSError as error:
                    if error.errno != errno.EIO or key.fd not in terminals:
                        raise
                    data = b""  # Linux pty EOF.
                if not data:
                    ready.unregister(key.fd)
                    continue
                log.write(data)
                log.flush()
                if key.data not in disconnected and not forward(key.data, data):
                    disconnected.add(key.data)
        return subprocess.CompletedProcess(argv, proc.wait())
