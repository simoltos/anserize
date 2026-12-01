#!/usr/bin/bash
set -euo pipefail

profile=$1
image_build=false
if mountpoint -q /mnt/anserize-input; then image_build=true; fi
declare -A installed=() explicit=()
mapfile -t desired < <(jq -r '.packages.install[]?' "$profile")
mapfile -t unwanted < <(jq -r '.packages.remove[]?' "$profile")
while IFS= read -r name; do installed["$name"]=1; done < <(pacman -Qq)
while IFS= read -r name; do explicit["$name"]=1; done < <(pacman -Qqe)

missing=()
keep=()
drop=()
early=()
for name in "${desired[@]}"; do
  if [[ ! ${installed[$name]+yes} ]]; then
    missing+=("$name")
  elif [[ ! ${explicit[$name]+yes} ]]; then
    keep+=("$name")
  fi
done
for name in "${unwanted[@]}"; do
  [[ ${installed[$name]+yes} ]] || continue
  if [[ $name == neovim ]] && jq -e '.editor.remove_neovim == true' "$profile" >/dev/null; then
    continue
  fi
  if [[ $name == nautilus || $name == nautilus-python ]] && jq -e '.packages.rc.folio' "$profile" >/dev/null; then
    early+=("$name")
  else
    drop+=("$name")
  fi
done

if (("${#keep[@]}")); then pacman -D --asexplicit -- "${keep[@]}"; fi
# Folio and Nautilus own the same D-Bus service file.
if (("${#early[@]}")); then pacman -R --noconfirm -- "${early[@]}"; fi
if (("${#missing[@]}")); then
  if "$image_build"; then
    bash /usr/lib/anser/install-packages.sh "$profile" "${missing[@]}"
  else
    mapfile -t pinned < <(jq -r '.packages.pinned_files[]?' "$profile")
    if (("${#pinned[@]}")); then pacman -U --needed --noconfirm -- "${pinned[@]}"; fi
    rest=()
    for name in "${missing[@]}"; do pacman -Qq -- "$name" >/dev/null 2>&1 || rest+=("$name"); done
    if (("${#rest[@]}")); then pacman -S --needed --noconfirm -- "${rest[@]}"; fi
  fi
fi
if (("${#drop[@]}")); then
  operation=-R
  if "$image_build"; then operation=-Rns; fi
  pacman "$operation" --noconfirm -- "${drop[@]}"
fi

installed=()
while IFS= read -r name; do installed["$name"]=1; done < <(pacman -Qq)
for name in "${desired[@]}"; do
  [[ ${installed[$name]+yes} ]] || { echo "Package $name is missing." >&2; exit 1; }
done
for name in "${early[@]}" "${drop[@]}"; do
  [[ ! ${installed[$name]+yes} ]] || { echo "Package $name is still installed." >&2; exit 1; }
done
if "$image_build" && version=$(jq -er '.packages.rc.folio.version' "$profile" 2>/dev/null); then
  [[ $(pacman -Q folio) == "folio $version" ]] || { echo "Wrong Folio version." >&2; exit 1; }
fi
