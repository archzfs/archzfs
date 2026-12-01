"""Read the published utilities archive as data and capture its installed paths and ELF requirements."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


PACKAGE = "zfs-utils"
KEY = "3A9917BF0DED5C13F69AC68FABEC0A1208037BE9"
METADATA = {".PKGINFO", ".BUILDINFO", ".MTREE", ".INSTALL", ".CHANGELOG"}


def database_entry(database):
    with tarfile.open(database, "r:xz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith("/desc"):
                continue
            fields = {}
            for block in archive.extractfile(member).read().decode().strip().split("\n\n"):
                key, _, value = block.partition("\n")
                fields[key] = value
            if fields.get("%NAME%") == PACKAGE and fields.get("%ARCH%") == "x86_64":
                return fields
    raise ValueError("Signed database has no x86_64 zfs-utils entry")


def contents(package, version):
    paths = []
    needed = {}
    identity = {}
    # Do not unpack paths or invoke the packaged programs (including through ldd).
    with tempfile.TemporaryFile() as uncompressed:
        subprocess.run(["zstd", "-dq", "-c", package], stdout=uncompressed, check=True)
        uncompressed.seek(0)
        with tarfile.open(fileobj=uncompressed, mode="r:") as archive:
            for member in archive:
                path = member.name.removeprefix("./")
                if path == ".PKGINFO":
                    identity = dict(line.split(" = ", 1) for line in
                                    archive.extractfile(member).read().decode().splitlines() if " = " in line)
                if member.isdir() or path in METADATA:
                    continue
                paths.append(path)
                if not member.isfile():
                    continue
                stream = archive.extractfile(member)
                if stream.read(4) != b"\x7fELF":
                    continue
                with tempfile.NamedTemporaryFile() as elf:
                    elf.write(b"\x7fELF" + stream.read())
                    elf.flush()
                    dynamic = subprocess.check_output(["readelf", "-dW", elf.name], text=True,
                                                      env={**os.environ, "LC_ALL": "C"})
                libraries = sorted(set(re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", dynamic)))
                if libraries:
                    needed[path] = libraries
    if (identity.get("pkgname"), identity.get("pkgver"), identity.get("arch")) != (PACKAGE, version, "x86_64"):
        raise ValueError("Archive identity differs from signed database")
    return {"paths": sorted(paths), "needed": needed}


def snapshot(release, download, verify):
    assets = {asset["name"]: asset for asset in release["assets"]}
    with tempfile.TemporaryDirectory() as tmp:
        def signed_file(name):
            if name != Path(name).name or not name:
                raise ValueError("Invalid asset filename")
            path = Path(tmp, name)
            download(assets[name], path)
            signature = Path(tmp, name + ".sig")
            download(assets[name + ".sig"], signature)
            verify(signature, path)
            return path

        db = signed_file("archzfs.db.tar.xz")
        entry = database_entry(db)
        package = signed_file(entry["%FILENAME%"])
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        if digest != entry["%SHA256SUM%"]:
            raise ValueError("Archive digest differs from signed database")
        version = entry["%VERSION%"]
        manifest = contents(package, version)
        return {"release_id": release["id"], "version": version, "package": package.name,
                "sha256": digest, "database_sha256": hashlib.sha256(db.read_bytes()).hexdigest(),
                "manifest": manifest}


def main():
    api = "repos/" + os.environ["GITHUB_REPOSITORY"] + "/releases"
    release = json.loads(subprocess.check_output(["gh", "api", api + "/tags/experimental"]))
    # Asset IDs pin all four downloads to the generation observed above.
    def download(asset, path):
        with path.open("wb") as stream:
            subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream",
                            f"{api}/assets/{asset['id']}"], stdout=stream, check=True)

    def verify(signature, path):
        status = subprocess.check_output(["gpg", "--batch", "--status-fd=1", "--verify", signature, path],
                                         text=True)
        if not any(line.startswith("[GNUPG:] VALIDSIG ") and line.split()[-1] == KEY
                   for line in status.splitlines()):
            raise ValueError(f"Signature on {path.name} did not verify with the ArchZFS release key")

    result = snapshot(release, download, verify)
    result["observer"] = os.environ["GITHUB_RUN_ID"]
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
