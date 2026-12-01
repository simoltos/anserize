#!/bin/sh
# Install the sample share only in the test VM.
target=/home/tester/Samples
entry="anserize-samples $target 9p trans=virtio,version=9p2000.L,nofail,nodev,nosuid 0 0"
if [ -L "$target" ]; then
    echo "Samples is a symbolic link." >&2
    exit 1
fi
mkdir -p -- "$target"
if ! mountpoint -q "$target" && [ -n "$(ls -A -- "$target")" ]; then
    echo "Samples contains local files. Move them before mounting the share." >&2
    exit 1
fi
if ! grep -Fxq "$entry" /etc/fstab; then
    if awk -v target="$target" '$2 == target {found=1} END {exit !found}' /etc/fstab; then
        echo "Samples already has an entry in fstab." >&2
        exit 1
    fi
    printf '\n%s\n' "$entry" >> /etc/fstab
    systemctl daemon-reload
fi
mountpoint -q "$target" || mount "$target"
test "$(findmnt -n -o SOURCE --mountpoint "$target")" = anserize-samples
chown tester:tester -- "$target"
chmod u+rwx -- "$target"
