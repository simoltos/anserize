"""Find the Firefox profiles for the current desktop user."""

# MIT License
#
# Copyright (c) Simone Laricchiuta
# Copyright (c) David Heinemeier Hansson
# Copyright (c) 2026 Anton Hvornum
#
# Permission is hereby granted, free of charge, to any person obtaining
# a copy of this software and associated documentation files (the
# "Software"), to deal in the Software without restriction, including
# without limitation the rights to use, copy, modify, merge, publish,
# distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so, subject to
# the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

import configparser
import os
from pathlib import Path
import subprocess
import tempfile


def profile_roots():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (config / "mozilla/firefox", Path.home() / ".mozilla/firefox")


def default_profile():
    for root in profile_roots():
        ini = configparser.RawConfigParser()
        if not ini.read(root / "profiles.ini"):
            continue
        installs = {
            root / ini[s]["Default"]
            for s in ini.sections()
            if s.startswith("Install") and ini[s].get("Default")
        }
        if len(installs) == 1:
            return installs.pop()
        for path in sorted(installs):
            info = configparser.RawConfigParser()
            info.read(path / "compatibility.ini")
            if (
                info.get("Compatibility", "LastPlatformDir", fallback="")
                == "/usr/lib/firefox"
            ):
                return path
        for s in ini.sections():
            if s.startswith("Profile") and ini[s].get("Default") == "1":
                return root / ini[s]["Path"]
    return None


def ensure_profile():
    if not any((p / "profiles.ini").exists() for p in profile_roots()):
        # Let Firefox select the default profile for this installation.
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(
                [
                    "firefox",
                    "--headless",
                    "--screenshot",
                    temp + "/blank.png",
                    "about:blank",
                ],
                check=True,
                timeout=60,
                env={**os.environ, "XDG_RUNTIME_DIR": temp},
            )


def named_profiles():
    profiles = {}
    for root in profile_roots():
        ini = configparser.RawConfigParser()
        ini.read(root / "profiles.ini")
        for section in ini.sections():
            if section.startswith("Profile") and ini[section].get("Name") and ini[section].get("Path"):
                path = (root / ini[section]["Path"]).resolve()
                if path.is_dir():
                    profiles.setdefault(ini[section]["Name"], set()).add(path)
    return profiles
