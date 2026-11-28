# Anserize

Anserize prepares an Omarchy x86_64 ISO file with the packages and desktop settings in `changes.toml`.

The supplied profile sets Ghostty as the default terminal with a font size of 12 pt. It removes Foot, Superwhisper, and Moonlight. It removes the launchers for Basecamp, Discord, Zoom, HEY, and the four Google apps listed in `changes.toml`. YouTube stays available. The profile sets no default mail application.

Firefox replaces Chromium. The dock, shortcuts, and Omarchy web app commands open the remaining sites in the default Firefox profile. Anserize preserves an existing Firefox site registry.

Folio replaces Nautilus in the dock, file manager shortcuts, and Firefox file dialogs. On Omarchy 4.5.0, the profile uses one signed Folio package from the Omarchy release candidate channel. The installed system stays on the stable channel.

Readest replaces Evince and Papers. It opens PDF and EPUB files by default.

The system prepares the Copy URL, Download Video, and WhatsApp Slim add-ons. The unsigned files are in `/usr/local/lib/anserize/firefox/unsigned/` on the installed system. To install the add-ons automatically, put the Mozilla-signed files in `iso/firefox-addons/` before you apply the profile. Use the file names `copy-url.xpi`, `yt-dlp.xpi`, and `whatsapp-slim.xpi`.

The desktop profile was tested with Omarchy 4.5.0 on the stable channel. The tests covered a system update and a reinstall of the `omarchy` and `omarchy-settings` packages. Omarchy 4.6.0-rc1 changes how it sets the default browser and loads regional shortcuts. That release requires a separate profile update and test.

## Requirements

Use an x86_64 Linux system. Your account must have read and write access to `/dev/kvm` and these tools are required within your system:

- Python 3.11 or later
- QEMU for x86_64 (`qemu-system-x86_64`) with KVM and 9p file sharing
- 7-Zip (`7z`), `zstd`, and `xorriso`
- SquashFS tools (`unsquashfs` and `mksquashfs`)
- GnuPG (`gpgv`), `curl`, and GNU Coreutils (`cp`, `dd`, and `env`)

## Prepare an ISO file

1. To see the ISO files, use `./anserize list` in the project directory. The command makes the `iso/` directory if necessary. If the directory is empty, the command gives no output.
2. Put an official Omarchy x86_64 ISO file in `iso/`. This example uses `omarchy-4.5.0-x86.iso`. [Omarchy releases](https://github.com/omacom/omarchy/releases)
3. If you have the matching `.iso.sig` file, put it next to the ISO file. Anserize can also download the signature from Omarchy if you keep the original ISO file name.
4. If you need different settings, change `changes.toml`.
5. To prepare this ISO file, use the following command.

   ```sh
   ./anserize omarchy-4.5.0-x86.iso
   ```

Anserize uses signed packages from its cache. It downloads missing packages from the official mirrors.

After a successful check of the new ISO file, Anserize replaces the input file with `iso/omarchy-4.5.0-x86-anserized.iso`.

If you use the same command again with the same profile, Anserize keeps the file contents and the modification time.

## Try an ISO file

Use an Omarchy ISO with support for unattended installation from a `cidata` drive. Run `./try` to open the VM. If `iso/` contains more than one ISO file, select one from the list. You can also give the file name directly.

```sh
./try omarchy-4.5.0-x86-anserized.iso
```

The first run installs the ISO on an unencrypted 48 GiB virtual disk that grows as needed. At the desktop login, enter the user name `tester` and the password `12`. This command also requires `qemu-img`, x86_64 OVMF firmware, QEMU with SDL and OpenGL, OpenSSH, and OpenSSL.

Anserize checks the SHA-256 of the ISO. The same contents open the same disk, even if the file name changes. New contents get a new disk. The last selected disk is at `vm/current/disk.qcow2`. If `iso/` is empty, `./try` opens that disk.

Open `~/Samples` in Folio. Open `Reading.pdf` or `Reading.epub` to try Readest. The folder also contains two linked Markdown notes, a JPEG image, and an MP4 video. The files are in `vm/samples/` on the host. If your user or group ID differs from 1000, `try` uses `unshare` from util-linux to give the test user access to private files that you add on the host.

## Remove an ISO file

Use the exact file name from `./anserize list`.

```sh
./anserize delete omarchy-4.5.0-x86-anserized.iso
```

This command also removes the matching `.sha256` and `.sig` files if they exist.
