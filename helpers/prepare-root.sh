#!/usr/bin/bash
set -Eeuo pipefail
exec >/dev/ttyS0 2>&1
export LC_ALL=C
trap 'echo "ANSERIZE_ERROR $LINENO"' ERR
root=/mnt/anserize-root
disk=/dev/disk/by-id/virtio-ANSERIZE_ROOT
mountpoint -q /run/anserize-input
test -b "$disk"
mkdir -p "$root"
mount -o subvol=omarchy-root,compress-force=zstd:15 "$disk" "$root"
if [[ -f /run/archiso/bootmnt/arch/x86_64/omarchy-root.sfs ]]; then
  btrfs filesystem resize max "$root"
fi
test -d "$root/var/lib/pacman/local"
mkdir "$root"/mnt/anserize-{input,tmp,cache}
mount --bind /run/anserize-input "$root/mnt/anserize-input"
mount -t tmpfs tmpfs "$root/mnt/anserize-tmp"
mount -t 9p -o trans=virtio,version=9p2000.L,msize=262144 anserize-cache "$root/mnt/anserize-cache"
ANSERIZE_CHANNEL=
if [[ -r /root/omarchy_mirror ]]; then ANSERIZE_CHANNEL=$(cat /root/omarchy_mirror); fi
# Make the build VM's network and DNS available in the temporary chroot.
for port in /sys/class/net/*; do
  [[ -e $port/device ]] || continue
  dev=${port##*/}
  ip link set "$dev" up
  ip -4 addr replace 10.0.2.15/24 dev "$dev"
  ip -4 route replace default via 10.0.2.2 dev "$dev" metric 1
  break
done
resolver=$root/etc/resolv.conf
old_resolver=$root/mnt/anserize-tmp/original-resolver
if [[ -e $resolver || -L $resolver ]]; then mv -- "$resolver" "$old_resolver"; fi
restore_dns() {
  rm -f -- "$resolver"
  if [[ -e $old_resolver || -L $old_resolver ]]; then mv -- "$old_resolver" "$resolver"; fi
}
trap restore_dns EXIT
printf 'nameserver 10.0.2.3\n' >"$resolver"
tar -xf /run/anserize-input/runtime.tar -C "$root"
install -d -m755 "$root/etc/anser" "$root/var/lib/anser"
install -m644 /run/anserize-input/root.profile.asr "$root/etc/anser/profile.asr"
arch-chroot -r "$root" /usr/bin/env ANSERIZE_CHANNEL="$ANSERIZE_CHANNEL" /usr/bin/anser apply --system
# The stock UKI contains the original unlock screen. With Anser branding, let
# the installer generate the boot image from the new artwork on the target.
prebuilt=$root/var/lib/omarchy-iso/prebuilt-uki.efi
if [[ -f $prebuilt ]] && jq -e '.branding.desktop == true' "$root/var/lib/anser/desktop.json" >/dev/null; then
  unlink "$prebuilt"
fi
if [[ -f /run/anserize-input/prepare-image-user.py ]]; then
  arch-chroot -r "$root" /usr/bin/python3 -BI /mnt/anserize-input/prepare-image-user.py
fi
arch-chroot -r "$root" sha256sum /usr/bin/anser /etc/anser/profile.asr
restore_dns
trap - EXIT
umount "$root"/mnt/anserize-{cache,tmp,input}
rmdir "$root"/mnt/anserize-{cache,tmp,input}
btrfs filesystem sync "$root"
fstrim "$root"
umount "$root"
sync
echo "ANSERIZE_OK changed"
