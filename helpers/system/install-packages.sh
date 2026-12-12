#!/usr/bin/bash
set -euo pipefail
scratch=/mnt/anserize-tmp
cache=/mnt/anserize-cache
keys="$scratch/keys"
pacman-key --gpgdir "$keys" --init
pacman-key --gpgdir "$keys" --populate archlinux omarchy

# Keep the sync databases and network settings from the ISO.
packages=$1
# The installation filesystem has no ESP. Omarchy's ISO builder defers these
# hooks until its installer has mounted the target's boot partition.
hooks="$scratch/image-boot-hooks"
mkdir -p "$hooks"
for hook in 60-mkinitcpio-remove 60-limine-mkinitcpio-remove-pre 80-limine-efi-deploy \
            90-limine-mkinitcpio-remove-post 90-mkinitcpio-install 90-omarchy-boot-splash \
            91-omarchy-initcpio-rebuild; do
  ln -sfn /dev/null "$hooks/$hook.hook"
done
sync_created=
if [[ ! -d /var/lib/pacman/sync ]]; then
  mkdir /var/lib/pacman/sync
  sync_created=1
fi
mount -t tmpfs tmpfs /var/lib/pacman/sync
cleanup() {
  umount /var/lib/pacman/sync
  if [[ -n $sync_created ]]; then rmdir /var/lib/pacman/sync; fi
}
trap cleanup EXIT
shopt -s nullglob
mapfile -t pinned < <(jq -r '.pinned_files[]?' "$packages")
pin_config="$scratch/pinned.conf"
: > "$pin_config"
if ((${#pinned[@]})); then
  mkdir -p "$scratch/pinned"
  for pin in "${pinned[@]}"; do ln -s "$pin" "$pin.sig" "$scratch/pinned/"; done
  repo-add -q --include-sigs "$scratch/pinned/anserize-pinned.db.tar.gz" "${pinned[@]}"
  cp "$scratch/pinned/anserize-pinned.db.tar.gz" /var/lib/pacman/sync/anserize-pinned.db
  cat > "$pin_config" <<CONF
[anserize-pinned]
Server = file://$scratch/pinned
SigLevel = Required DatabaseOptional
CONF
fi
cat >"$scratch/cache.conf" <<CONF
[options]
Architecture = auto
GPGDir = $keys
CacheDir = $cache
HookDir = /etc/pacman.d/hooks
HookDir = $hooks
SigLevel = Required DatabaseOptional
LocalFileSigLevel = Required
Include = $pin_config
CONF
archives=()
for signature in "$cache"/*.pkg.tar.*.sig; do
  archive=${signature%.sig}
  if [[ -f $archive ]]; then archives+=("$archive"); fi
done
if (("${#archives[@]}")); then
  repo-add -q -p --include-sigs "$scratch/anserize.db.tar.gz" "${archives[@]}"
  cp "$scratch/anserize.db.tar.gz" /var/lib/pacman/sync/anserize.db
  cat >>"$scratch/cache.conf" <<CONF
[anserize]
Server = file://$cache
CONF
fi
if ((${#pinned[@]} || ${#archives[@]})); then
  if /usr/bin/anser _packages cached "$packages" "$scratch/cache.conf"; then
    exit 0
  else
    status=$?
    if (( status != 75 )); then exit "$status"; fi
  fi
fi

channel=$ANSERIZE_CHANNEL
if [[ -z $channel ]]; then
  server=$(pacman-conf --repo omarchy Server 2>/dev/null || true)
  if [[ $server =~ https://pkgs\.omarchy\.org/(stable|rc|edge)/ ]]; then channel=${BASH_REMATCH[1]}; fi
fi
case $channel in stable|rc|edge) ;; *) echo 'Unknown Omarchy package channel.' >&2; exit 1 ;; esac
templates=/usr/share/omarchy/default/pacman
sed -E -e "s|/etc/pacman.d/mirrorlist|$scratch/mirrorlist|g" \
  -e '/^\[options\]/a SigLevel = PackageRequired PackageTrustedOnly' \
  -e '/^[[:space:]]*SigLevel[[:space:]]*=/s/$/ PackageRequired PackageTrustedOnly/' \
  -e '/^[[:space:]]*DownloadUser[[:space:]]*=/d' \
  "$templates/pacman-$channel.conf" >"$scratch/online.conf"
sed -i "/^\[omarchy\]/i HookDir = /etc/pacman.d/hooks\nHookDir = $hooks\nInclude = $pin_config" "$scratch/online.conf"
cp "$templates/mirrorlist-$channel" "$scratch/mirrorlist"
sed -i "/^\[options\]/a GPGDir = $keys\nCacheDir = $cache" "$scratch/online.conf"
/usr/bin/anser _packages image "$packages" "$scratch/online.conf"
