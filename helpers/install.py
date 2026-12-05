"""Install changed runtime files. Active ASR profiles belong to their owners."""

from pathlib import Path
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile


def main(archive, destination):
    if not destination and os.geteuid():
        elevate = shutil.which("sudo") or shutil.which("doas")
        if not elevate:
            sys.exit("Run make install with administrator privileges.")
        os.execv(elevate, [elevate, sys.executable, "-BI", __file__, archive, destination])
    root = Path(destination or "/")
    fresh = not (root / "usr/bin/anser").exists()
    changed = False
    with tempfile.TemporaryDirectory() as work:
        stage = Path(work)
        with tarfile.open(archive) as source:
            source.extractall(stage, filter="data")
        # tarfile's data filter adds owner write permission to regular files.
        sudoers = stage / "etc/sudoers.d/50-anser-update"
        sudoers.chmod(0o440)
        if not destination and Path("/usr/bin/visudo").is_file():
            subprocess.run(["/usr/bin/visudo", "-cf", sudoers],
                           stdout=subprocess.DEVNULL, check=True)
        for src in sorted(stage.rglob("*")):
            target = root / src.relative_to(stage)
            if src.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if src.is_symlink():
                if target.is_symlink() and target.readlink() == src.readlink():
                    continue
            elif (target.is_file() and not target.is_symlink() and
                  stat.S_IMODE(target.stat().st_mode) == stat.S_IMODE(src.stat().st_mode) and
                  target.read_bytes() == src.read_bytes()):
                continue
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                new = Path(tmp) / src.name
                if src.is_symlink():
                    new.symlink_to(src.readlink())
                else:
                    shutil.copy(src, new)
                new.replace(target)
            changed = True
    for name in ("etc/anser", "var/lib/anser"):
        (root / name).mkdir(parents=True, exist_ok=True)
    if not destination and Path("/run/systemd/system").is_dir():
        if changed:
            subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "start", "anser-retry.timer"], check=True)
    print("Anser installed." if fresh else "Anser updated." if changed else "Anser is up to date.")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        sys.exit(f"Anser installation failed: {error}")
