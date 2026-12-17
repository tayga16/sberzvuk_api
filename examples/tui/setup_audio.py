"""Install the Windows x64 libmpv build into this prototype's environment."""

import hashlib
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

MPV_URL = (
    "https://github.com/shinchiro/mpv-winbuild-cmake/releases/download/20261210/"
    "mpv-dev-x86_64-20261210-git-afd386480c.7z?download=1"
)
MPV_SHA256 = "9f7cb0c52e4e1297aa5ab2e33fe59273b81646a8d93b9361042d8d4c875d3af5"
EXTRACTOR_URL = "https://github.com/ip7z/7zip/releases/download/26.06/7zr.exe?download=1"
EXTRACTOR_SHA256 = "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc"
DLL = "libmpv-2.dll"


def download(url: str, path: Path, sha256: str) -> None:
    subprocess.run(
        ["curl.exe", "-fsSL", "--retry", "2", "--max-time", "120", "-o", str(path), url],
        check=True,
    )
    with path.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    if checksum != sha256:
        raise RuntimeError(f"Unexpected SHA-256 checksum for {path.name}")


def main() -> None:
    print("Downloading libmpv for Windows x64...", flush=True)
    target = Path(sys.prefix)
    with TemporaryDirectory(dir=target) as staging_path:
        staging = Path(staging_path)
        archive = staging / "libmpv.7z"
        extractor = staging / "7zr.exe"
        download(MPV_URL, archive, MPV_SHA256)
        download(EXTRACTOR_URL, extractor, EXTRACTOR_SHA256)
        subprocess.run(
            [str(extractor), "e", str(archive), DLL, "-y", "-bd"], cwd=staging, check=True,
            stdout=subprocess.DEVNULL,
        )
        (staging / DLL).replace(target / DLL)


if __name__ == "__main__":
    main()
