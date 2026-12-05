# Verify Anser

Run the fast tests from the project directory.

```sh
make test
```

These tests cover the parser, profile scopes, package database errors, incremental installation, managed system files, and desktop icon settings. They use temporary directories.

## Run the installed CLI

Prepare the project ISO, then run `make test-vm` as the desktop user. The runner shares the headless installation and SSH code with `try.py exec`. It compiles the checkout in a disposable guest and installs the runtime there.

The package tests generate a signing key and two local mirrors in the guest. The fixture packages include executable files linked to two incompatible versions of a shared library. Each scenario has a separate Btrfs root and local package database. All package changes under test use the installed Anser CLI. Native pacman controls demonstrate the failure modes for comparison.

| Scenario | What the test checks |
| --- | --- |
| New package, dependency, repeat install | Package contents, install reason, and profile entry. |
| Adopt an installed dependency | Record it once, preserve its version, and retain it when the profile releases it. |
| System profile drift and Folio updates | Restore the missing stock application and upgrade Folio from the configured repository. |
| Partial upgrade control | Two dependency conflicts precede a transaction that succeeds but breaks an ELF reader. |
| Full repository upgrade control | A rebuilt reader works. A program outside the catalog can still lose its library. |
| Trial installation and later rebuild | Keep the working application and profile. Retry automatically with the compatible signed release. |
| Post-transaction hook failure | A native transaction can commit despite the hook error. Anser detects the error on its trial copy. |
| Administrator's application check | A failed program check blocks the live commit. Check side effects stay in the trial. |
| Unexpected live-only failure | Retain the recovery record and outstanding request. A later retry cannot report false success. |
| Missing target or dependency | Preserve the request. Complete independent work and report an incomplete apply. Retry after publication. |
| File collision | Preserve the existing personal file, package inventory, and profile. |
| Incomplete mirror, damaged archive or cache | Fetch a valid archive from another configured source. |
| Invalid catalog or package signature | Keep the active catalogs and installation. Accept a corrected, trusted publication. |
| Offline installation | Use the previous verified catalog and a complete signed cache. Wait when the signature is unavailable. |
| Temporary or persistent native lock | Wait for the owner, or retain the request and retry later. |
| Process death and concurrent requests | Recover after the client dies or the profile becomes read-only. Retain both writers' choices without reinstalling. |
| Restricted user session | Deny direct package tools by name, absolute path and interpreter. Exercise a narrowly authorized install through sudo. |
| Unreadable local inventory | Reproduce the stock Omarchy helper's missing-package result. Require Anser to return a database error. |
| Personal profile removal | Restore managed defaults for its owner. A new account starts with the Omarchy defaults. |

A second test uses the guest's real system database and desktop. It checks system-only apply, independent preferences for two accounts, Hyprland reload, scroll direction and workspace switching. Finally, it reboots through UEFI and checks the new boot ID, profile and package inventory over SSH.

The executable restrictions belong to the isolated test. The installed system keeps its distribution tools. The rehearsal verifies a candidate before a separate live commit. Recovery after an actual live write failure uses the system snapshot and transaction record.


## Verify a release upgrade

Start an installed test VM on the earlier release. Record the Omarchy version and the boot ID. Install the checkout with `make install`.

```sh
sudo anser update --system ./root.profile.asr --user ./user.profile.asr
anser diff --system ./root.profile.asr --user ./user.profile.asr
pacman -Q omarchy cjson qemu-desktop voxtype-bin folio
```

Check that `omarchy-migrate --pending` lists no migrations. Its exit status is 1 when the list is empty. If Anser requests a reboot, restart the VM. Verify that the boot ID changes and that the selected packages and personal settings remain active.
