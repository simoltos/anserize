# Anserize

Anserize prepares an Omarchy x86_64 ISO file with the packages and desktop settings in `changes.toml`.

The supplied profile sets Ghostty as the default terminal with a font size of 12 pt. It removes Foot and Superwhisper.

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

## Remove an ISO file

Use the exact file name from `./anserize list`.

```sh
./anserize delete omarchy-4.5.0-x86-anserized.iso
```

This command also removes the matching `.sha256` and `.sig` files if they exist.
