#!/usr/bin/env -S python3 -B
"""Install Anser in an Omarchy ISO and run it inside the target system."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import iso

BASE = "omarchy-4.5.0-x86.iso"
ORIGIN = "5d6288bc57f96f6231719830457582c846a2291985201c36a9a7d1216978b00f"
SERVER = "https://iso.omarchy.org"
ARCH = "arch/x86_64"
BOOT = "arch/boot/x86_64"
ROOT = ARCH + "/omarchy-root.img.zst"
MARKER = "anserize-origin.json"
CACHE = iso.LOCAL / "cache"
HELPERS = iso.PROJECT / "helpers"


def run(*args, **options):
    options.setdefault("stderr", subprocess.PIPE)
    try:
        return subprocess.run(args, check=True, **options)
    except subprocess.CalledProcessError as error:
        detail = error.stderr or ""
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        raise RuntimeError(f"{Path(args[0]).name} exited with status {error.returncode}. {detail.strip()[-1000:]}") from error


def extract(image, entry, output):
    with output.open("wb") as stream:
        run("7z", "x", "-so", "-spd", "--", image, entry, stdout=stream)


@contextmanager
def contents(image, entry):
    with subprocess.Popen(["7z", "x", "-so", "-spd", "--", image, entry], stdout=subprocess.PIPE) as child:
        try:
            yield child.stdout
        finally:
            child.stdout.close()
        if child.wait():
            raise ValueError(f"Cannot extract {entry} from the ISO.")


def marker(image):
    with subprocess.Popen(["7z", "x", "-so", "-spd", "--", image, MARKER],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as command:
        raw = command.stdout.read(4097)
        command.stdout.close()
        if command.wait() or len(raw) > 4096:
            return False
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("format") == 1 and data.get("origin") == ORIGIN


def download(filename, output):
    print(f"Download {filename}.", flush=True)
    run("curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
        "--proto-redir", "=https", "--connect-timeout", "10", "--retry", "2",
        "--speed-limit", "1024", "--speed-time", "45", "--max-time", "7200",
        "--output", output, f"{SERVER}/{filename}")


def signed(image, signature, home):
    if signature is None or iso.identity(signature) is None:
        return False
    return subprocess.run(["gpgv", "--homedir", home, "--keyring", HELPERS / "omarchy.gpg",
                           signature, image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def original(source, original_input, work):
    cached = CACHE / "base" / ORIGIN
    seal = iso.STATE / "sources" / (ORIGIN + ".sig")
    snapshot = work / BASE
    if iso.identity(cached) is not None:
        run("cp", "--reflink=auto", "--", cached, snapshot)
    cache_good = snapshot.exists() and iso.digest(snapshot) == ORIGIN
    if not cache_good:
        if original_input:
            run("cp", "--reflink=auto", "--", source, snapshot)
        else:
            download(BASE, snapshot)
        if iso.digest(snapshot) != ORIGIN:
            raise ValueError("The original ISO failed its SHA-256 check.")
    home = work / "gpg"
    home.mkdir(mode=0o700)
    if not signed(snapshot, seal, home):
        provided = Path(str(source) + ".sig") if original_input else None
        signature = work / "base.sig"
        if provided and iso.identity(provided) is not None:
            shutil.copyfile(provided, signature)
        if not signed(snapshot, signature, home):
            download(BASE + ".sig", signature)
            if not signed(snapshot, signature, home):
                raise ValueError("The original ISO has an invalid Omarchy signature.")
        iso.save(seal, signature.read_bytes())
    if not cache_good:
        cached.parent.mkdir(parents=True, exist_ok=True)
        copy = work / "cache-base"
        run("cp", "--reflink=auto", "--", snapshot, copy)
        copy.replace(cached)
        iso.sync_dir(cached.parent)
    return snapshot


def boot_record(image):
    report = run("xorriso", "-report_about", "FAILURE", "-indev", image, "-pvd_info",
                 "-report_el_torito", "plain", stdout=subprocess.PIPE, text=True).stdout
    date = re.search(r"^Creation Time:\s*(\d{16})$", report, re.M)
    volume = re.search(r"^Volume Id\s*:\s*(.+)$", report, re.M)
    entries = re.findall(r"^El Torito boot img\s*:\s*(\d+)\s+(\S+)\s+([yn])", report, re.M)
    if not date or not volume or not entries:
        raise ValueError("Cannot identify the boot record.")
    return date[1], volume[1].strip(), entries


def snapshot_inputs(work, rebrand):
    run("make", "--no-print-directory", ".local/cache/runtime.tar", cwd=iso.PROJECT)
    files = {
        "runtime.tar": CACHE / "runtime.tar",
        "root.profile.asr": iso.PROJECT / "root.profile.asr",
        "prepare-root.sh": HELPERS / "prepare-root.sh",
    }
    if rebrand:
        files["media-brand.py"] = HELPERS / "media-brand.py"
        for name in ("logo.png", "logo.txt"):
            files[name] = iso.PROJECT / name
    inputs = work / "input"
    inputs.mkdir()
    fingerprints = {"preparer": iso.digest(Path(__file__)), "rebrand": rebrand, "origin": ORIGIN}
    for name, path in files.items():
        if iso.identity(path) is None:
            raise ValueError(f"Missing input: {path}")
        shutil.copy2(path, inputs / name)
        fingerprints[name] = iso.digest(inputs / name)
    return inputs, hashlib.sha256(json.dumps(fingerprints, sort_keys=True).encode()).hexdigest()


def configure(base, raw, work, inputs, date):
    kernel = work / "kernel"
    initrd = work / "initrd"
    extract(base, BOOT + "/vmlinuz-linux-omarchy", kernel)
    extract(base, BOOT + "/initramfs-linux-omarchy.img", initrd)
    settings = work / "input.iso"
    run("xorriso", "-as", "mkisofs", "-quiet", "-R", "-V", "ANSERIZE_INPUT", "-o", settings,
        *(inputs / name for name in ("root.profile.asr", "runtime.tar", "prepare-root.sh")))
    uuid = "-".join([date[:4], *[date[n:n+2] for n in range(4, 16, 2)]])
    options = (f"archisobasedir=arch archisosearchuuid={uuid} copytoram=n console=ttyS0 quiet systemd.show_status=no "
               "systemd.mount-extra=/dev/disk/by-label/ANSERIZE_INPUT:/run/anserize-input:iso9660:ro "
               "systemd.run=/run/anserize-input/prepare-root.sh "
               "systemd.run_success_action=poweroff systemd.run_failure_action=poweroff")
    packages = CACHE / "packages" / ORIGIN
    packages.mkdir(parents=True, exist_ok=True)
    def drive(path):
        return str(path).replace(",", ",,")
    log = iso.STATE / "last-build.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as output:
        run("qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "4", "-m", "3072",
            "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
            "-run-with", "exit-with-parent=on", "-nic", "user,model=virtio-net-pci", "-device", "virtio-rng-pci",
            "-kernel", kernel, "-initrd", initrd, "-append", options,
            "-drive", f"file={drive(base)},media=cdrom,if=ide,readonly=on,format=raw",
            "-drive", f"file={drive(settings)},media=cdrom,if=ide,readonly=on,format=raw",
            "-drive", f"file={drive(raw)},if=none,format=raw,id=root,cache=none,discard=unmap",
            "-device", "virtio-blk-pci,drive=root,serial=ANSERIZE_ROOT",
            "-virtfs", f"local,path={drive(packages)},mount_tag=anserize-cache,security_model=mapped-xattr",
            stdout=output, timeout=900)
    if b"\nANSERIZE_OK changed" not in log.read_bytes():
        raise ValueError(f"Anserize could not prepare the installation filesystem. See {log}.")


def pack(base, raw, payload, work):
    report = run("xorriso", "-report_about", "FAILURE", "-indev", base, "-find", "/" + ARCH + "/airootfs.sfs",
                 "-exec", "report_lba", "--", stdout=subprocess.PIPE, text=True).stdout
    extents = re.findall(r"File data lba:\s*\d+\s*,\s*(\d+)", report)
    if len(extents) != 1:
        raise ValueError("Cannot locate the upstream image packer.")
    tool = work / "omarchy-image-write"
    with tool.open("wb") as output:
        run("unsquashfs", "-cat", "-offset", str(int(extents[0]) * 2048), base,
            "usr/local/bin/omarchy-image-write", stdout=output)
    tool.chmod(0o700)
    run(tool, "pack", raw, payload)
    raw.unlink()


def remaster(base, work, inputs, rebrand):
    boot = boot_record(base)
    raw = work / "root.img"
    print("Unpack the original system image.", flush=True)
    with contents(base, ROOT) as stream:
        run("zstd", "-dq", "--sparse", "-o", raw, stdin=stream)
    print("Run anser apply in the installation filesystem.", flush=True)
    configure(base, raw, work, inputs, boot[0])
    payload = work / Path(ROOT).name
    print("Pack and verify the image.", flush=True)
    pack(base, raw, payload, work)
    sums = work / (payload.name + ".sha256")
    extract(base, ROOT + ".sha256", sums)
    checksum = iso.digest(payload)
    pattern = r"(?m)^[a-fA-F0-9]{64}(?=[ \t]+\*?(?:\./)?" + re.escape(payload.name) + r"\r?$)"
    replaced, count = re.subn(pattern, checksum, sums.read_text())
    if count != 1:
        raise ValueError("Cannot identify the checksum for the installation filesystem.")
    sums.write_text(replaced)
    origin_file = work / MARKER
    origin_file.write_text(json.dumps({"format": 1, "origin": ORIGIN}) + "\n")
    maps = ["-map", payload, "/" + ROOT, "-map", sums, "/" + ROOT + ".sha256", "-map", origin_file, "/" + MARKER]
    if rebrand:
        overlay = work / "overlay"
        overlay.mkdir()
        run(sys.executable, "-B", inputs / "media-brand.py", base, overlay, inputs)
        maps += ["-map", overlay, "/"]
    out = work / "result.iso"
    run("xorriso", "-indev", base, "-outdev", out, *maps, "-boot_image", "any", "replay",
        "-volume_date", "uuid", boot[0], "-commit", "-end", stdout=subprocess.DEVNULL)
    if boot_record(out) != boot or not marker(out):
        raise ValueError("The new image failed its boot or origin check.")
    with contents(out, ROOT) as data:
        if hashlib.file_digest(data, "sha256").hexdigest() != checksum:
            raise ValueError("The published filesystem does not match the prepared one.")
    with contents(out, ROOT + ".sha256") as data:
        if data.read() != sums.read_bytes():
            raise ValueError("The published checksum does not match the prepared one.")
    return out


def prepare(requested, rebrand):
    requested = iso.name(requested)
    stem = requested[:-4]
    while stem.lower().endswith("-anserized"):
        stem = stem[:-len("-anserized")]
    target = iso.DIRECTORY / (stem + "-anserized.iso")
    iso.identity(iso.DIRECTORY / requested)
    active = iso.select()
    source = iso.DIRECTORY / active if active else None
    if (source is None and requested != BASE) or (source and source.name != requested and source != target):
        raise ValueError(f"ISO file not found in iso/: {requested}")
    before = iso.identity(source) if source else None
    sides = iso.sidecars(source) if source else {}
    current = iso.digest(source) if source else None
    records = iso.STATE / "images"
    record = records / f"{current}.json"
    known = json.loads(record.read_text()) if current and iso.identity(record) else {}
    if source and current != ORIGIN and not known:
        # Releases before the directory migration recorded provenance outside the project.
        legacy = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        prior = legacy / "anserize/images" / record.name
        if iso.identity(prior):
            known = {"origin": json.loads(prior.read_text()).get("origin")}
    if source and current != ORIGIN and known.get("origin") != ORIGIN and not marker(source):
        raise ValueError(f"Use {BASE} or an image prepared from it.")
    temp = iso.LOCAL / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    # The ISO lock serializes preparations. Only unfinished preparations can remain here.
    for old in temp.iterdir():
        if old.name.startswith(("anserize-", "preanserize-")) and old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
    with tempfile.TemporaryDirectory(prefix="anserize-", dir=temp) as stage:
        work = Path(stage)
        inputs, stamp = snapshot_inputs(work, rebrand)
        if source == target and known.get("inputs") == stamp and known.get("origin") == ORIGIN:
            iso.write_checksum(source, current, sides[".sha256"])
        else:
            base = original(source, current == ORIGIN, work)
            candidate = remaster(base, work, inputs, rebrand)
            checksum = iso.digest(candidate)
            iso.save_record(records / f"{checksum}.json", {"format": 1, "origin": ORIGIN, "inputs": stamp})
            iso.publish(candidate, target, source, before, sides, checksum)
    print(target.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, usage="%(prog)s <isoname> [--rebrand]")
    parser.add_argument("isoname")
    parser.add_argument("--rebrand", action="store_true", help="Apply Anser artwork to the installation medium.")
    args = parser.parse_args()
    os.umask(0o077)
    os.environ["LC_ALL"] = "C"
    os.environ["PATH"] += os.pathsep + str(iso.LOCAL / "tools/bin")
    with iso.locked():
        prepare(args.isoname, args.rebrand)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"Error: {error}")
    except KeyboardInterrupt:
        sys.exit("Preparation canceled.")
