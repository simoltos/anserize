# Anserize

Anser applies system and personal profiles to an installed Omarchy system. It uses libalpm for package transactions. Anserize can also prepare an Omarchy x86_64 installation image with the same system profile.

## Install on Omarchy

Build Anser in the project directory. You need a C17 compiler, GNU Make, pkg-config, and the development files for json-c and libalpm.
The installed runtime uses Python 3.11 or later and Omarchy's system tools. Live package changes use Btrfs, Bubblewrap, the Omarchy snapshot command, and GnuPG. On UEFI systems, the rehearsal also uses the FAT filesystem tools.

```sh
make anser
./anser check --system root.profile.asr
./anser check --user user.profile.asr
make install
```

Run `make install` for both installation and updates. It requests administrator privileges for the system files. It leaves the active profiles under their owners' control.

To use both profiles from a checkout for one operation, run:

```sh
anser diff --system ./root.profile.asr --user ./user.profile.asr
sudo anser apply --system ./root.profile.asr --user ./user.profile.asr
```

Each desktop account applies the selected personal settings with its own permissions. Subsequent commands use their normal profile paths. Select the same two files for an update to keep these settings through the release migration.

## Apply a profile

On an installed system, run `make apply-user` from the checkout to apply its personal profile as the desktop user.
It uses Bubblewrap to run the checkout's Anser build with your account's permissions.
Use `make apply-user USER_PROFILE=/path/to/profile.asr` to select another personal profile.

| Command | Operation |
| --- | --- |
| `anser check --system` or `anser check --user` | Validate a profile and report errors with the file and line. |
| `anser diff --system` or `anser diff --user` | Inspect changes in the selected scope. |
| `anser apply --user` | Apply the current account's preferences with its own permissions. |
| `sudo anser apply --system` | Apply the machine configuration and retry pending package requests. |
| `sudo anser apply` | Apply the system profile, then apply each desktop account's profile as its owner. |

You can use `doas` for profile application and package installation. An unprivileged `anser apply` prints a warning and applies the current user's profile. The explicit `--user` command requires no elevation.

To adopt the supplied personal profile, first check whether `~/.config/anser/profile.asr` already exists. If it is absent, run these commands as the desktop user.

```sh
install -d -m700 ~/.config/anser
install -m600 /usr/share/anser/user.profile.asr ~/.config/anser/profile.asr
```

Edit your personal profile, then run `anser diff --user` and `anser apply --user`. The supplied profile enables natural scrolling, a horizontal three-finger workspace gesture, and workspace creation past the last workspace. It also selects Firefox extensions. Supply the signed local XPI files before installation if you select those extensions. [Settings and extension sources](PROFILE.md)

Anser reloads Hyprland in an active session when it changes the input settings. With no active session, Hyprland reads them at the next login. If a package transaction changes the kernel or microcode, Anser prints **SYSTEM REBOOT REQUIRED**. An updated Anser executable takes effect at its next invocation.

## Update Omarchy

From the desktop account's terminal, run:

```sh
sudo anser update --system ./root.profile.asr --user ./user.profile.asr
```

With no paths, `sudo anser update` reads the installed system and personal profiles. Supply both paths if you keep your profiles in a checkout. With no elevation, `anser update` updates only the current account's mise tools. The installer configures sudo to keep the caller's terminal for `anser update`. Omarchy can then reuse the existing authorization during a long update.

Anser tests the selected repository packages and profiles on a Btrfs snapshot. It uses a private copy of the boot partition and the desktop accounts' home directories. When the profile selects Firefox, the installed web-app launcher must open a local test URL in Firefox.

Omarchy runs its release update and migrations in the active system. Its session migrations can require running services and hardware. Anser checks their script syntax before the main transaction. It rehearses additional repository transactions requested by migrations before pacman writes their files. Omarchy handles AUR updates when the system profile permits them.

Anser reapplies the profiles and checks the declared packages. It checks the configured locale, keyboard settings, stored weather location, mount layout and encrypted devices. Omarchy can change Btrfs compression and access-time settings during a release update.

Anser forwards command output to the terminal during the update and records it in `/var/lib/anser/update.log`. Personal updates use `~/.local/state/anser/update.log`. Commands such as Omarchy and mise can use their terminal colors and progress displays. With redirected output, commands use their normal pipe or file output. For direct libalpm operations, Anser shows download sizes, package operations and hook descriptions from the library.

After the update finishes, restart if Anser prints **SYSTEM REBOOT REQUIRED**. After a failure, read the log and repeat the command with the same profiles to resume. An interrupted package write requires verification before Anser can continue. Keep the recovery record until the package database and files agree.

During a live package transaction, Anser keeps a hard link to its libalpm lock. After an interrupted rehearsal, retry the same command. Anser can release its abandoned lock when the link still identifies it and the previous worker has exited. A different package manager's lock stays under that manager's control. If live writes started, follow the recovery instructions before retrying.

## Install a package

```sh
sudo anser install cjson
```

Anser verifies the package and records it in `packages.install` in the active system profile. An existing dependency can become an explicit request without a reinstall. You can also edit the list with `sudoedit /etc/anser/profile.asr` and run `sudo anser apply --system`.

Anser reads the configured repositories, mirrors, cache paths, and signature settings through `pacman-conf`. It tries the active catalogs first. When a request needs new catalogs, Anser verifies them separately and prepares a consistent repository upgrade. A cache entry must contain the files needed for signature verification.

Before a live package change, Anser rehearses the transaction on a writable Btrfs snapshot. On an Omarchy UEFI installation, boot hooks see a private copy of the FAT boot filesystem. The rehearsal checks package versions and hooks. When libraries change, it also checks the loader for installed executables outside the configured repositories.

For an application-specific check, install a root-owned executable under `/etc/anser/checks.d/`. Keep the directory and its checks writable only by root. Each check runs inside the candidate without network access and has 30 seconds to exit successfully.

Anser takes an Omarchy recovery snapshot before it commits to the running installation. A failed trial keeps the request pending. The timer checks pending requests every 15 minutes. To retry immediately, run `sudo anser retry`.

If a write to the live system is interrupted, Anser retains the plan in `/var/lib/anser/interrupted-transaction.json`. Restore the pre-transaction snapshot or verify the repair before clearing that record. Boot files and effects on external services can require a separate check.

## Prepare an ISO

Use the system profile in the project directory. The ISO builder requires Linux x86_64, access to `/dev/kvm`, and the build tools listed above. It also requires QEMU x86_64 with 9p, `7z`, `zstd`, `xorriso`, `unsquashfs`, `gpgv`, `curl`, GNU tar and GNU Coreutils. Omarchy 4.6.1 also uses `mksquashfs` and `btrfstune`. Both Python tools also search `.local/tools/bin/`.

```sh
./iso.py list
./anserize.py omarchy-4.6.1-x86.iso --rebrand --activate-user-profile
```

You can put the original ISO and its detached signature in `iso/` before running the builder. Otherwise, Anserize downloads the required original when it needs to rebuild. It verifies its checksum and signature. It keeps a separate cache of packages and uses temporary files for the source image.

With `--activate-user-profile`, each new account receives its own copy of `user.profile.asr` at `~/.config/anser/profile.asr`. Omarchy applies it as that user during account setup. The builder includes the declared Firefox extensions and mise agents for offline setup. Omit the option to distribute the personal profile as a template for manual use.

Anserize publishes `iso/omarchy-4.6.1-x86-anserized.iso` and its SHA-256 file after verification. Use the same command to replace an older project ISO or rebuild after editing a profile. The builder also accepts the pinned 4.5.0 x86_64 release. The optional `--rebrand` applies Anser artwork to the installer and requires Pillow and `bsdtar`. To delete the active ISO and its sidecars, use `./iso.py delete NAME.iso` with its exact name.

## Test in a VM

The test VM requires `qemu-img`, OVMF, OpenSSH and OpenSSL. Install `qemu-desktop` for the graphical path, including SDL and OpenGL.

```sh
make test
./try.py exec -- uname -r
make test-vm
```

The first VM run installs the active ISO on a virtual disk. A changed ISO gets a new disk. The previous disk is retired after the new guest passes its SSH boot check. The `exec` command uses a disposable disk overlay and returns the remote command's exit status. It also works when no test disk exists yet. [Test cases and recovery checks](test/README.md)

Run `./try.py` to open the persistent desktop. Sign in as `tester` with password `12`. For a fresh Omarchy 4.6.1 VM, enter the same test password at the disk unlock screen. Headless checks unlock the test disk automatically. The installer receives these test credentials on a separate virtual drive. The graphical guest shares `~/Samples` with `vm/samples/` on the host. When the ISO directory is empty, the tools can use the current installed test disk.
