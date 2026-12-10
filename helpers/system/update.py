#!/usr/bin/python3 -BE
"""Rehearse release work and resume a verified system update."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

import manage
import release_packages

STATE = Path("/var/lib/anser")
JOB = STATE / "update-job.json"
HOOKS = Path("/etc/pacman.d/hooks")
BOOT_WARNING = "Omarchy reported a boot image warning."

TRIGGER = """[Trigger]
Operation = Install
Operation = Remove
Operation = Upgrade
Type = Package
Target = *

[Action]
"""


def account_command(account, argv, *, path="/usr/bin:/bin", **kwargs):
    runtime = Path("/run/user") / str(account.pw_uid)
    env = {"HOME": account.pw_dir, "USER": account.pw_name, "PATH": path,
           "OMARCHY_PATH": "/usr/share/omarchy", "OMARCHY_UPDATE_UNATTENDED": "1",
           "XDG_RUNTIME_DIR": str(runtime), "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"}
    # PAM can reset PATH and XDG_RUNTIME_DIR during runuser. Set them in the
    # account process, after the privilege transition.
    return subprocess.run(["/usr/bin/runuser", "-u", account.pw_name, "--", "/usr/bin/env",
                           *(f"{key}={value}" for key, value in env.items()), *argv],
                          cwd=account.pw_dir, env={"PATH": "/usr/bin:/bin"}, text=True, **kwargs)


def mount_layout(contents):
    layout = []
    for line in contents.splitlines():
        fields = line.split("#", 1)[0].split()
        if not fields:
            continue
        if len(fields) >= 4 and fields[2] == "btrfs":
            # Omarchy tunes Btrfs access times and compression on upgrade.
            # The backing device, subvolume, access and mount flags must match.
            fields[3] = ",".join(opt for opt in fields[3].split(",")
                                 if opt not in ("relatime", "noatime") and not opt.startswith("compress="))
        layout.append(fields)
    return layout


def local_settings(root=Path("/")):
    settings = {}
    for name in ("localtime", "locale.conf", "vconsole.conf", "fstab", "crypttab", "crypttab.initramfs"):
        path = root / "etc" / name
        if name == "fstab" and path.is_file():
            settings[name] = mount_layout(path.read_text())
        elif path.is_symlink():
            settings[name] = {"link": os.readlink(path)}
        else:
            settings[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return settings


def encrypted_devices():
    source = subprocess.check_output(["findmnt", "-n", "-o", "SOURCE", "-T", "/"], text=True).strip().split("[", 1)[0]
    data = json.loads(subprocess.check_output(["lsblk", "--inverse", "--list", "--json",
                                              "--output", "FSTYPE,UUID", source], text=True))
    return sorted(d["uuid"] for d in data["blockdevices"] if d["fstype"] == "crypto_LUKS")


def unlock_options():
    tokens = set()
    for path in (Path("/etc/kernel/cmdline"), Path("/boot/limine.conf")):
        if path.is_file():
            tokens.update(re.findall(r"(?:^|\s)((?:rd\.luks\.[^=\s]+|cryptdevice|cryptkey)=[^\s]+)",
                                     path.read_text()))
    return sorted(tokens)


def save(job, phase=None):
    if phase is not None:
        job["phase"] = phase
    manage.write(JOB, json.dumps(job, sort_keys=True) + "\n", 0o600)


def owner(user):
    account = pwd.getpwnam(user["name"])
    if account.pw_uid != user["uid"] or account.pw_dir != user["home"]:
        raise ValueError(f"Account changed during update: {account.pw_name}")
    return account


def migrate(account, path):
    account_command(account, ["/usr/bin/omarchy-migrate"], path=path, check=True)
    pending = account_command(account, ["/usr/bin/omarchy-migrate", "--pending"], capture_output=True)
    if pending.returncode != 1 or pending.stdout.strip() or pending.stderr.strip():
        raise ValueError(f"Could not confirm all Omarchy migrations for {account.pw_name}.")


def local_preferences(account):
    result = account_command(account, ["/usr/lib/anser/handle-user.py", "_local-settings"],
                             capture_output=True, check=True)
    return json.loads(result.stdout)


def apply_profiles(job):
    manage.install_policy(job["system"], Path("/usr/lib/anser"))
    for user in job["users"]:
        plan = user["plan"]
        if plan is None:
            continue
        account = owner(user)
        account_command(account, ["/usr/lib/anser/handle-user.py", "apply"],
                        input=json.dumps(plan), check=True)
        if plan.get("roles", {}).get("browser") == "firefox.desktop":
            browser = account_command(account, ["/usr/bin/omarchy-cmd-default-browser"], capture_output=True, check=True)
            if browser.stdout.strip() != "firefox.desktop":
                raise ValueError("Firefox is not the selected web browser.")
            account_command(account, ["/usr/bin/omarchy-webapp-window-class", "https://chatgpt.com"], check=True)
    for user in job["users"]:
        before = job["personal_local"][user["name"]]
        after = local_preferences(owner(user))
        for name, value in before.items():
            if not value.get("stock") and after.get(name, {}).get("digest") != value["digest"]:
                raise ValueError(f"The update changed {name} for {user['name']}.")
    current = local_settings()
    changed = [key for key, value in job["local"].items() if current.get(key) != value]
    if changed:
        raise ValueError("The update changed protected settings: " + ", ".join(changed))
    if not set(job["unlock"]).issubset(unlock_options()):
        raise ValueError("The release removed a boot parameter for the encrypted root.")
    if not Path("/run/anser-trial").is_dir() and job["encrypted"] != encrypted_devices():
        raise ValueError("The encrypted backing devices of the running system changed.")


def trial(job):
    # Upstream migrations can require a running user manager, live audio
    # processes and authorized sudo. Check their actual release files here.
    # Run them in the desktop session, with each package mutation rehearsed
    # under the originating pacman lock before it can modify the live root.
    migrations = set()
    for user in job["users"]:
        account = owner(user)
        runtime = Path("/run/user") / str(account.pw_uid)
        runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chown(runtime, account.pw_uid, account.pw_gid)
        pending = account_command(account, ["/usr/bin/omarchy-migrate", "--pending"], capture_output=True)
        if pending.returncode == 1 and not pending.stdout.strip() and not pending.stderr.strip():
            continue
        pending.check_returncode()
        for name in pending.stdout.splitlines():
            if not re.fullmatch(r"[0-9]+\.sh", name):
                raise ValueError(f"Unknown migration file: {name}")
            migrations.add(name)
    for name in sorted(migrations):
        subprocess.run(["bash", "-n", Path("/usr/share/omarchy/migrations") / name], check=True)
    print(f"Checked {len(migrations)} pending migration scripts. Session work runs in Omarchy.", flush=True)
    apply_profiles(job)
    for user in job["users"]:
        if (user["plan"] or {}).get("roles", {}).get("browser") == "firefox.desktop":
            account_command(owner(user), ["/usr/lib/anser/handle-user.py", "_webapp-probe"],
                            stdin=subprocess.DEVNULL, timeout=50, check=True)


@contextmanager
def release_environment(job):
    # The caller runs in a private mount namespace. Other package managers
    # never see this directory or inherit an abort hook after interruption.
    with tempfile.TemporaryDirectory(prefix="anser-release-", dir="/run") as tmp:
        work = Path(tmp)
        hooks = work / "hooks"
        shutil.copytree(HOOKS, hooks, symlinks=True)
        for name, when, flags, action in (
                ("00-anser-rehearse-release", "PreTransaction", "AbortOnFail\nNeedsTargets", "prepare"),
                ("zz-anser-check-release", "PostTransaction", "", "finish")):
            with (hooks / (name + ".hook")).open("x") as hook:
                hook.write(TRIGGER + f"Description = Verify release package changes\nWhen = {when}\n"
                           f"Exec = /usr/lib/anser/release_packages.py {action}\n{flags}\n")
        subprocess.run(["mount", "--bind", hooks, HOOKS], check=True)
        try:
            # Omarchy still owns release ordering and the platform lifecycle.
            # Its repository and keyring packages have already been upgraded
            # together from the verified catalogs. Migrations use the hooks above.
            commands = {
                "sudo": 'exec /usr/bin/sudo -n "$@"',
                "omarchy-snapshot": 'if [ "$#" = 1 ] && [ "$1" = create ]; then exit 0; fi\nexec /usr/bin/omarchy-snapshot "$@"',
                "omarchy-update-system-pkgs": "exec /usr/bin/omarchy-update-pacman -Su --noconfirm",
                "omarchy-restart-shell": 'exec /usr/lib/anser/handle-user.py _restart-shell "$@"',
                # The stock reader expects Omarchy's own terminal transcript.
                # Run it against this release's output once the writer has finished.
                "omarchy-update-analyze-logs": "exit 0",
                "omarchy-update-keyring": "exec sudo -n pacman-key --list-keys 40DFB630FF42BCFFB047046CF0134EE680CAC571",
                "omarchy-update-mise": 'echo "Anser will update tools for each selected account."',
                "omarchy-update-aur-pkgs": 'echo "Anser will apply the selected AUR policy after the release."',
            }
            disabled = sorted({pkg for pkg, enabled in job["system"]["package_apps"].items() if not enabled}
                              | set(job["packages"]["remove"]))
            if disabled:
                # The public package helper accepts names only. Keep the
                # distribution's already-installed checks and queue semantics.
                patterns = "|".join(shlex.quote(pkg) for pkg in disabled)
                commands["omarchy-pkg-add"] = (
                    'for pkg in "$@"; do shift; case "$pkg" in ' + patterns +
                    ') ;; *) set -- "$@" "$pkg";; esac; done\n'
                    'exec /usr/bin/omarchy-pkg-add "$@"')
            work.chmod(0o755)
            for name, body in commands.items():
                manage.write(work / name, "#!/bin/sh\n" + body + "\n", 0o755)
            yield str(work) + ":/usr/bin:/bin"
        finally:
            subprocess.run(["umount", HOOKS], check=True)


def analyze_release_log(account, transcript):
    # Give the packaged checker only the current release output at the path
    # it expects. Keep the system transcript and the desktop's /tmp private.
    fd = transcript.fileno()
    result = subprocess.run(
        ["/usr/bin/bwrap", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
         "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
         "--perms", "0444", "--ro-bind-data", str(fd), "/tmp/omarchy-update.log",
         "--cap-drop", "ALL", "--cap-add", "CAP_SETUID", "--cap-add", "CAP_SETGID", "--chdir", "/",
         "--", "/usr/bin/setpriv", "--reuid", str(account.pw_uid), "--regid", str(account.pw_gid),
         "--clear-groups", "--no-new-privs", "--", "/usr/bin/omarchy-update-analyze-logs", "0"],
        pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, check=True,
        env={"PATH": "/usr/bin:/bin", "OMARCHY_PATH": "/usr/share/omarchy", "LC_ALL": "C.UTF-8",
             "USER": account.pw_name, "HOME": account.pw_dir})
    if result.stdout.strip():
        print(result.stdout.rstrip(), flush=True)
        print(BOOT_WARNING, flush=True)


def official_release(job):
    if job["phase"] != "release" or os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt"):
        raise ValueError("The release requires a verified package transaction and a private mount namespace.")
    admin = owner(next(user for user in job["users"] if user["name"] == job["admin"]))
    release_packages.REJECTED.unlink(missing_ok=True)
    with release_environment(job) as path:
        # Anser already owns the update transcript and the calling terminal.
        with (STATE / "update.log").open("rb") as transcript:
            transcript.seek(0, os.SEEK_END)
            release = account_command(admin, ["env", "OMARCHY_UPDATE_LOGGED=1", "/usr/bin/omarchy-update", "-y"],
                                      path=path, stdin=subprocess.DEVNULL)
            analyze_release_log(admin, transcript)
            release.check_returncode()
        if release_packages.REJECTED.exists():
            raise ValueError(release_packages.REJECTED.read_text().strip())
        if release_packages.PENDING.exists():
            raise ValueError(f"An Omarchy package hook did not finish: {release_packages.PENDING}")
        for user in job["users"]:
            migrate(owner(user), path)
        apply_profiles(job)


def package_worker(action, packages):
    command = ["/usr/bin/anser", "_packages", action]
    if Path("/run/systemd/system").is_dir():
        command = ["/usr/bin/systemd-run", "--scope", "--quiet", "--collect", "--", *command]
    subprocess.run(command, input=json.dumps(packages),
                   text=True, check=True, env=dict(os.environ, OMARCHY_PATH="/usr/share/omarchy", ANSER_UPDATE_TRANSACTION="1"))


@contextmanager
def authorization(account):
    def validate():
        return account_command(account, ["sudo", "-n", "true"], timeout=10).returncode == 0

    if not validate():
        raise ValueError(f"Omarchy needs a current sudo credential in {account.pw_name}'s terminal.")
    finished = threading.Event()

    def refresh():
        while not finished.wait(45):
            try:
                if not validate():
                    break
            except subprocess.SubprocessError:
                break

    worker = threading.Thread(target=refresh, daemon=True)
    worker.start()
    try:
        yield
    finally:
        finished.set()
        worker.join()


def system_update(request, packages):
    users = []
    for account in manage.desktop_users():
        plan = request.get("user_profile")
        if plan is None and request["include_users"]:
            result = account_command(account, ["/usr/bin/anser", "_user-plan"], check=True, capture_output=True)
            plan = json.loads(result.stdout)
        users.append({"name": account.pw_name, "uid": account.pw_uid, "home": account.pw_dir, "plan": plan})
    if not users:
        raise ValueError("Omarchy requires a desktop account for its release update.")
    policy = dict(request["plan"])
    policy.pop("packages", None)
    if (STATE / "interrupted-transaction.json").exists() or release_packages.PENDING.exists():
        raise ValueError("An interrupted live package transaction requires recovery first.")
    job = json.loads(JOB.read_text()) if JOB.exists() else None
    if job and (job.get("requested") != request["requested_packages"] or job["system"] != policy
                or job["users"] != users or job["include_users"] != request["include_users"]):
        if job["phase"] != "prepare":
            raise ValueError("Resume the interrupted update with the profiles originally selected.")
        job = None
    if not job or job["phase"] == "prepare":
        names = {u["name"] for u in users}
        admin = os.environ.get("SUDO_USER") or os.environ.get("DOAS_USER")
        job = {"requested": request["requested_packages"], "system": policy, "users": users, "packages": packages,
               "admin": admin if admin in names else users[0]["name"],
               "local": local_settings(), "encrypted": encrypted_devices(), "unlock": unlock_options(),
               "personal_local": {u["name"]: local_preferences(owner(u)) for u in users},
               "include_users": request["include_users"], "tools_done": []}
        save(job, "prepare")
    if job["phase"] in ("prepare", "release", "aur"):
        admin = owner(next(u for u in users if u["name"] == job["admin"]))
        with authorization(admin):
            run_release(job, packages)
        job = json.loads(JOB.read_text())
    finish_update(job)


def run_release(job, packages):
    if job["phase"] == "prepare":
        print("Checking free space and resolving repository packages...", flush=True)
        subprocess.run(["/usr/bin/omarchy-update-requires-free-space"], check=True)
        package_worker("upgrade", {**packages, "update": job})
        job = json.loads(JOB.read_text())
        if job["phase"] != "release":
            raise ValueError("The package worker did not record a completed transaction.")
    if job["phase"] == "release":
        print("Applying the system profile and running Omarchy migrations...", flush=True)
        if not job.get("snapshot_taken"):
            subprocess.run(["/usr/bin/omarchy", "snapshot", "create"], check=True,
                           env=dict(os.environ, OMARCHY_PATH="/usr/share/omarchy"))
            job["snapshot_taken"] = True
            save(job)
        manage.install_policy(job["system"], Path("/usr/lib/anser"))
        subprocess.run(["unshare", "--mount", "--propagation", "private", "--",
                        "/usr/lib/anser/update.py", "_release"], check=True)
        save(job, "aur")
    if job["phase"] == "aur":
        if job["system"].get("aur", {}).get("enable", True):
            account = owner(next(u for u in job["users"] if u["name"] == job["admin"]))
            account_command(account, ["/usr/bin/omarchy-update-aur-pkgs"], check=True)
        save(job, "boot")


def finish_update(job):
    if job["phase"] == "boot":
        print("Verifying installed packages and boot files...", flush=True)
        # AUR helpers and user hooks can change software outside the main
        # transaction. Verify the declaration again before verifying boot.
        installed = json.loads(subprocess.check_output(["/usr/bin/anser", "_packages", "inventory"], text=True))
        apps = job["system"]["package_apps"]
        required = {pkg for pkg, enabled in apps.items() if enabled} | set(job["packages"]["install"])
        forbidden = {pkg for pkg, enabled in apps.items() if not enabled} | set(job["packages"]["remove"])
        missing = sorted(required - installed.keys())
        surplus = sorted(forbidden & installed.keys())
        if missing or surplus:
            package_worker("apply", {"install": missing, "remove": surplus, "forbidden": sorted(forbidden)})
            apply_profiles(job)
        subprocess.run(["/usr/bin/omarchy-update-boot"], check=True,
                       env=dict(os.environ, OMARCHY_PATH="/usr/share/omarchy"))
        save(job, "tools")
    if job["phase"] != "tools":
        raise ValueError("Invalid system update checkpoint.")
    for user in job["users"]:
        if job["include_users"] and user["name"] not in job["tools_done"]:
            account_command(owner(user), ["/usr/lib/anser/handle-user.py", "update"],
                            input=json.dumps(user["plan"]), check=True)
            job["tools_done"].append(user["name"])
            save(job)
    release_packages.clear_record(JOB)


def reboot_required():
    if not (Path("/usr/lib/modules") / os.uname().release / "modules.builtin").is_file():
        return True
    if any((Path(u.pw_dir) / ".local/state/omarchy/reboot-required").is_file() for u in manage.desktop_users()):
        return True
    for pid in subprocess.run(["pgrep", "-x", "Hyprland"], capture_output=True, text=True).stdout.split():
        try:
            if os.readlink(f"/proc/{int(pid)}/exe").endswith("Hyprland (deleted)"):
                return True
        except FileNotFoundError:
            continue
    return False


def display_log(log, finished, output_fd):
    # The worker writes directly to the transcript: Omarchy's boot checker
    # can read it before the worker exits. pread leaves the writer's offset alone.
    offset = 0
    while True:
        done = finished.is_set()
        chunk = os.pread(log.fileno(), 65536, offset)
        if chunk:
            try:
                offset += os.write(output_fd, chunk)
            except OSError:
                # The terminal or downstream pipe closed. The transcript
                # and the worker's exit status still belong to this update.
                return
        elif done:
            return
        else:
            finished.wait(0.1)


def update_summary(log, status):
    log.seek(0)
    reboot = False
    boot_warning = False
    detail = ""
    line = b"\n"
    for line in log:
        reboot |= b"SYSTEM REBOOT REQUIRED" in line
        boot_warning |= line.rstrip() == BOOT_WARNING.encode()
        if line.startswith((b"Release package transaction:", b"System update:", b"User profile:",
                            b"Package preflight:", b"Cannot apply the Anser desktop rules:", b"Error:")):
            message = line.decode(errors="replace").strip()
            if not message.partition(": ")[2].startswith("Command '") and not message.endswith(".py failed."):
                detail = " ".join(message.split())[:300]
    if not status:
        if not line.endswith(b"\n"):
            log.write(b"\n")
        log.write(b"Update complete.\n")
        if not os.geteuid() and (reboot or reboot_required()):
            log.write(b"SYSTEM REBOOT REQUIRED\n")
    return boot_warning, detail


def logged(argv):
    directory = STATE if not os.geteuid() else Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".local/state/anser"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "update.log"
    # Publish the transcript before starting. It survives a power loss, and
    # another invocation cannot replace it while the first one still writes.
    with (directory / "update-command.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Waiting for the current Anser update to finish...", file=sys.stderr, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.NamedTemporaryFile(mode="w+b", dir=directory, delete=False) as log:
            os.replace(log.name, path)
            log.write(b"Reading the selected Anser profiles...\n")
            log.flush()
            finished = threading.Event()
            display = threading.Thread(target=display_log, args=(log, finished, sys.stdout.fileno()))
            display.start()
            try:
                proc = subprocess.run(["/usr/bin/anser", "_update", *argv], stdout=log, stderr=subprocess.STDOUT)
                boot_warning, detail = update_summary(log, proc.returncode)
                log.flush()
                os.fsync(log.fileno())
            finally:
                finished.set()
                display.join()
        if boot_warning:
            print(f"{BOOT_WARNING} Review {path} before rebooting.", file=sys.stderr)
        if proc.returncode:
            print(f"{detail or 'Anser update failed.'} See {path}.", file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["_trial"] and Path("/run/anser-trial").is_dir():
            trial(json.load(sys.stdin))
        elif sys.argv[1:] == ["_release"] and os.geteuid() == 0:
            official_release(json.loads(JOB.read_text()))
        else:
            sys.exit(logged(sys.argv[1:]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"System update: {error}")
