# Anserize

Anser applies system and personal profiles to an installed Omarchy system. It uses libalpm for package transactions. Anserize can also prepare an Omarchy 4.5.0 x86_64 installation image with the same system profile.

## Install on Omarchy

Build Anser in the project directory. You need a C17 compiler, GNU Make, pkg-config, and the development files for json-c and libalpm.
The installed runtime uses Python 3.11 or later and Omarchy's system tools. Live package changes use Btrfs, Bubblewrap, the Omarchy snapshot command, and GnuPG. On UEFI systems, the rehearsal also uses the FAT filesystem tools.

```sh
make anser
./anser check --system root.profile.asr
./anser check --user user.profile.asr
sudo make install
```

On a new installation, the installer copies the system profile from the checkout to `/etc/anser/root.profile.asr`. Read it before the first apply. The supplied profile selects Firefox, Folio, Ghostty, QEMU Desktop, Voxtype, and cjson, among other changes.

To update an existing installation, run `sudo make update` from the checkout. Both Make targets copy missing or changed runtime files and preserve active profiles. An unprivileged Make invocation prints a warning and updates the template in `$XDG_DATA_HOME/anser/`, normally `~/.local/share/anser/`.

When upgrading from a single mixed profile, the installer splits its supported settings once. It saves the original as `/etc/anser/root.profile.asr.previous` when it splits the file. Each existing desktop account that lacks a personal profile receives its personal settings. New accounts start with Omarchy's defaults.

## Apply a profile

| Command | Operation |
| --- | --- |
| `anser check --system` or `anser check --user` | Validate a profile and report errors with the file and line. |
| `anser diff --system` or `anser diff --user` | Inspect changes in the selected scope. |
| `anser apply --user` | Apply the current account's preferences with its own permissions. |
| `sudo anser apply --system` | Apply the machine configuration and retry pending package requests. |
| `sudo anser apply` | Apply the system profile, then apply each desktop account's profile as its owner. |

You can use `doas` for the privileged commands. An unprivileged `anser apply` prints a warning and applies the current user's profile. The explicit `--user` command requires no elevation.

To adopt the supplied personal profile, first check whether `~/.config/anser/user.profile.asr` already exists. If it is absent, run these commands as the desktop user.

```sh
install -d -m700 ~/.config/anser
install -m600 /usr/share/anser/user.profile.asr ~/.config/anser/user.profile.asr
```

Edit your personal profile, then run `anser diff --user` and `anser apply --user`. The supplied profile enables natural scrolling, a horizontal three-finger workspace gesture, and workspace creation past the last workspace. It also selects Firefox extensions. Supply the signed local XPI files before installation if you select those extensions. [Settings and extension sources](PROFILE.md)

Anser reloads Hyprland in an active session when it changes the input settings. With no active session, Hyprland reads them at the next login. If a package transaction changes the kernel or microcode, Anser prints **SYSTEM REBOOT REQUIRED**. An updated Anser executable takes effect at its next invocation.

## Install a package

```sh
sudo anser install cjson
```

Anser verifies the package and records it in `packages.install` in the active system profile. An existing dependency can become an explicit request without a reinstall. You can also edit the list with `sudoedit /etc/anser/root.profile.asr` and run `sudo anser apply --system`.

Anser reads the configured repositories, mirrors, cache paths, and signature settings through `pacman-conf`. It tries the active catalogs first. When a request needs new catalogs, Anser verifies them separately and prepares a consistent repository upgrade. A cache entry must contain the files needed for signature verification.

Before a live package change, Anser rehearses the transaction on a writable Btrfs snapshot. On an Omarchy UEFI installation, boot hooks see a private copy of the FAT boot filesystem. The rehearsal checks package versions and hooks. When libraries change, it also checks the loader for installed executables outside the configured repositories.

For an application-specific check, install a root-owned executable under `/etc/anser/checks.d/`. Keep the directory and its checks writable only by root. Each check runs inside the candidate without network access and has 30 seconds to exit successfully.

Anser takes an Omarchy recovery snapshot before it commits to the running installation. A failed trial keeps the request pending. The timer checks pending requests every 15 minutes. To retry immediately, run `sudo anser retry`.

If a write to the live system is interrupted, Anser retains the plan in `/var/lib/anser/interrupted-transaction.json`. Restore the pre-transaction snapshot or verify the repair before clearing that record. Boot files and effects on external services can require a separate check.

## Prepare an ISO

Use the system profile in the project directory. The personal profile is distributed as a template. The ISO builder requires Linux x86_64, access to `/dev/kvm`, and the build tools listed above. It also requires QEMU x86_64 with 9p, `7z`, `zstd`, `xorriso`, `unsquashfs`, `gpgv`, `curl`, GNU tar and GNU Coreutils. Both Python tools also search `.local/tools/bin/`.

```sh
./iso.py list
./anserize.py omarchy-4.5.0-x86.iso
```

You can put the original ISO and its detached signature in `iso/` before running the builder. Otherwise, Anserize downloads the required original when it needs to rebuild. It verifies its checksum and signature. It keeps a separate cache of packages and uses temporary files for the source image.

Anserize publishes `iso/omarchy-4.5.0-x86-anserized.iso` and its SHA-256 file after verification. A successful build replaces the previous ISO. Run the same command after changing the system profile. Add `--rebrand` to change the installer artwork. This option also requires Pillow and `bsdtar`. To delete the active ISO and its sidecars, use `./iso.py delete NAME.iso` with its exact name.

## Test in a VM

The test VM requires `qemu-img`, OVMF, OpenSSH and OpenSSL. Install `qemu-desktop` for the graphical path, including SDL and OpenGL.

```sh
make test
./try.py exec -- uname -r
make test-vm
```

The first VM run installs the active ISO on a virtual disk. A changed ISO gets a new disk. The previous disk is retired after the new guest passes its SSH boot check. The `exec` command uses a disposable disk overlay and returns the remote command's exit status. It also works when no test disk exists yet. [Test cases and recovery checks](test/README.md)

Run `./try.py` to open the persistent desktop. Sign in as `tester` with password `12`. The graphical guest shares `~/Samples` with `vm/samples/` on the host. When the ISO directory is empty, the tools can use the current installed test disk.
