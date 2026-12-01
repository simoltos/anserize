#!/usr/bin/bash
set -euo pipefail
scratch=/mnt/anserize-tmp
cache=/mnt/anserize-cache
keys="$scratch/keys"
pacman-key --gpgdir "$keys" --init
pacman-key --gpgdir "$keys" --populate archlinux omarchy

# Keep the sync databases and network settings from the ISO.
plan=$1
shift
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
mapfile -t pinned < <(jq -r '.packages.pinned_files[]?' "$plan")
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
  if pacman --config "$scratch/cache.conf" -Sp --needed -- "$@" > /dev/null; then
    pacman --config "$scratch/cache.conf" -S --needed --noconfirm -- "$@"
    exit 0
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
  "$templates/pacman-$channel.conf" >"$scratch/online.conf"
sed -i "/^\[omarchy\]/i Include = $pin_config" "$scratch/online.conf"
cp "$templates/mirrorlist-$channel" "$scratch/mirrorlist"
options=(--config "$scratch/online.conf" --gpgdir "$keys" --cachedir "$cache")
pacman "${options[@]}" -Sy --noconfirm
pacman "${options[@]}" -Sp --needed --print-format '%l' -- "$@" >"$scratch/urls"
pacman "${options[@]}" -S --needed --noconfirm -- "$@"
# Some repositories put the signature in the database. Keep a copy for offline use.
while IFS= read -r url; do
  name=${url##*/}
  if [[ $url == https://* && -f $cache/$name && ! -s $cache/$name.sig ]]; then
    if curl -fsSL --proto '=https' --max-time 25 "$url.sig" -o "$cache/$name.sig.part"; then
      mv -- "$cache/$name.sig.part" "$cache/$name.sig"
    else
      rm -f -- "$cache/$name.sig.part"
    fi
  fi
done <"$scratch/urls"
