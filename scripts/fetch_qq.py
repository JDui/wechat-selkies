#!/usr/bin/env python3
"""Fetch and verify the official Linux QQ installer for one target architecture."""

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen


DOWNLOAD_SERVICE = "https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign"
PACKAGE_URL = "https://qqdl.gtimg.cn/qqfile/QQNTV2/9.9.38/release/94678ac2/QQ_3.2.36_261202_{arch}_01.deb"
SHA256 = {
    "amd64": "a294bfa86aa1c660734a061301ee3fe39b3349d707cd27f7bbaf0cb3d6621ec9",
    "arm64": "e2d1d25df57ff4c705f95f479f2bbb14be6478a5d3e092bd9de475ec68d2eb80",
}


def download(arch, output):
    url = PACKAGE_URL.format(arch=arch)
    request = Request(DOWNLOAD_SERVICE, data=json.dumps({"url": url}).encode(), headers={
        "Content-Type": "application/json",
        "x-oidb": '{"uint32_command":"0x9b8e","uint32_service_type":1}',
    })
    with urlopen(request, timeout=30) as response:
        signed = json.load(response)["data"]["url"]
    if not signed.startswith(url + "?"):
        raise ValueError("Unexpected QQ download location")
    digest = hashlib.sha256()
    with urlopen(signed, timeout=90) as response, output.open("wb") as target:
        while chunk := response.read(1024 * 1024):
            if target.tell() + len(chunk) > 512 * 1024 * 1024:
                raise ValueError("QQ package exceeds the download limit")
            digest.update(chunk)
            target.write(chunk)
    if digest.hexdigest() != SHA256[arch]:
        raise ValueError("QQ package checksum mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arch", choices=SHA256)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    for attempt in range(3):
        try:
            download(args.arch, args.output)
            print(f"Verified Linux QQ 3.2.36 for {args.arch}")
            return
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
            if attempt == 2:
                raise SystemExit(f"QQ package download failed: {error}") from None
            time.sleep(2 ** attempt)


if __name__ == "__main__":
    main()
