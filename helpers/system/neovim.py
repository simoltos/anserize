"""Leave new users with stock Neovim after Omarchy finalizes the system."""

import errno
import re
import subprocess
from pathlib import Path


def nvim_package_files():
    installed = subprocess.check_output(["pacman", "-Qq"], text=True).splitlines()
    if "omarchy-nvim" not in installed:
        return []
    return subprocess.check_output(["pacman", "-Qlq", "omarchy-nvim"], text=True).splitlines()


def remove_omarchy_nvim(remove_editor):
    installed = subprocess.check_output(["pacman", "-Qqe"], text=True).splitlines()
    if remove_editor:
        present = subprocess.check_output(["pacman", "-Qq"], text=True).splitlines()
        drop = [p for p in ("omarchy-nvim", "neovim") if p in present]
        if drop:
            subprocess.run(["pacman", "-R", "--noconfirm", "--", *drop], check=True)
        return
    if "neovim" not in installed:
        raise ValueError("Install neovim explicitly before removing omarchy-nvim.")
    if nvim_package_files():
        subprocess.run(["pacman", "-R", "--noconfirm", "omarchy-nvim"], check=True)


def set_stock_neovim(local, write):
    # Omarchy 4.5 checks the package inventory before creating the first user.
    # Keep that inventory until system setup, but keep its editor config out of new homes.
    skeleton = Path("/etc/skel")
    paths = [
        Path(name) for name in nvim_package_files()
        if name.startswith(("/etc/skel/.config/nvim/", "/etc/skel/.local/share/nvim/"))
    ]
    changed = False
    for path in sorted(paths, key=lambda item: len(item.parts), reverse=True):
        if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(skeleton)):
            continue
        if path.is_dir() and not path.is_symlink():
            try:
                path.rmdir()
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY):
                    raise
            else:
                changed = True
        elif path.is_file() or path.is_symlink():
            path.unlink()
            changed = True

    script = Path("/usr/bin/omarchy-apply-system")
    text = script.read_text()
    anchor = '\nsource "$OMARCHY_INSTALL/config/all.sh"\n'
    command = f'/usr/bin/python3 -B {local}/manage.py stock-neovim'
    if command not in text:
        if anchor not in text:
            raise ValueError("Cannot find Omarchy's system setup step.")
        changed |= write(script, text.replace(anchor, f'\n{command}\n' + anchor, 1))
    upgrade = Path("/usr/bin/omarchy-upgrade-to-quattro")
    if upgrade.is_file():
        changed |= write(upgrade, re.sub(r"(?m)^([ \t]+)omarchy-nvim$", r"\1neovim", upgrade.read_text()))
    return changed


def set_cmdline(editor, write):
    if editor.get("cmdline") != "bottom":
        return False
    path = Path("/etc/skel/.config/nvim/lua/plugins/anserize-cmdline.lua")
    return write(
        path,
        'return { { "folke/noice.nvim", opts = { cmdline = { view = "cmdline" } } } }\n',
    )
