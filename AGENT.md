Anser is the C program that applies ASR profiles to Omarchy. The system profile uses libalpm for package changes. Personal preferences run with the account owner's permissions.

Run `make test` for the fast tests. Run `make test-vm` to exercise the installed CLI, recovery paths, desktop session and UEFI boot in a disposable QEMU guest.

Run `./anserize.py omarchy-4.5.0-x86.iso` to prepare an installation image. The builder applies `root.profile.asr` inside the image. The installer distributes `user.profile.asr` as a personal template.
