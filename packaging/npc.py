"""Download the pinned Windows x64 NPC release from ZiDuNet/nps and verify both hashes."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request

VERSION = "v1.1.61"
ARCHIVE_SHA256 = "59e0e02caa61c63b552a3fbb110e1c1d4c8c8bc5cc889a1e4dd570a2de87777f"
EXE_SHA256 = "3749638ed3d999ba8eac5286fb502459a38c27bb768b5ea6e7d9cb36a697c886"
URL = f"https://github.com/ZiDuNet/nps/releases/download/{VERSION}/windows_amd64_client.tar.gz"
DEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "npc", "npc.exe")
LICENSE_SOURCE = os.path.join(os.path.dirname(DEST), "NPC-LICENSE.txt")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(dest: str = DEST) -> str:
    if os.path.isfile(dest) and sha256(dest) == EXE_SHA256 and os.path.isfile(LICENSE_SOURCE):
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    fd, archive = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".tar.gz")
    os.close(fd)
    extract = tempfile.mkdtemp(dir=os.path.dirname(dest))
    try:
        with urllib.request.urlopen(URL, timeout=120) as response, open(archive, "wb") as out:
            shutil.copyfileobj(response, out)
        if sha256(archive) != ARCHIVE_SHA256:
            raise SystemExit(f"NPC {VERSION}: archive checksum mismatch")
        with tarfile.open(archive, "r:gz") as bundle:
            member = next((m for m in bundle.getmembers() if m.name == "npc.exe"), None)
            if member is None:
                raise SystemExit(f"NPC {VERSION}: npc.exe is missing from the archive")
            source = bundle.extractfile(member)
            if source is None:
                raise SystemExit(f"NPC {VERSION}: npc.exe cannot be read")
            with source, open(dest, "wb") as out:
                shutil.copyfileobj(source, out)
        if sha256(dest) != EXE_SHA256:
            raise SystemExit(f"NPC {VERSION}: executable checksum mismatch")
        with urllib.request.urlopen(f"https://raw.githubusercontent.com/ZiDuNet/nps/{VERSION}/LICENSE",
                                    timeout=30) as response, open(LICENSE_SOURCE, "wb") as out:
            shutil.copyfileobj(response, out)
    finally:
        for path in (archive,):
            if os.path.exists(path):
                os.unlink(path)
        shutil.rmtree(extract, ignore_errors=True)
    return dest


if __name__ == "__main__":
    print(fetch())
    sys.exit(0)
