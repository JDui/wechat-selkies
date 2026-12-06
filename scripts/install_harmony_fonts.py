#!/usr/bin/env python3
"""Install the unmodified, hash-pinned HarmonyOS Sans SC build assets."""

import argparse
import hashlib
import http.client
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile


ARCHIVE_URL = "https://developer.huawei.com/images/download/general/HarmonyOS-Sans.zip"
ARCHIVE_SHA256 = "fb02c86e358cd9aad8d4dfa957ee502381e7ee2e94499a9133add4324b6ce69a"
ARCHIVE_PREFIX = "HarmonyOS Sans/HarmonyOS_Sans_SC/"
ASSET_SHA256 = {
    "HarmonyOS_Sans_SC_Regular.ttf": "297b088424be212207df2ce8b98e335468b782aa6b96832af0b8b773d711e2b1",
    "HarmonyOS_Sans_SC_Medium.ttf": "6ed1553edccddc48eb27ff25d134a4a715cf54211238d4840b3038576cba1944",
    "HarmonyOS_Sans_SC_Bold.ttf": "43a424b85e47fb53a17b3b32026a71801f86f8e022ca6798d186b47d39fa5f01",
    "LICENSE.txt": "b2ffec0e6269ee41c3b5fc0345ab37600b46d66ebea6c9c58ff37f517bdfa164",
}
FONT_DIRECTORY = Path("usr/local/share/fonts/harmonyos-sans-sc")
LICENSE_DIRECTORY = Path("usr/share/doc/harmonyos-sans")
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_ASSET_BYTES = 16 * 1024 * 1024
DOWNLOAD_ATTEMPTS = 3
SOCKET_TIMEOUT_SECONDS = 30
DOWNLOAD_TIMEOUT_SECONDS = 180


def download_archive(destination, *, url=None, max_bytes=None):
    """Download only during a build, with bounded size, retries and timeouts."""
    url = ARCHIVE_URL if url is None else url
    max_bytes = MAX_ARCHIVE_BYTES if max_bytes is None else max_bytes
    request = urllib.request.Request(url, headers={"User-Agent": "wechat-selkies-font-installer"})
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
            with urllib.request.urlopen(request, timeout=SOCKET_TIMEOUT_SECONDS) as response:
                # read1 avoids waiting to fill an entire chunk across socket reads.
                # Check the deadline between reads; an in-flight read may extend
                # an attempt by up to one socket timeout beyond that deadline.
                read_chunk = getattr(response, "read1", response.read)
                with Path(destination).open("wb") as output:
                    total = 0
                    while True:
                        if time.monotonic() > deadline:
                            raise TimeoutError("Font download exceeded its time limit")
                        chunk = read_chunk(1024 * 1024)
                        if time.monotonic() > deadline:
                            raise TimeoutError("Font download exceeded its time limit")
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError("Font archive exceeds the size limit")
                        output.write(chunk)
            if total == 0:
                raise ValueError("Font archive is empty")
            return
        except (OSError, urllib.error.URLError, http.client.HTTPException):
            if attempt + 1 == DOWNLOAD_ATTEMPTS:
                raise
            time.sleep(attempt + 1)


def validated_assets(archive_path):
    """Validate every selected byte before creating or changing install paths."""
    with Path(archive_path).open("rb") as source:
        checksum = hashlib.sha256()
        total = 0
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            total += len(chunk)
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("HarmonyOS font archive exceeds the size limit")
            checksum.update(chunk)
        if total == 0:
            raise ValueError("HarmonyOS font archive is empty")
        if checksum.hexdigest() != ARCHIVE_SHA256:
            raise ValueError("HarmonyOS font archive SHA256 mismatch; refusing changed upstream content")
        source.seek(0)
        assets = {}
        try:
            with zipfile.ZipFile(source) as archive:
                members = archive.infolist()
                for name, expected_hash in ASSET_SHA256.items():
                    selected = [entry for entry in members if entry.filename == ARCHIVE_PREFIX + name]
                    if len(selected) != 1:
                        raise ValueError(f"Expected exactly one original SC asset: {name}")
                    entry = selected[0]
                    if entry.is_dir() or not 0 < entry.file_size <= MAX_ASSET_BYTES:
                        raise ValueError(f"Invalid SC asset size: {name}")
                    data = archive.read(entry)
                    if hashlib.sha256(data).hexdigest() != expected_hash:
                        raise ValueError(f"Original SC asset SHA256 mismatch: {name}")
                    assets[name] = data
        except zipfile.BadZipFile as error:
            raise ValueError("HarmonyOS font archive is not a valid ZIP") from error
    return assets


def install_fonts(archive_path, root=Path("/")):
    assets = validated_assets(archive_path)
    root = Path(root)
    installed = []
    for name, data in assets.items():
        directory = root / (LICENSE_DIRECTORY if name == "LICENSE.txt" else FONT_DIRECTORY)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / name
        descriptor, temporary = tempfile.mkstemp(prefix=".harmonyos-font-", dir=directory)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                os.fchmod(output.fileno(), 0o644)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        installed.append(target)
    return installed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="use an existing official ZIP without downloading")
    parser.add_argument("--root", type=Path, default=Path("/"), help="installation root for build staging")
    args = parser.parse_args(argv)
    try:
        if args.archive is not None:
            install_fonts(args.archive, args.root)
        else:
            with tempfile.TemporaryDirectory(prefix="harmonyos-font-build-") as directory:
                archive = Path(directory) / "HarmonyOS-Sans.zip"
                download_archive(archive)
                install_fonts(archive, args.root)
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException) as error:
        print(f"HarmonyOS font installation failed: {error}", file=sys.stderr)
        return 1
    print("Installed original HarmonyOS Sans SC Regular, Medium, Bold and LICENSE.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
