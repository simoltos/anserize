"""Read and write the Omarchy installation image."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ARCH = "arch/x86_64"
BOOT = "arch/boot/x86_64"
LIB = Path(__file__).resolve().parent
GUEST_FILES = (
    "prepare-root",
    "settings.py",
    "install-packages",
    "desktop/manage.py",
    "desktop/files.py",
    "desktop/defaults.py",
    "desktop/starship.toml",
    "desktop/agents.py",
    "desktop/neovim.py",
    "desktop/branding.py",
    "desktop/branding/logo.txt",
    "desktop/branding/logo.png",
    "desktop/desktop.hook",
    "desktop/firefox-webapps",
    "desktop/firefox_addons.py",
    "desktop/firefox_desktop.py",
)


def guest_files(profile):
    files = {name: LIB / name for name in GUEST_FILES}
    directory = LIB.parent / "iso/firefox-addons"
    for name in profile.get("browser", {}).get("addons", []):
        addon = directory / (name + ".xpi")
        if addon.is_file():
            files[f"firefox-addons/{addon.name}"] = addon
    return files


def profile_digest(profile):
    inputs = {name: digest(path) for name, path in guest_files(profile).items()}
    data = json.dumps([2, profile, inputs], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def run(*args, **options):
    options.setdefault("stderr", subprocess.PIPE)
    try:
        return subprocess.run(args, check=True, **options)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr or ""
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        raise RuntimeError(
            f"{Path(args[0]).name} failed. {detail.strip()[-1200:]}"
        ) from exc


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def pipe(*args):
    with subprocess.Popen(args, stdout=subprocess.PIPE) as command:
        try:
            yield command.stdout
        finally:
            command.stdout.close()
        if command.wait():
            raise RuntimeError(f"Cannot read the image with {Path(args[0]).name}.")


def extract(iso, name, output):
    with output.open("wb") as target:
        run("7z", "x", "-so", "-spd", iso, name, stdout=target)


def boot_record(iso):
    text = run(
        "xorriso",
        "-indev",
        iso,
        "-pvd_info",
        "-report_el_torito",
        "plain",
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    date = re.search(r"^Creation Time:\s*(\d{16})$", text, re.M)
    volume = re.search(r"^Volume Id\s*:\s*(.+)$", text, re.M)
    entries = re.findall(r"El Torito boot img\s*:\s*\d+\s+(\S+)\s+y", text)
    if not date or not volume or not entries:
        raise ValueError("Cannot identify the boot record.")
    return date[1], volume[1].strip(), entries


def layout(iso):
    info = run("7z", "l", "-ba", "-slt", iso, stdout=subprocess.PIPE, text=True).stdout
    paths = set(re.findall(r"^Path = (.+)$", info, re.M))
    roots = [
        f"{ARCH}/omarchy-root.{ext}"
        for ext in ("img.zst", "sfs")
        if f"{ARCH}/omarchy-root.{ext}" in paths
    ]
    kernels = [
        name
        for name in ("linux-omarchy", "linux")
        if f"{BOOT}/vmlinuz-{name}" in paths and f"{BOOT}/initramfs-{name}.img" in paths
    ]
    if (
        len(roots) != 1
        or roots[0] + ".sha256" not in paths
        or not kernels
        or f"{ARCH}/airootfs.sfs" not in paths
    ):
        raise ValueError("This Omarchy ISO does not have a supported x86_64 layout.")
    return roots[0], kernels[0]


def unpack(iso, name, work, raw):
    if name.endswith(".zst"):
        with pipe("7z", "x", "-so", "-spd", iso, name) as src:
            run("zstd", "-dq", "--sparse", "-o", raw, stdin=src)
        return None
    container = work / "source.sfs"
    extract(iso, name, container)
    contents = run(
        "unsquashfs", "-ls", container, stdout=subprocess.PIPE, text=True
    ).stdout.splitlines()
    if contents != ["squashfs-root", "squashfs-root/omarchy-root.img"]:
        raise ValueError("Unknown root image in the SquashFS file.")
    meta = run("unsquashfs", "-s", container, stdout=subprocess.PIPE, text=True).stdout
    block = re.search(r"^Block size (\d+)$", meta, re.M)
    level = re.search(r"compression-level\s+(\d+)", meta)
    if "Compression zstd\n" not in meta or not block:
        raise ValueError("Unsupported SquashFS compression.")
    with pipe("unsquashfs", "-cat", container, "omarchy-root.img") as src:
        run(
            "dd",
            f"of={raw}",
            "bs=1M",
            "iflag=fullblock",
            "conv=sparse",
            "status=none",
            stdin=src,
        )
    container.unlink()
    return block[1], level[1] if level else "15"


def pack(iso, raw, output, options, work):
    if options:
        block, level = options
        run(
            "mksquashfs",
            raw.parent,
            output,
            "-comp",
            "zstd",
            "-Xcompression-level",
            level,
            "-b",
            block,
            "-no-fragments",
            "-noappend",
            "-no-xattrs",
            "-all-root",
            "-processors",
            "3",
            "-mem",
            "256M",
            "-no-progress",
            "-quiet",
        )
        return
    live = f"{ARCH}/airootfs.sfs"
    report = run(
        "xorriso",
        "-indev",
        iso,
        "-find",
        "/" + live,
        "-exec",
        "report_lba",
        "--",
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    extents = re.findall(r"File data lba:\s*\d+\s*,\s*(\d+)", report)
    if len(extents) == 1:
        image, offset = iso, int(extents[0]) * 2048
    else:
        image, offset = work / "live.sfs", 0
        extract(iso, live, image)
    executable = work / "omarchy-image-write"
    with executable.open("wb") as target:
        run(
            "unsquashfs",
            "-cat",
            "-offset",
            str(offset),
            image,
            "usr/local/bin/omarchy-image-write",
            stdout=target,
        )
    executable.chmod(0o700)
    run(executable, "pack", raw, output)


def qemu_path(path):
    return str(path).replace(",", ",,")


def rc_archives(profile, cache):
    files = {}
    for name, pin in profile.get("packages", {}).get("rc", {}).items():
        filename = f"{name}-{pin['version']}-x86_64.pkg.tar.zst"
        directory = cache / "pinned" / pin["sha256"]
        directory.mkdir(parents=True, exist_ok=True)
        archive = directory / filename
        signature = directory / (filename + ".sig")
        verifier = ["gpgv", "--keyring", LIB / "omarchy.gpg"]
        cached = (
            archive.is_file()
            and signature.is_file()
            and digest(archive) == pin["sha256"]
        )
        if cached:
            cached = (
                subprocess.run(
                    [*verifier, signature, archive],
                    stderr=subprocess.DEVNULL,
                    check=False,
                ).returncode
                == 0
            )
        if not cached:
            with tempfile.TemporaryDirectory(dir=directory) as stage:
                for target in (archive, signature):
                    url = "https://pkgs.omarchy.org/rc/x86_64/" + target.name
                    run(
                        "curl",
                        "-fsSL",
                        "--proto",
                        "=https",
                        "--proto-redir",
                        "=https",
                        "--retry",
                        "2",
                        "--max-time",
                        "120",
                        "-o",
                        Path(stage) / target.name,
                        url,
                    )
                incoming = Path(stage) / filename
                signed = Path(stage) / signature.name
                if digest(incoming) != pin["sha256"]:
                    raise ValueError(f"The archive checksum does not match for {name}.")
                run(*verifier, signed, incoming)
                signed.replace(signature)
                incoming.replace(archive)
        for target in (archive, signature):
            files["pinned/" + target.name] = target
    return files


def configure(iso, raw, profile, cache, kernel, date, work):
    for name in (f"vmlinuz-{kernel}", f"initramfs-{kernel}.img"):
        extract(iso, f"{BOOT}/{name}", work / name)
    declaration = work / "profile.json"
    declaration.write_text(json.dumps(profile))
    inputs = work / "settings.iso"
    run(
        "xorriso",
        "-as",
        "mkisofs",
        "-quiet",
        "-R",
        "-V",
        "ANSERIZE_INPUT",
        "-o",
        inputs,
        "-graft-points",
        f"profile.json={declaration}",
        *(f"{name}={path}" for name, path in guest_files(profile).items()),
        *(f"{name}={path}" for name, path in rc_archives(profile, cache).items()),
    )
    uuid = "-".join([date[:4], *[date[n : n + 2] for n in range(4, 16, 2)]])
    cmdline = " ".join(
        [
            f"archisobasedir=arch archisosearchuuid={uuid} copytoram=n",
            "console=ttyS0 quiet systemd.show_status=no",
            "systemd.mount-extra=/dev/disk/by-label/ANSERIZE_INPUT:/run/anserize-input:iso9660:ro",
            "systemd.run=/run/anserize-input/prepare-root",
            "systemd.run_success_action=poweroff systemd.run_failure_action=poweroff",
        ]
    )
    cache.mkdir(parents=True, exist_ok=True)
    lock = os.open(cache, os.O_RDONLY | os.O_DIRECTORY)
    log = work / "guest.log"
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with log.open("w") as serial:
            run(
                "qemu-system-x86_64",
                "-machine",
                "q35,accel=kvm",
                "-cpu",
                "host",
                "-smp",
                "4",
                "-m",
                "3072",
                "-display",
                "none",
                "-monitor",
                "none",
                "-serial",
                "stdio",
                "-no-reboot",
                "-run-with",
                "exit-with-parent=on",
                "-nic",
                "user,model=virtio-net-pci",
                "-device",
                "virtio-rng-pci",
                "-kernel",
                work / f"vmlinuz-{kernel}",
                "-initrd",
                work / f"initramfs-{kernel}.img",
                "-append",
                cmdline,
                "-drive",
                f"file={qemu_path(iso)},media=cdrom,if=ide,readonly=on,format=raw",
                "-drive",
                f"file={qemu_path(inputs)},media=cdrom,if=ide,readonly=on,format=raw",
                "-drive",
                f"file={qemu_path(raw)},if=none,format=raw,id=root,cache=none,discard=unmap",
                "-device",
                "virtio-blk-pci,drive=root,serial=ANSERIZE_ROOT",
                "-virtfs",
                f"local,path={qemu_path(cache)},mount_tag=anserize-cache,security_model=mapped-xattr",
                timeout=900,
                stdout=serial,
            )
    finally:
        os.close(lock)
    data = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", log.read_text(errors="replace"))
    match = re.search(r"^ANSERIZE_OK (changed|current)\s*$", data, re.M)
    if not match:
        before = data.split("ANSERIZE_ERROR")[0]
        details = [
            line
            for line in before.splitlines()
            if line.strip()
            and (
                re.search(
                    r"error|failed|cannot|not found|denied|mount:|unknown|unsupported",
                    line,
                    re.I,
                )
            )
        ]
        raise RuntimeError(
            "Cannot set the profile in the system image.\n"
            + "\n".join((details or before.splitlines())[-6:])
        )
    return match[1] == "changed"


def remaster(iso, work, profile, cache):
    root, kernel = layout(iso)
    boot = boot_record(iso)
    raw = work / "tree/omarchy-root.img"
    raw.parent.mkdir()
    options = unpack(iso, root, work, raw)
    if not configure(iso, raw, profile, cache, kernel, boot[0], work):
        return iso
    payload = work / Path(root).name
    pack(iso, raw, payload, options, work)
    sums = work / (payload.name + ".sha256")
    extract(iso, root + ".sha256", sums)
    checksum = digest(payload)
    pattern = (
        r"(?m)^[a-fA-F0-9]{64}(?=[ \t]+\*?(?:\./)?" + re.escape(payload.name) + r"\r?$)"
    )
    replacement, count = re.subn(pattern, checksum, sums.read_text())
    if count != 1:
        raise ValueError("Cannot identify the checksum for the root image.")
    sums.write_text(replacement)
    output = work / "result.iso"
    run(
        "xorriso",
        "-indev",
        iso,
        "-outdev",
        output,
        "-map",
        payload,
        "/" + root,
        "-map",
        sums,
        "/" + root + ".sha256",
        "-boot_image",
        "any",
        "replay",
        "-volume_date",
        "uuid",
        boot[0],
        "-commit",
        "-end",
        stdout=subprocess.DEVNULL,
    )
    if boot_record(output) != boot:
        raise ValueError("The boot record changed.")
    with pipe("7z", "x", "-so", "-spd", output, root) as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != checksum:
            raise ValueError("The new root image has an incorrect checksum.")
    written = run(
        "7z", "x", "-so", "-spd", output, root + ".sha256", stdout=subprocess.PIPE
    ).stdout
    if written != sums.read_bytes():
        raise ValueError("The ISO contains an incorrect checksum file.")
    return output
