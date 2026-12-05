#!/usr/bin/bash
# Called by run.py on the disposable guest after the package fixtures finish.
set -euo pipefail
systemd-detect-virt --vm --quiet
test "$(id -u)" = 0
test -e /run/anser-vm-tests
anser check --system
anser install cjson
anser _packages inventory | jq -e 'has("cjson") and has("qemu-desktop") and has("voxtype-bin")'
qemu-system-x86_64 --version
voxtype --version
pacman -Dk
systemctl is-active --quiet anser-retry.timer
systemctl start anser-retry.service

useradd -m -s /bin/bash anser-second
for user in tester anser-second; do
  runuser -u "$user" -- mkdir -p "/home/$user/.config/anser"
done
runuser -u tester -- bash -c 'cat > ~/.config/anser/profile.asr' <<'PROFILE'
apps.ghostty.font_size_pt = 14;
desktop.touchpad.natural_scroll = true;
desktop.touchpad.workspace_swipe = true;
desktop.workspaces.dynamic = true;
PROFILE
runuser -u anser-second -- bash -c 'echo "apps.ghostty.font_size_pt = 17;" > ~/.config/anser/profile.asr'
anser apply --system
second=/home/anser-second/.config/ghostty/config
if test -f "$second" && grep -qx 'font-size = 17' "$second"; then
  echo "System apply wrote the personal profile." >&2
  exit 1
fi
anser apply
grep -qx 'font-size = 14' /home/tester/.config/ghostty/config
grep -qx 'font-size = 17' "$second"
test "$(stat -c '%U' "$second")" = anser-second

# Give this guest its own graphical session. SSH can query the compositor directly.
if systemctl is-active --quiet greetd; then
  grep -q '^\[initial_session\]$' /etc/greetd/config.toml
else
  mkdir -p /etc/sddm.conf.d
  printf '%s\n' '[Autologin]' 'User=tester' 'Session=hyprland-uwsm.desktop' >/etc/sddm.conf.d/99-anser-vm-test.conf
  systemctl restart sddm
fi
runuser -u tester -- bash -eu <<'CHECK'
export XDG_RUNTIME_DIR=/run/user/$(id -u)
for ((i=0; i<60; i++)); do
  signature=$(hyprctl -j instances 2>/dev/null | jq -r '.[0].instance // empty' 2>/dev/null || :)
  if [[ -n $signature ]]; then break; fi
  sleep 1
done
test -n "$signature"
export HYPRLAND_INSTANCE_SIGNATURE="$signature"
test -z "$(hyprctl configerrors)"
hyprctl -j getoption input:touchpad:natural_scroll | jq -e .bool
hyprctl -j getoption gestures:workspace_swipe_create_new | jq -e .bool
before=$(hyprctl -j activeworkspace | jq -r .id)
hyprctl dispatch 'hl.dsp.focus({ workspace = "9" })'
test "$(hyprctl -j activeworkspace | jq -r .id)" = 9
hyprctl dispatch "hl.dsp.focus({ workspace = \"$before\" })"
# Remove a setting and reconcile deliberate drift in an active session.
sed -i '/natural_scroll/d' ~/.config/anser/profile.asr
sed -i 's/^font-size = 14/font-size = 18/' ~/.config/ghostty/config
anser apply --user
test -z "$(hyprctl configerrors)"
hyprctl -j getoption input:touchpad:natural_scroll | jq -e '.bool == false'
grep -qx 'font-size = 14' ~/.config/ghostty/config
CHECK
echo 'PASS  system scope, two personal profiles and live Hyprland reload'

# The upstream updater can return success even when the restart cover aborts.
# Exercise its real service step over SSH with the release adapter in PATH.
notification_pid() {
  runuser -u tester -- env XDG_RUNTIME_DIR="/run/user/$(id -u tester)" busctl --user call \
    org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus GetConnectionUnixProcessID s org.freedesktop.Notifications
}
before=$(notification_pid)
cursor=$(journalctl -b -n 1 --show-cursor -o cat --no-pager | sed -n 's/^-- cursor: //p')
test -n "$cursor"
unshare --mount --propagation private -- python3 -IB - <<'PY'
from contextlib import redirect_stdout
import io
import pwd
import sys
import tempfile
sys.path.insert(0, "/usr/lib/anser")
import update

tester = pwd.getpwnam("tester")
with update.release_environment({"system": {"package_apps": {}}, "packages": {"remove": []}}) as path:
    update.account_command(tester, ["/usr/bin/omarchy-update-restart", "--services-only"], path=path, check=True)

success = b"==> Initcpio image generation successful\n"
for completion in (b"", success):
    with tempfile.TemporaryFile() as log, redirect_stdout(io.StringIO()) as output:
        # A success logged before this release must not satisfy its check.
        log.write(success + b"(1/1) Updating linux initcpios...\n" + completion)
        log.seek(len(success))
        update.analyze_release_log(tester, log)
    if completion:
        assert not output.getvalue(), output.getvalue()
    else:
        assert "Initramfs generation may have failed" in output.getvalue(), output.getvalue()
        assert update.BOOT_WARNING in output.getvalue()
print("PASS  Omarchy checks only the current release output for boot image warnings")
PY
after=$(notification_pid)
test "$before" != "$after"
journalctl --sync
crashes=$(journalctl --quiet --after-cursor="$cursor" COREDUMP_EXE=/usr/bin/quickshell -o cat --no-pager)
if [[ -n $crashes ]]; then
  echo "$crashes" >&2
  exit 1
fi
echo 'PASS  Omarchy restarted the shell and restored notifications without a Quickshell crash'
