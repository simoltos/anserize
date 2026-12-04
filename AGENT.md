Anser is the C program that applies ASR profiles to Omarchy. The system profile uses libalpm for package changes. Personal preferences run with the account owner's permissions.

Run `make test` for the fast tests. Run `make test-vm` to exercise the installed CLI, recovery paths, desktop session and UEFI boot in a disposable QEMU guest.

Run `./anserize.py omarchy-4.5.0-x86.iso` to prepare an installation image. The builder applies `root.profile.asr` inside the image. The installer distributes `user.profile.asr` as a personal template.

## Commits

Group changes that deliver one result in the same commit, together with their tests.
If additional work produces a result you can review separately, give it its own commit.

State the result in the commit title. Use the commit body to explain what changed and why it changed.
