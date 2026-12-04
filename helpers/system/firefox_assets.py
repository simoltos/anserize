"""Resolve Firefox add-ons and their system components before changing profiles."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile, BadZipFile
import tarfile
from urllib.parse import quote, urlsplit

from manage import write

LOCAL = Path("/usr/share/anser/firefox-addons")
CACHE = Path("/var/cache/anser/firefox-addons")
MEDIA_CACHE = Path("/mnt/anserize-cache")
OMARCHY = Path("/usr/share/omarchy")
HOSTS = Path("/usr/lib/mozilla/native-messaging-hosts")
OMAFOX = Path("/usr/lib/anser/omafox-1.2.1")
OMAFOX_URL = "https://codeload.github.com/cover/omafox/tar.gz/refs/tags/v1.2.1"
OMAFOX_HASH = "d26d5f4d6dafc91c10ba197a36e1a3b586815054025002bd2581c0a564c8fab5"
NATIVE = {
    "local:copy-url": ("com.omarchy.copy_url", "omarchy-chromium-copy-url-host"),
    "local:yt-dlp": ("com.omarchy.ytdlp", "omarchy-chromium-ytdlp-host"),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(url, output):
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                    "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "8",
                    "--retry", "1", "--max-time", "120", "--output", output, url], check=True)


def check_xpi(path, expected, require_id=False):
    try:
        with ZipFile(path) as xpi:
            manifest = json.loads(xpi.read("manifest.json"))
            gecko = manifest.get("browser_specific_settings", manifest.get("applications", {}))
            extension_id = gecko.get("gecko", {}).get("id")
            if (extension_id or require_id) and extension_id != expected:
                raise ValueError(f"Unexpected extension ID {extension_id} in {path}.")
            if not {"META-INF/cose.sig", "META-INF/mozilla.rsa"}.intersection(xpi.namelist()):
                raise ValueError(f"Missing Firefox signature in {path}.")
    except (BadZipFile, KeyError) as error:
        raise ValueError(f"Invalid extension archive: {path}") from error
    # Firefox verifies the Mozilla signature during permanent installation.
    return {"id": expected, "path": str(path)}


def saved_release(directory):
    record = directory / "release.json"
    if record.is_file():
        try:
            value = json.loads(record.read_text())
            checksum = value["sha256"]
        except (ValueError, KeyError, TypeError):
            return None
        if (isinstance(checksum, str) and len(checksum) == 64 and isinstance(value.get("id"), str)
                and all(c in "0123456789abcdef" for c in checksum)):
            path = directory / (checksum + ".xpi")
            if path.is_file() and digest(path) == checksum:
                return value, path
    return None


def store_release(directory, release, source):
    directory.mkdir(parents=True, exist_ok=True)
    if directory.parent == LOCAL / "amo":
        directory.parent.chmod(0o755)
        directory.chmod(0o755)
    path = directory / (release["sha256"] + ".xpi")
    write(path, source.read_bytes(), 0o644)
    write(directory / "release.json", json.dumps(release) + "\n", 0o644)
    return path


def amo(slug, apply, home):
    directory = LOCAL / "amo" / slug
    cached = saved_release(directory)
    if home is not None and not cached:
        directory = home / ".cache/anser/firefox-addons" / slug
        cached = saved_release(directory)
    if cached:
        release, path = cached
        return check_xpi(path, release["id"])
    if not apply:
        return {"id": None, "path": None}
    shared = MEDIA_CACHE / "firefox-addons" / slug if MEDIA_CACHE.is_mount() else None
    cached = saved_release(shared) if shared else None
    with tempfile.TemporaryDirectory() as work:
        if cached:
            release, xpi = cached
        else:
            info = Path(work) / "addon.json"
            fetch("https://addons.mozilla.org/api/v5/addons/addon/" + quote(slug, safe="") + "/", info)
            addon = json.loads(info.read_text())
            if addon["type"] != "extension":
                raise ValueError(f"Unsupported Firefox add-on type for {slug}.")
            file = addon["current_version"]["file"]
            checksum = file["hash"].removeprefix("sha256:")
            url = urlsplit(file["url"])
            if url.scheme != "https" or url.hostname != "addons.mozilla.org":
                raise ValueError(f"Invalid Mozilla download URL for {slug}.")
            xpi = Path(work) / "download.xpi"
            fetch(file["url"], xpi)
            if digest(xpi) != checksum:
                raise ValueError(f"Incorrect Mozilla checksum for {slug}.")
            release = {"id": addon["guid"], "sha256": checksum}
            check_xpi(xpi, release["id"])
            if shared:
                store_release(shared, release, xpi)
        path = store_release(directory, release, xpi)
    return check_xpi(path, release["id"])


def omafox_path(home):
    return OMAFOX if home is None or OMAFOX.is_dir() else home / ".local/share/anser" / OMAFOX.name


def omafox_runtime(home):
    runtime = omafox_path(home)
    if runtime.is_dir():
        return runtime
    cache = home / ".cache/anser/firefox-addons" if home is not None else CACHE
    if home is None and MEDIA_CACHE.is_mount():
        cache = MEDIA_CACHE / "firefox-addons"
    cache.mkdir(parents=True, exist_ok=True)
    runtime.parent.mkdir(parents=True, exist_ok=True)
    source = cache / (OMAFOX_HASH + ".tar.gz")
    with tempfile.TemporaryDirectory(dir=runtime.parent) as temp:
        stage = Path(temp)
        if not source.is_file() or digest(source) != OMAFOX_HASH:
            download = stage / "source.tar.gz"
            fetch(OMAFOX_URL, download)
            if digest(download) != OMAFOX_HASH:
                raise ValueError("The Omafox source failed its checksum check.")
            write(source, download.read_bytes(), 0o644)
        with tarfile.open(source) as archive:
            for name in ("omarchy/omafox-native-host.c", "omarchy/omafox", "packaging/omafox-hook", "LICENSE"):
                with archive.extractfile("omafox-1.2.1/" + name) as stream:
                    (stage / Path(name).name).write_bytes(stream.read())
        subprocess.run(["cc", "-std=c17", "-O2", "omafox-native-host.c", "-o", "omafox-native-host"],
                       cwd=stage, check=True)
        (stage / "omafox-native-host.c").unlink()
        (stage / "source.tar.gz").unlink(missing_ok=True)
        for name in ("omafox-native-host", "omafox", "omafox-hook"):
            (stage / name).chmod(0o755)
        (stage / "LICENSE").chmod(0o644)
        stage.chmod(0o755)
        stage.rename(runtime)
    return runtime


def native_host(name, command, extension, hosts):
    path = hosts / (name + ".json")
    if path.exists():
        manifest = json.loads(path.read_text())
        if extension in manifest.get("allowed_extensions", []) and os.access(manifest["path"], os.X_OK):
            return
        raise ValueError(f"Resolve the existing native messaging host in {path}.")
    if not os.access(command, os.X_OK):
        raise ValueError(f"Missing native messaging host: {command}")
    manifest = {"name": name, "description": name, "path": str(command), "type": "stdio",
                "allowed_extensions": [extension]}
    write(path, json.dumps(manifest, indent=2) + "\n", 0o644)


def resolve(browser, apply, home=None):
    refs = set(browser.get("addons", []))
    for names in browser.get("profiles", {}).values():
        refs.update(names)
    assets = {}
    for ref in sorted(refs):
        kind, name = ref.split(":", 1)
        if kind == "local":
            path = LOCAL / (name + ".xpi")
            if not path.is_file():
                raise ValueError(f"Missing {path}. Install the signed XPI with Anser.")
            assets[ref] = check_xpi(path, name + "@anser-linux", require_id=True)
        else:
            assets[ref] = amo(name, apply, home)
            if ref == "amo:omafox" and assets[ref]["id"] not in (None, "@omafox"):
                raise ValueError("The Omafox extension ID has changed.")
    return assets


def install_hosts(assets, home=None):
    hosts = HOSTS if home is None else home / ".mozilla/native-messaging-hosts"
    for ref in assets.keys() & NATIVE.keys():
        host, command = NATIVE[ref]
        native_host(host, OMARCHY / "bin" / command, assets[ref]["id"], hosts)
    if "amo:omafox" in assets:
        runtime = omafox_runtime(home)
        native_host("org.omarchy.omafox", runtime / "omafox-native-host", "@omafox", hosts)
