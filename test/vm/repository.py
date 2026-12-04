"""Build a signed file:// repository, including two incompatible library ABIs."""

import base64
from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import tarfile


REPOSITORY = Path("/srv/anser-test")
SIGNER = Path("/tmp/anser-test-signer")
TRUST = REPOSITORY / "trust"
IDENTITY = "Anser Lab <lab@example.invalid>"


def command(*args, **kwargs):
    return subprocess.run(args, check=True, stdin=subprocess.DEVNULL,
                          capture_output=True, **kwargs).stdout


def gpg(home, *args):
    return command("gpg", "--homedir", home, "--batch", "--yes", *args)


def setup_keys():
    SIGNER.mkdir(mode=0o700)
    TRUST.mkdir(mode=0o700)
    (TRUST / "pubring.gpg").touch(mode=0o600)
    gpg(SIGNER, "--pinentry-mode", "loopback", "--passphrase", "",
        "--quick-generate-key", IDENTITY, "ed25519", "sign", "0")
    fingerprint = next(line.split(":")[9] for line in
                       gpg(SIGNER, "--with-colons", "--list-keys").decode().splitlines()
                       if line.startswith("fpr:"))
    key = SIGNER / "public.gpg"
    key.write_bytes(gpg(SIGNER, "--export", fingerprint))
    gpg(TRUST, "--import", key)
    ownertrust = SIGNER / "ownertrust"
    ownertrust.write_text(f"{fingerprint}:6:\n")
    gpg(TRUST, "--import-ownertrust", ownertrust)
    gpg(TRUST, "--check-trustdb")


def sign(path):
    sig = path.with_name(path.name + ".sig")
    gpg(SIGNER, "--output", sig, "--detach-sign", path)
    return sig.read_bytes()


def archive_file(archive, name, data, mode=0o644):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    member.mode = mode
    archive.addfile(member, io.BytesIO(data))


def binaries(version):
    build = REPOSITORY / f"build-{version}"
    build.mkdir()
    lib = build / f"libanserlab.so.{version}"
    code = build / "library.c"
    code.write_text(f"int lab_version(void) {{ return {version}; }}\n")
    command("cc", "-shared", "-fPIC", f"-Wl,-soname,{lib.name}", code, "-o", lib)
    client = build / "reader.c"
    client.write_text('#include <stdio.h>\nextern int lab_version(void);\n'
                      'int main(void) { printf("%d\\n", lab_version()); return 0; }\n')
    reader = build / "lab-reader"
    command("cc", client, lib, "-Wl,-rpath,$ORIGIN/../lib", "-o", reader)
    return lib.read_bytes(), reader.read_bytes()


@dataclass
class Package:
    name: str
    version: str
    deps: tuple
    archive: Path
    signature: bytes
    size: int


def package(name, version, deps=(), files=None):
    release = f"{version}-1"
    if files is None:
        files = {f"usr/share/anser-lab/{name}": (release.encode(), 0o644)}
    size = sum(len(data) for data, _ in files.values())
    arch = "x86_64"
    meta = [f"pkgname = {name}", f"pkgver = {release}", f"pkgdesc = Lab {name}",
            f"arch = {arch}", "builddate = 1", f"size = {size}"]
    meta.extend(f"depend = {dep}" for dep in deps)
    archive = REPOSITORY / "archives" / f"{name}-{release}-{arch}.pkg.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        archive_file(bundle, ".PKGINFO", ("\n".join(meta) + "\n").encode())
        for path, (data, mode) in files.items():
            archive_file(bundle, path, data, mode)
    return Package(name, release, deps, archive, sign(archive), size)


def repository(name, packages, bad_signature=None):
    directory = REPOSITORY / name
    directory.mkdir()
    db = directory / "lab.db"
    with tarfile.open(db, "w:gz") as catalog:
        for pkg in packages:
            path = directory / pkg.archive.name
            shutil.copyfile(pkg.archive, path)
            signature = bad_signature if bad_signature and pkg.name == "lab-new" else pkg.signature
            path.with_name(path.name + ".sig").write_bytes(signature)
            fields = {
                "FILENAME": path.name, "NAME": pkg.name, "VERSION": pkg.version,
                "DESC": f"Lab {pkg.name}", "ARCH": "x86_64", "ISIZE": str(pkg.size),
                "CSIZE": str(path.stat().st_size), "PGPSIG": base64.b64encode(signature).decode(),
                "SHA256SUM": hashlib.sha256(path.read_bytes()).hexdigest(),
                "DEPENDS": "\n".join(pkg.deps),
            }
            desc = "".join(f"%{k}%\n{v}\n\n" for k, v in fields.items() if v)
            archive_file(catalog, f"{pkg.name}-{pkg.version}/desc", desc.encode())
    sign(db)
    return directory


def build():
    (REPOSITORY / "archives").mkdir()
    generations = []
    addons = []
    for version in (1, 2):
        lib, reader = binaries(version)
        releases = [
            package("lab-lib", version, files={f"usr/lib/libanserlab.so.{version}": (lib, 0o755)}),
            # The reader's ELF records the major version. Its package only declares the name.
            package("lab-reader", version, ("lab-lib",), {"usr/bin/lab-reader": (reader, 0o755)}),
            package("lab-tool", version, (f"lab-lib={version}-1",)),
            package("lab-panel", version, (f"lab-tool={version}-1",)),
            package("lab-clock", version),
        ]
        generations.append(releases)
        addons.append(package("lab-addon", version, ("lab-lib",), {"usr/bin/lab-addon": (reader, 0o755)}))
    simple = package("lab-extra", 1)
    foot = package("foot", 1)
    unrelated_folio = package("folio", 99)
    new = package("lab-new", 1, ("lab-lib>=2",))
    orphan = package("lab-impossible", 1, ("lab-unavailable>=5",))
    hooked = [package("lab-hooked", i, files={"usr/share/anser-lab/hook-value": (value, 0o644)})
              for i, value in ((1, b"bad"), (2, b"good"))]
    first, second = generations
    repository("v1", [*first, simple, foot, addons[0], hooked[0]])
    repository("hook-fixed", [*first, simple, foot, addons[0], hooked[1]])
    repository("v2", [*second, simple, foot, new, orphan, unrelated_folio])
    repository("v3", [*second, simple, foot, new, orphan, addons[1], unrelated_folio])
    repository("bad-package", [*second, simple, new], bad_signature=simple.signature)
    broken = REPOSITORY / "bad-catalog"
    shutil.copytree(REPOSITORY / "v2", broken)
    shutil.copyfile(REPOSITORY / "v1/lab.db.sig", broken / "lab.db.sig")
