"""Pack the Firefox ports of the add-ons shipped with Omarchy."""

import io
import json
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

ADDONS = {
    "copy-url": ("com.omarchy.copy_url", "omarchy-chromium-copy-url-host"),
    "yt-dlp": ("com.omarchy.ytdlp", "omarchy-chromium-ytdlp-host"),
    "whatsapp-slim": None,
}


def addon_id(name):
    return f"{name}@anser-linux"


def payload(chromium, name):
    directory = chromium / "extensions" / name
    files = {
        path.name: path.read_bytes()
        for path in sorted(directory.iterdir())
        if path.is_file()
    }
    manifest = json.loads(files["manifest.json"])
    manifest.pop("key", None)
    manifest["description"] = manifest["description"].split(", this extension", 1)[0]
    manifest["browser_specific_settings"] = {
        "gecko": {
            "id": addon_id(name),
            "data_collection_permissions": {"required": ["none"]},
        }
    }
    background = manifest.get("background", {})
    if "service_worker" in background:
        background["scripts"] = [background.pop("service_worker")]
    files["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    return files


def pack(files):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name, content in files.items():
            info = ZipInfo(name)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def signed_addon(path, files):
    content = path.read_bytes()
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            entries = {name for name in names if not name.startswith("META-INF/")}
            has_signature = (
                "META-INF/mozilla.rsa" in names or "META-INF/cose.sig" in names
            )
            same_files = entries == files.keys() and all(
                json.loads(archive.read(name)) == json.loads(expected)
                if name == "manifest.json"
                else archive.read(name) == expected
                for name, expected in files.items()
            )
            if not (has_signature and same_files and len(set(names)) == len(names)):
                raise ValueError(
                    "The add-on payload or signature is missing or different."
                )
    except (BadZipFile, ValueError) as exc:
        raise ValueError(
            f"Use a Mozilla-signed copy of the generated {path.name}."
        ) from exc
    return content


def install_addons(names, upstream, signed, local, write):
    changed = False
    chromium = upstream / "default/chromium"
    for name in names:
        files = payload(chromium, name)
        filename = name + ".xpi"
        changed |= write(local / "firefox/unsigned" / filename, pack(files), 0o644)
        incoming = signed / filename
        if incoming.is_file():
            changed |= write(
                local / "firefox/signed" / filename,
                signed_addon(incoming, files),
                0o644,
            )
        host = ADDONS[name]
        if host:
            host_id, command = host
            filename = host_id + ".json"
            manifest = json.loads(
                (chromium / "native-messaging-hosts" / filename).read_text()
            )
            manifest.pop("allowed_origins", None)
            manifest["path"] = str(upstream / "bin" / command)
            manifest["allowed_extensions"] = [addon_id(name)]
            path = Path("/usr/lib/mozilla/native-messaging-hosts") / filename
            changed |= write(path, json.dumps(manifest, indent=2) + "\n")
    return changed


def addon_settings(names, directory):
    settings = {}
    for name in names:
        path = directory / "signed" / (name + ".xpi")
        if path.is_file():
            settings[addon_id(name)] = {
                "installation_mode": "normal_installed",
                "install_url": path.as_uri(),
            }
    return settings
