"""Prepare and install mise tools for the desktop user."""

import errno
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import tarfile
import tempfile


ASSETS = Path("/usr/share/anser/agents")
CACHE = Path("/mnt/anserize-cache/agents")
BUILD = Path("/mnt/anserize-input")
RELEASES = {"codex": "openai-codex", "claude": "anthropics-claude-code", "pi": "earendil-works-pi"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def seed_path(directory, name, record):
    version = record.get("version") if isinstance(record, dict) else None
    checksum = record.get("sha256") if isinstance(record, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,79}", version):
        raise ValueError(f"Invalid cached version for {name}.")
    if not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
        raise ValueError(f"Invalid cached checksum for {name}.")
    return directory / f"{name}-{version}-{checksum}.tar.gz"


def release_lookup(name, filename):
    repo = RELEASES[name]
    return (re.fullmatch(r"[a-z0-9-]+\.msgpack\.z", filename)
            and (f"-{repo}-latest-" in filename or (filename.startswith(repo + "-") and "-all-releases-" in filename)))


def lookup_files(root, name, record):
    # These are public release responses from the asset's clean mise home.
    # A wrapper with auto_update can request the release before it runs a local binary.
    files = record.get("lookup")
    if not isinstance(files, dict) or (not files and record.get("requested") != record.get("version")):
        raise ValueError(f"The cached {name} release information is missing.")
    for relative, checksum in files.items():
        path = Path(relative)
        if len(path.parts) != 2 or path.parts[0] != "github" or not release_lookup(name, path.name):
            raise ValueError(f"Invalid cached release information for {name}: {relative}")
        source = root / path
        if digest(source) != checksum:
            raise ValueError(f"The cached release information failed its checksum: {source}")
        yield path, source


def program(prefix, name):
    return any(path.is_file() and os.access(path, os.X_OK)
               for path in (prefix / "bin" / name, prefix / name))


def mise(home, *args, offline=False, extra=None, **options):
    env = dict(options.pop("env", os.environ), HOME=str(home), MISE_YES="1")
    if offline:
        env.update(MISE_OFFLINE="1", MISE_LOG_LEVEL="error")
    env.update(extra or {})
    return subprocess.run(["mise", *args], cwd=home, env=env, text=True, **options)


def download_seed(directory, name, version_request, minimum_age):
    # Use a new home so that the archive contains only files from the tool.
    account = pwd.getpwnam("nobody")
    options = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=(),
                   env={"PATH": "/usr/bin:/bin", "USER": account.pw_name, "LC_ALL": "C"})
    with tempfile.TemporaryDirectory(prefix="anser-mise-") as work:
        home = Path(work)
        os.chown(home, account.pw_uid, account.pw_gid)
        if version_request != "latest" or minimum_age:
            config = home / ".config/mise/config.toml"
            config.parent.mkdir(parents=True)
            text = f"[tools.{name}]\nversion = {json.dumps(version_request)}\n"
            if minimum_age:
                text += f"minimum_release_age = {json.dumps(minimum_age)}\n"
            config.write_text(text)
            for path in (config, config.parent, config.parent.parent):
                os.chown(path, account.pw_uid, account.pw_gid)
        mise(home, "install", name, check=True, **options)
        result = mise(home, "ls", "--installed", "--json", name, offline=True,
                      capture_output=True, check=True, **options)
        rows = [row for row in json.loads(result.stdout) if row["installed"]]
        if len(rows) != 1:
            raise ValueError(f"Cannot identify the installed version of {name}.")
        version = rows[0]["version"]
        prefix = Path(rows[0]["install_path"]).resolve(strict=True)
        if not prefix.is_relative_to(home) or not program(prefix, name):
            raise ValueError(f"Cannot find the {name} executable in the new mise installation.")
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as out:
            archive = Path(out) / "tool.tar.gz"
            with tarfile.open(archive, "w:gz", compresslevel=3) as package:
                for entry in sorted(prefix.iterdir()):
                    package.add(entry, arcname=entry.name)
            record = {"version": version, "sha256": digest(archive), "requested": version_request}
            if version_request == "latest":
                latest = mise(home, "latest", name, capture_output=True, check=True, **options)
                if minimum_age in ("", "0s") and latest.stdout.strip() != version:
                    raise ValueError(f"The latest {name} release changed during preparation. Try again.")
            elif version != version_request:
                raise ValueError(f"Expected {name} {version_request}, got {version}.")
            record["lookup"] = {}
            public = home / ".cache/mise/github"
            for entry in sorted(p for p in public.glob("*.msgpack.z") if release_lookup(name, p.name)):
                relative = Path("github") / entry.name
                target = directory / "lookup" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                staged = Path(out) / entry.name
                shutil.copyfile(entry, staged)
                staged.replace(target)
                record["lookup"][str(relative)] = digest(target)
            if version_request == "latest" and not record["lookup"]:
                raise ValueError(f"mise did not cache the latest release information for {name}.")
            archive.replace(seed_path(directory, name, record))
            manifest = Path(out) / "seed.json"
            manifest.write_text(json.dumps(record) + "\n")
            manifest.replace(directory / "seed.json")
    return record


def prepare(names, codex_policy):
    if not BUILD.is_mount():
        return
    requested = set(names)
    if codex_policy.get("version", "latest") != "latest":
        requested.add("codex")
    for name in sorted(requested):
        policy = codex_policy if name == "codex" else {}
        version = policy.get("version", "latest")
        age = policy.get("minimum_release_age", "")
        directory = CACHE / name / (version + "-" + (age or "default"))
        manifest = directory / "seed.json"
        record = json.loads(manifest.read_text()) if manifest.is_file() else download_seed(directory, name, version, age)
        source = seed_path(directory, name, record)
        if digest(source) != record["sha256"]:
            raise ValueError(f"The cached {name} archive failed its SHA-256 check: {source}")
        folder = ASSETS / name
        folder.mkdir(parents=True, exist_ok=True)
        archive = folder / source.name
        with tempfile.TemporaryDirectory(dir=folder) as out:
            for relative, entry in lookup_files(directory / "lookup", name, record):
                target = folder / "lookup" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(entry, target)
                target.chmod(0o644)
            staged = Path(out) / archive.name
            shutil.copyfile(source, staged)
            staged.chmod(0o644)
            staged.replace(archive)
            setting = Path(out) / "seed.json"
            setting.write_text(json.dumps(record) + "\n")
            setting.chmod(0o644)
            setting.replace(folder / "seed.json")


def present(home, name):
    paths = [home / ".local/bin", Path("/usr/local/bin"),
             *(Path(p) for p in os.get_exec_path() if p)]
    for directory in paths:
        path = directory / name
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        if directory.name == "shims" or directory.parent.name == "command-wrappers":
            continue
        if path.resolve() == Path("/usr/bin/mise").resolve():
            continue
        with path.open("rb") as stream:
            head = stream.read(4096)
        if head.startswith(b"#!") and re.search(rb"\bmise[ \t]+(?:use|x|exec|tool-stub)\b|omarchy-agent-account-exec", head):
            continue
        return True
    result = mise(home, "where", name, offline=True, capture_output=True)
    prefix = Path(result.stdout.strip())
    return result.returncode == 0 and prefix.is_absolute() and program(prefix, name)


def restore(home, name, record):
    archive = seed_path(ASSETS / name, name, record)
    version = record["version"]
    if digest(archive) != record["sha256"]:
        raise ValueError(f"The installed {name} archive failed its SHA-256 check: {archive}")
    base = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    cache = Path(os.environ.get("MISE_CACHE_DIR") or base / "mise")
    for relative, source in lookup_files(ASSETS / name / "lookup", name, record):
        target = cache / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent) as temp:
                with source.open("rb") as data:
                    shutil.copyfileobj(data, temp)
                temp.flush()
                try:
                    os.link(temp.name, target)
                except FileExistsError:
                    pass
    # Ask this user's mise for its installation directory, including custom data paths.
    listing = mise(home, "ls", "--json", name, offline=True, capture_output=True, check=True,
                   extra={f"MISE_{name.upper()}_VERSION": version})
    rows = [row for row in json.loads(listing.stdout) if row["version"] == version]
    if len(rows) != 1 or not Path(rows[0]["install_path"]).is_absolute():
        raise ValueError(f"Cannot identify the mise installation directory for {name}@{version}.")
    target = Path(rows[0]["install_path"])
    if not program(target, name):
        if target.exists() or target.is_symlink():
            raise ValueError(f"An incomplete installation already exists at {target}.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".anser-") as temp:
            ready = Path(temp) / "files"
            ready.mkdir()
            with tarfile.open(archive, "r:gz") as package:
                package.extractall(ready, filter="data")
            if not program(ready, name):
                raise ValueError(f"The archive does not contain an executable for {name}.")
            try:
                ready.rename(target)
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST) or not program(target, name):
                    raise
    # Register the restored version and let mise create its normal shims and version links.
    mise(home, "install", f"{name}@{version}", offline=True, check=True)


def ensure(home, name, apply):
    if present(home, name):
        return
    print(f"{'Install' if apply else 'Would install'} {name} for {home.name}", flush=True)
    if not apply:
        return
    if not os.geteuid():
        raise ValueError("Install the agent as the desktop user.")
    info = mise(home, "tool", name, "--json", offline=True, capture_output=True, check=True)
    requested = json.loads(info.stdout)["requested_versions"]
    manifest = ASSETS / name / "seed.json"
    seed = json.loads(manifest.read_text()) if manifest.is_file() else None
    if seed and (not requested or requested[0] in ("latest", seed["version"])):
        restore(home, name, seed)
        if not requested:
            mise(home, "use", "-g", name + "@latest", offline=True, check=True)
    elif requested:
        mise(home, "install", name, check=True)
    else:
        mise(home, "use", "-g", name, check=True)
    if not present(home, name):
        raise ValueError(f"mise did not make {name} available for {home.name}.")
