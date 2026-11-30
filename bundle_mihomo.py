"""Prepare the exact Windows x64 core and its matching source for offline distribution."""
import hashlib
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path
from zipfile import ZipFile

VERSION = "v1.19.34"
COMMIT = "0455d0d28c4526937380505153e65a843d8612e8"
RELEASE = f"https://github.com/MetaCubeX/mihomo/releases/download/{VERSION}"
FILES = {
    "windows.zip": (f"{RELEASE}/mihomo-windows-amd64-compatible-{VERSION}.zip",
                    "cd6738d4648cc1a5f48049a1343b697ab510889d648f045c5c780fc1ab443a79"),
    "source.zip": (f"https://codeload.github.com/MetaCubeX/mihomo/zip/{COMMIT}",
                   "186e8fe5efccedeb01a0545fc27eff152ec196d70a9ecc030d5d06f105d3cab9"),
}


def write_verified(path, content):
    if path.is_file() and hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(content).digest():
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        pending = Path(out.name)
        out.write(content)
    try:
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def prepare(root):
    root = Path(root)
    cache = root / "build" / "mihomo-cache"
    output = root / "assets" / "mihomo"
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    for name, (url, checksum) in FILES.items():
        path = cache / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as temp:
                pending = Path(temp.name)
            try:
                with urllib.request.urlopen(url, timeout=90) as response, pending.open("wb") as handle:
                    shutil.copyfileobj(response, handle)
                if hashlib.sha256(pending.read_bytes()).hexdigest() != checksum:
                    raise RuntimeError(f"Mihomo {name} SHA-256 校验失败")
                os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)
    with ZipFile(cache / "windows.zip") as archive:
        exe, = [name for name in archive.namelist() if name.lower().endswith(".exe")]
        write_verified(output / "mihomo.exe", archive.read(exe))
    with ZipFile(cache / "source.zip") as archive:
        write_verified(output / "LICENSE", archive.read(f"mihomo-{COMMIT}/LICENSE"))
    write_verified(output / f"mihomo-{VERSION}-source.zip", (cache / "source.zip").read_bytes())
    (output / "VERSION.txt").write_text(f"{VERSION}\n{COMMIT}\n{RELEASE}\n", encoding="utf-8")


if __name__ == "__main__":
    prepare(Path(__file__).resolve().parent)
