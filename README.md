# Anserize

Anserize prepares an Omarchy 4.5.0 installation image for x86_64. Anser reads your profile and applies its settings to the system in the image. It uses `pacman` for package changes. After installation, you can use Anser to change some settings on the same system.

## Requirements

Use an x86_64 Linux host with read and write access to `/dev/kvm`.

| Task | Host tools |
| --- | --- |
| Build Anser | C17 compiler, GNU Make, `pkg-config`, json-c library and headers |
| Prepare the ISO | Build tools listed above, Python 3.11 or later, QEMU for x86_64 with KVM and 9p, `7z`, `zstd`, `xorriso`, `unsquashfs`, `gpgv`, `curl`, GNU tar and GNU Coreutils |
| Additional tools for `--rebrand` | Python Pillow and `bsdtar` |
| Additional tools for the test VM | QEMU support for SDL and OpenGL, `qemu-img`, x86_64 OVMF firmware, OpenSSH and OpenSSL |

Both `anserize.py` and `try.py` also search `.local/tools/bin/` for executable files.

## Prepare an ISO

1. Edit `profile.asr` in the project directory. If you select local Firefox extensions, put their signed XPI files in `.local/firefox-addons/`. [Profile reference](PROFILE.md)
2. Run `./iso.py list` to create the `iso/` directory and list its contents.
3. If you have the original ISO, put it in `iso/`. If you have the matching `.iso.sig` file, put it beside the ISO.
4. From the project directory, run the command below.

   ```sh
   ./anserize.py omarchy-4.5.0-x86.iso
   ```

If `iso/` is empty, Anserize uses the original image from its cache or downloads it. It checks the checksum and signature of the original. It also uses the package cache and downloads missing packages as needed.

Anserize writes the verified image to `iso/omarchy-4.5.0-x86-anserized.iso`. It replaces the input ISO if present. After you edit `profile.asr`, repeat the command to prepare the image again.

Add `--rebrand` to use the Anser artwork on the installation medium. The profile option `desktop.branding` controls the artwork on the installed system.

## Try the ISO

Run `./try.py` from the project directory. The first run installs the image on a virtual disk. Sign in as `tester` with the password `12`.

The same ISO contents open the same disk. When the ISO contents change, the tool checks the new installation before it removes the previous test disk. If `iso/` is empty, `./try.py` opens the current disk at `vm/current/disk.qcow2`. The VM shares `~/Samples` with `vm/samples/` on the host.

## Change the installed system

1. On the installed system, run `sudoedit /etc/anser/profile.asr`.
2. For example, change `font_size_pt = 12;` to `font_size_pt = 14;` in the Ghostty block.
3. Run `anser diff` to see the changes.
4. Run `sudo anser apply` to apply the profile.

## Manage ISO files

Run `./iso.py list` to see the ISO names. Keep one ISO in `iso/`. To delete an ISO and its checksum and signature files, use its exact name.

```sh
./iso.py delete omarchy-4.5.0-x86-anserized.iso
```
