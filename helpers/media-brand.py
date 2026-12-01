#!/usr/bin/python3 -BE
"""Extend the installed artwork to the Omarchy 4.5 x86_64 installation medium."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile

from PIL import Image

iso, target, assets = map(Path, sys.argv[1:])
wordmark = "usr/share/omarchy/logo.txt"
plymouth = "usr/share/plymouth/themes/omarchy/logo.png"
mount_arg = ("systemd.mount-extra=/run/archiso/bootmnt/anserize/logo.txt:"
             f"/{wordmark}:none:bind,ro")


def extract(entry, output):
    with output.open("wb") as dest:
        subprocess.run(["7z", "x", "-so", "-spd", "--", iso, entry], stdout=dest, check=True)


def path(name):
    output = target / name
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


png = (assets / "logo.png").read_bytes()
path("anserize/logo.txt").write_bytes((assets / "logo.txt").read_bytes())
logo = Image.open(assets / "logo.png").convert("RGBA")
logo.thumbnail((490, 100), Image.Resampling.LANCZOS)
splash = Image.new("RGB", (640, 480), "#1a1b26")
splash.paste(logo, ((640 - logo.width) // 2, 24), logo)
splash.convert("P", palette=Image.Palette.ADAPTIVE, colors=16).save(path("boot/syslinux/splash.png"))

for name in ("boot/grub/grub.cfg", "boot/grub/loopback.cfg", "boot/syslinux/archiso_head.cfg",
             "boot/syslinux/archiso_sys-linux.cfg", "boot/syslinux/archiso_pxe-linux.cfg"):
    out = path(name)
    extract(name, out)
    source = out.read_text()
    lines = []
    for line in source.splitlines(keepends=True):
        if line.lstrip().startswith(("menuentry ", "MENU TITLE", "MENU LABEL", "Boot the ", "It allows ")):
            line = line.replace("Omarchy", "Anser")
        if line.lstrip().startswith(("linux ", "chainloader ", "APPEND ")) and "archisobasedir=" in line:
            line = re.sub(r"(?<=\S)\s*$", " " + mount_arg + "\n", line)
        lines.append(line)
        if line.strip() == "terminal_output gfxterm":
            lines.append("    insmod png\n    background_image /boot/syslinux/splash.png\n")
    out.write_text("".join(lines))

# The kernel unpacks consecutive newc archives in order. Override the single
# Plymouth asset while preserving the upstream early microcode and modules.
with tempfile.TemporaryDirectory(dir=target.parent) as stage:
    stage = Path(stage)
    bitmap = stage / plymouth
    bitmap.parent.mkdir(parents=True)
    bitmap.write_bytes(png)
    overlay = subprocess.check_output(["bsdtar", "--format=newc", "--uid", "0", "--gid", "0",
                                       "-cf", "-", "-C", stage, plymouth])
    for kernel in ("linux-omarchy", "linux-t2"):
        name = f"arch/boot/x86_64/initramfs-{kernel}.img"
        out = path(name)
        extract(name, out)
        with out.open("ab") as output:
            output.write(b"\0" * (-output.tell() % 4))
            output.write(overlay)
