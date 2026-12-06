#!/usr/bin/env python3
"""Install the original Regular, Medium and Bold MiSans desktop fonts."""

import argparse
from pathlib import Path
import tempfile
from zipfile import ZipFile

from install_harmony_fonts import download_archive


ARCHIVE_URL = "https://hyperos.mi.com/font-download/MiSans.zip"
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_FONT_BYTES = 16 * 1024 * 1024
FONT_DIRECTORY = Path("usr/local/share/fonts/misans")
FONT_NAMES = ("MiSans-Regular.ttf", "MiSans-Medium.ttf", "MiSans-Bold.ttf")


def install_fonts(archive_path, root):
    assets = {}
    with ZipFile(archive_path) as archive:
        for name in FONT_NAMES:
            entry = archive.getinfo(f"MiSans/ttf/{name}")
            if not 0 < entry.file_size <= MAX_FONT_BYTES:
                raise ValueError(f"Invalid MiSans font size: {name}")
            content = archive.read(entry)
            if not content.startswith(b"\x00\x01\x00\x00"):
                raise ValueError(f"Invalid MiSans TrueType font: {name}")
            assets[name] = content

    directory = root / FONT_DIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in assets.items():
        (directory / name).write_bytes(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="use an existing official ZIP")
    parser.add_argument("--root", type=Path, default=Path("/"), help="installation root")
    args = parser.parse_args()
    if args.archive:
        install_fonts(args.archive, args.root)
    else:
        with tempfile.TemporaryDirectory(prefix="misans-build-") as directory:
            archive = Path(directory) / "MiSans.zip"
            download_archive(archive, url=ARCHIVE_URL, max_bytes=MAX_ARCHIVE_BYTES)
            install_fonts(archive, args.root)


if __name__ == "__main__":
    main()
