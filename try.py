#!/usr/bin/env -S python3 -B
"""Install an Omarchy ISO once and open its desktop in QEMU."""

import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import iso

PROJECT = iso.PROJECT
HELPERS = PROJECT / "helpers"
STORE = PROJECT / "vm"
USER = "tester"
VM_PASSWORD = "12"
HELP = """Usage: ./try.py [FILE.iso]
       ./try.py exec -- COMMAND [ARG...]

Install the ISO from iso/ if necessary, then open its desktop.
If iso/ is empty, open the current test disk.
The exec command runs via SSH on a temporary copy of the current test disk."""


def run(*args, **options):
    options.setdefault("stderr", subprocess.PIPE)
    try:
        return subprocess.run(args, check=True, **options)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr or ""
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        raise RuntimeError(f"{Path(args[0]).name} failed. {detail.strip()[-1200:]}") from exc


def qemu_path(path):
    return str(path).replace(",", ",,")


def firmware():
    for folder, code, variables in (
        ("/usr/share/edk2/x64", "OVMF_CODE.4m.fd", "OVMF_VARS.4m.fd"),
        ("/usr/share/OVMF", "OVMF_CODE_4M.fd", "OVMF_VARS_4M.fd"),
        ("/usr/share/edk2/ovmf", "OVMF_CODE.fd", "OVMF_VARS.fd"),
    ):
        paths = Path(folder) / code, Path(folder) / variables
        if all(path.is_file() for path in paths):
            return paths
    raise RuntimeError("Install the x86_64 OVMF firmware.")


def qemu(code):
    return [
        "qemu-system-x86_64",
        "-name",
        "Omarchy",
        "-machine",
        "q35,accel=kvm",
        "-cpu",
        "host",
        "-smp",
        "4",
        "-m",
        "4096",
        "-serial",
        "none",
        "-run-with",
        "exit-with-parent=on",
        "-monitor",
        "none",
        "-drive",
        f"if=pflash,format=raw,unit=0,readonly=on,file={qemu_path(code)}",
        "-drive",
        "if=pflash,format=raw,unit=1,file=vars.fd",
        "-drive",
        "if=none,format=qcow2,id=os,file=disk.qcow2,discard=unmap",
        "-device",
        "virtio-blk-pci,drive=os,bootindex=2",
        "-device",
        "virtio-rng-pci",
        "-vga",
        "none",
    ]


def installed(target):
    if target.is_symlink():
        raise ValueError(f"Use a real directory for the test disk: {target.name}")
    disk = target / "disk.qcow2"
    if not disk.is_file() or disk.is_symlink():
        return False
    info = json.loads(
        run("qemu-img", "info", "--output=json", disk, stdout=subprocess.PIPE).stdout
    )
    bitmaps = info.get("format-specific", {}).get("data", {}).get("bitmaps", [])
    return any(item["name"] == "anserize-iso-" + target.name for item in bitmaps)


def install_answers(kernel, encrypted):
    config = json.loads((HELPERS / "try-install.json").read_text())
    config["kernels"] = [kernel]
    config["omarchy_install"]["storage"] = {"kernel": kernel}
    hashed = run("openssl", "passwd", "-6", "-stdin", input=VM_PASSWORD + "\n",
                 text=True, stdout=subprocess.PIPE).stdout.strip()
    account = {"username": USER, "enc_password": hashed, "sudo": True, "groups": []}
    credentials = {"users": [account], "root_enc_password": "!"}
    if encrypted:
        disk = config["disk_config"]
        partitions = disk["device_modifications"][0]["partitions"]
        root = next(part for part in partitions if part["fs_type"] == "btrfs")
        # The installer validates the partition ID and the credential separately.
        disk["disk_encryption"] = {
            "encryption_type": "luks", "partitions": [root["obj_id"]],
            "lvm_volumes": [], "iter_time": 2000, "encryption_password": VM_PASSWORD,
        }
        credentials["encryption_password"] = VM_PASSWORD
    return config, credentials


def install(machine, temp, image, checksum, code, variables):
    fd = image.fileno()
    listing = run(
        "7z", "l", "-ba", "-slt", f"/proc/{os.getpid()}/fd/{fd}",
        stdout=subprocess.PIPE, text=True,
    ).stdout
    paths = set(re.findall(r"^Path = (.+)$", listing, re.M))
    boot = "arch/boot/x86_64"
    kernel = next(
        (k for k in ("linux-omarchy", "linux")
         if {f"{boot}/vmlinuz-{k}", f"{boot}/initramfs-{k}.img"} <= paths),
        None,
    )
    if kernel is None:
        raise ValueError("The ISO has no supported Omarchy kernel.")
    machine.mkdir()
    # The partition sizes in try-install.json use a 48 GiB disk.
    run("qemu-img", "create", "-q", "-f", "qcow2", machine / "disk.qcow2", "48G")
    shutil.copyfile(variables, machine / "vars.fd")

    seed = temp / "cidata"
    seed.mkdir()
    # The 4.6 SquashFS installer requires an encrypted root even in a VM.
    encrypted = "arch/x86_64/omarchy-root.sfs" in paths
    config, credentials = install_answers(kernel, encrypted)
    (seed / "user_configuration.json").write_text(json.dumps(config))
    (machine / "password").write_text(VM_PASSWORD + "\n")
    if encrypted:
        (machine / "luks").touch()
    (seed / "user_credentials.json").write_text(json.dumps(credentials))
    (seed / "user_encrypt_installation.txt").write_text(json.dumps(encrypted) + "\n")
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", machine / "key")
    shutil.copyfile(machine / "key.pub", seed / "authorized_keys")
    answers = temp / "answers.iso"
    run(
        "xorriso",
        "-as",
        "mkisofs",
        "-quiet",
        "-R",
        "-J",
        "-V",
        "cidata",
        "-o",
        answers,
        seed,
    )

    # Keep the selected ISO open if anserize replaces its name during the install.
    run(
        *qemu(code),
        "-display",
        "none",
        "-device",
        "virtio-vga",
        "-nic",
        "none",
        # The offline installer has no network interface to wait for.
        "-smbios",
        "type=11,value=io.systemd.credential:systemd.extra-unit.systemd-networkd-wait-online.service=",
        "-no-reboot",
        "-add-fd",
        f"fd={fd},set=1",
        "-drive",
        "file=/dev/fdset/1,if=none,id=iso,media=cdrom,readonly=on,format=raw",
        "-device",
        "ide-cd,bus=ide.0,drive=iso,bootindex=1",
        "-drive",
        f"file={qemu_path(answers)},if=none,id=seed,media=cdrom,readonly=on,format=raw",
        "-device",
        "ide-cd,bus=ide.1,drive=seed",
        pass_fds=(fd,),
        cwd=machine,
        timeout=1200,
    )
    # A disabled QCOW2 bitmap stores the ISO identity without tracking guest writes.
    run(
        "qemu-img",
        "bitmap",
        "--add",
        "--disable",
        "-f",
        "qcow2",
        machine / "disk.qcow2",
        "anserize-iso-" + checksum,
    )


def monitor(guest, command, **arguments):
    guest.stdin.write(json.dumps({"execute": command, "arguments": arguments}) + "\n")
    guest.stdin.flush()
    for line in guest.stdout:
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(reply["error"]["desc"])
        if "return" in reply:
            return reply["return"]
    raise RuntimeError("The VM closed before the installed system started.")


def check_boot(guest, machine, *, unlock=False):
    if not guest.stdout.readline():
        raise RuntimeError("QEMU could not start the test machine.")
    monitor(guest, "qmp_capabilities")
    network = monitor(
        guest, "human-monitor-command", **{"command-line": "info usernet"}
    )
    port = re.search(
        r"HOST_FORWARD\]\s+\d+\s+127\.0\.0\.1\s+(\d+)\s+\S+\s+22\b", network
    )
    if not port:
        raise RuntimeError("Cannot find the local SSH port for the boot check.")
    ssh = [
        "ssh",
        "-F",
        "/dev/null",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "UserKnownHostsFile=known_hosts",
        "-o",
        "ConnectTimeout=2",
        "-i",
        "key",
        "-p",
        port[1],
        f"{USER}@127.0.0.1",
    ]
    wait_for_boot(guest, machine, ssh, unlock)
    return ssh


def wait_for_boot(guest, machine, ssh, unlock, previous=None):
    started = time.monotonic()
    deadline = started + 240
    # The encrypted test disk stops in the initramfs before SSH can start.
    # Only the headless test guest receives the fixed test keys over its QMP pipe.
    next_unlock = started + 10
    attempts = 0
    probe = 'test "$(findmnt -n -o FSTYPE /)" = btrfs && test -d /usr/share/omarchy && cat /proc/sys/kernel/random/boot_id'
    while guest.poll() is None and time.monotonic() < deadline:
        try:
            result = subprocess.run(
                [*ssh, probe],
                check=False,
                cwd=machine,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip() and result.stdout.strip() != previous:
                return
        except subprocess.TimeoutExpired:
            pass
        if unlock and attempts < 3 and time.monotonic() >= next_unlock:
            for key in (*VM_PASSWORD, "ret"):
                monitor(guest, "send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": 80})
                time.sleep(0.15)
            attempts += 1
            next_unlock = time.monotonic() + 25
        time.sleep(1)
    raise RuntimeError("Cannot confirm that Omarchy started from the new disk.")


def remember(disk_dir, temp):
    link = temp / "current"
    link.symlink_to(disk_dir.name)
    link.replace(STORE / "current")
    sync_store()
    for path in STORE.iterdir():
        if (
            path != disk_dir and not path.is_symlink()
            and re.fullmatch(r"[0-9a-f]{64}", path.name)
            and (path / "disk.qcow2").is_file()
        ):
            shutil.rmtree(path)
    sync_store()


def sync_store():
    fd = os.open(STORE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def mount_samples(machine, ssh):
    script = (HELPERS / "mount-samples.sh").read_text()
    password = (machine / "password").read_text()
    run(
        *ssh,
        "sudo -k -S -p '' sh -ec " + shlex.quote(script),
        cwd=machine,
        input=password,
        text=True,
        timeout=45,
    )
    samples = run(
        "tar",
        "-C",
        PROJECT / "samples",
        "-cf",
        "-",
        "--", "Colors.jpg", "Motion.mp4", "Reading.pdf", "Reading.epub", "Observations.md", "Field notes.md",
        stdout=subprocess.PIPE,
    ).stdout
    run(
        *ssh,
        'tar --skip-old-files --no-same-owner -xf - -C "$HOME/Samples"',
        cwd=machine,
        input=samples,
        timeout=30,
    )
    (machine / "samples-ready").touch()


def desktop(machine, target, temp, code, iso_lock):
    fresh = machine != target
    share = STORE / "samples"
    share.mkdir(mode=0o700, exist_ok=True)
    if share.is_symlink() or not share.is_dir():
        raise ValueError("Use a directory for vm/samples.")
    print(
        f"VM login: {USER}   Password: {(machine / 'password').read_text().strip()}",
        flush=True,
    )
    args = [
        *qemu(code),
        "-display",
        "sdl,gl=on,show-cursor=on",
        "-device",
        "virtio-vga-gl,xres=1280,yres=720",
        "-device",
        "qemu-xhci",
        "-device",
        "usb-tablet",
        "-audiodev",
        "sdl,id=audio",
        "-device",
        "ich9-intel-hda",
        "-device",
        "hda-duplex,audiodev=audio",
        "-virtfs",
        f"local,path={qemu_path(share)},mount_tag=anserize-samples,security_model=mapped-xattr",
    ]
    # 9p reports the host owner for files created outside QEMU. Map the host
    # account to tester so private files and atomic editor saves work both ways.
    if (os.getuid(), os.getgid()) != (1000, 1000):
        mapping = ["unshare", "--user", "--map-user=1000", "--map-group=1000", "--"]
        if (
            shutil.which("unshare")
            and subprocess.run(
                [*mapping, "true"], check=False, stderr=subprocess.DEVNULL
            ).returncode
            == 0
        ):
            args = [*mapping, *args]
        else:
            print(
                "User ID mapping is unavailable. Private files added by the host may be inaccessible in Samples.",
                file=sys.stderr,
            )
    net = "user,model=virtio-net-pci"
    if not fresh and (machine / "samples-ready").is_file():
        remember(target, temp)
        fcntl.flock(iso_lock, fcntl.LOCK_UN)
        run(*args, "-nic", net, cwd=machine, stderr=None)
        return

    # The installer can exit before it writes a bootable disk. Check the first disk boot.
    args += ["-nic", net + ",hostfwd=tcp:127.0.0.1:0-:22", "-qmp", "stdio"]
    with subprocess.Popen(
        args, cwd=machine, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as guest:
        try:
            ssh = check_boot(guest, machine)
            mount_samples(machine, ssh)
            if fresh:
                machine.rename(target)
            remember(target, temp)
            fcntl.flock(iso_lock, fcntl.LOCK_UN)
            print("Installation verified. The disk is ready to use again.", flush=True)
            for _ in guest.stdout:
                pass
            if guest.wait():
                raise RuntimeError("QEMU exited with an error.")
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    guest.kill()


def image_stamp(image):
    info = os.fstat(image.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Select a regular ISO file.")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def image_checksum(image, stamp):
    cache = iso.STATE / "try-image.json"
    try:
        current = os.readlink(STORE / "current")
        if re.fullmatch(r"[0-9a-f]{64}", current) and cache.is_file():
            with cache.open("rb") as stream:
                record = stream.read(513)
            # The record must match both the opened image and the current disk.
            if len(record) <= 512 and json.loads(record) == {"stamp": stamp, "sha256": current}:
                return current
    except (OSError, ValueError):
        pass

    checksum = hashlib.file_digest(image, "sha256").hexdigest()
    if image_stamp(image) != stamp:
        raise ValueError("The ISO changed while it was in use. Run ./try.py again.")
    try:
        iso.save_record(cache, {"stamp": stamp, "sha256": checksum})
    except OSError:
        pass  # The verified digest is still usable if the cache cannot be saved.
    return checksum


def trial(name, temp, iso_lock, guest_action=None):
    log = sys.stderr if guest_action else sys.stdout
    if name is None:
        last = STORE / "current"
        if not last.is_symlink() or not re.fullmatch(
            r"[0-9a-f]{64}", os.readlink(last)
        ):
            raise ValueError("Put an Omarchy ISO in iso/ and run ./try.py.")
        target = STORE / os.readlink(last)
        if not installed(target):
            raise ValueError(
                "Put the ISO for the last installed disk in iso/ and run ./try.py."
            )
        print("Open the last installed disk.", file=log, flush=True)
        if guest_action:
            return execute(guest_action, temp, target, iso_lock)
        desktop(target, target, temp, firmware()[0], iso_lock)
        return

    path = iso.DIRECTORY / name
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as image:
        before = image_stamp(image)
        checksum = image_checksum(image, before)
        target = STORE / checksum
        code, variables = firmware()
        machine = target
        if installed(target):
            print(f"Open the installed disk for {name}.", file=log, flush=True)
        else:
            if target.exists() or target.is_symlink():
                raise ValueError(f"The disk for {name} already exists and has an invalid ISO record.")
            print(f"Install {name} on a new virtual disk.", file=log, flush=True)
            machine = temp / "machine"
            image.seek(0)
            install(machine, temp, image, checksum, code, variables)
        if image_stamp(image) != before:
            raise ValueError("The ISO changed while it was in use. Run ./try.py again.")
    if not guest_action:
        return desktop(machine, target, temp, code, iso_lock)
    fresh = machine != target
    if fresh:
        machine.rename(target)
    try:
        return execute(guest_action, temp, target, iso_lock)
    except BaseException:
        if fresh and (STORE / "current").resolve() != target:
            shutil.rmtree(target)
        raise


def execute(guest_action, temp, base, iso_lock):
    work = temp / "overlay"
    work.mkdir()
    for name in ("vars.fd", "key"):
        shutil.copy2(base / name, work / name)
    if (base / "known_hosts").is_file():
        shutil.copy2(base / "known_hosts", work / "known_hosts")
    run("qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
        "-b", base / "disk.qcow2", work / "disk.qcow2")
    command = [*qemu(firmware()[0]), "-display", "none", "-device", "virtio-vga",
               "-nic", "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:0-:22", "-qmp", "stdio"]
    with subprocess.Popen(command, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as guest:
        try:
            encrypted = (base / "luks").is_file()
            ssh = check_boot(guest, work, unlock=encrypted)
            remember(base, temp)
            fcntl.flock(iso_lock, fcntl.LOCK_UN)
            def wait_for_reboot(previous):
                wait_for_boot(guest, work, ssh, encrypted, previous)

            return guest_action(ssh, work, wait_for_reboot)
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    guest.kill()
                    guest.wait()


def with_disk(name=None, guest_action=None):
    os.umask(0o077)
    os.environ["PATH"] += os.pathsep + str(PROJECT / ".local/tools/bin")
    STORE.mkdir(exist_ok=True)
    lock = os.open(STORE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("The test VM is already running.") from None
        for old in STORE.iterdir():
            if old.name.startswith(".try-") and old.is_dir() and not old.is_symlink():
                shutil.rmtree(old)
        with iso.locked() as iso_lock:
            name = iso.select(name)
            with tempfile.TemporaryDirectory(prefix=".try-", dir=STORE) as folder:
                return trial(name, Path(folder), iso_lock, guest_action)
    finally:
        os.close(lock)


def main(args):
    if args in (["--help"], ["-h"]):
        print(HELP)
        return
    if args[:2] == ["exec", "--"] and len(args) > 2:
        command = shlex.join(args[2:])
        return with_disk(guest_action=lambda ssh, work, wait: subprocess.run([*ssh, command], cwd=work).returncode)
    if len(args) > 1 or args == ["exec"]:
        raise ValueError(HELP)
    return with_disk(args[0] if args else None)


def stop(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main(sys.argv[1:]))
    except (
        OSError,
        ValueError,
        RuntimeError,
        EOFError,
        subprocess.TimeoutExpired,
    ) as exc:
        sys.exit(f"Error: {exc}")
    except KeyboardInterrupt:
        sys.exit("Operation canceled.")
