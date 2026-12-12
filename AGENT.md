Anser is the C program that applies ASR profiles to Omarchy. The system profile uses libalpm for package changes. Personal preferences run with the account owner's permissions.

Run `make test` for the fast tests. Run `make test-vm` to exercise the installed CLI, recovery paths, desktop session and UEFI boot in a disposable QEMU guest.

Run `./anserize.py omarchy-4.6.1-x86.iso --rebrand --activate-user-profile` to prepare an installation image with both profiles. The builder applies `root.profile.asr` inside the image. New accounts apply their own copy of `user.profile.asr` during Omarchy provisioning.

## Commits

Group changes that deliver one result in the same commit, together with their tests.
If additional work produces a result you can review separately, give it its own commit.

State the result in the commit title. Use the commit body to explain what changed and why it changed.
