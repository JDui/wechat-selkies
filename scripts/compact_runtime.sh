#!/bin/bash
# Build-time only. Keep the installed package database consistent with the files.
set -euo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

case "${1:-}" in
    true) echo "Keeping upstream development and Docker-in-Docker tools"; exit 0 ;;
    false) ;;
    *) echo "KEEP_BUILD_TOOLS must be true or false" >&2; exit 2 ;;
esac

if [[ ! -x /lsiopy/bin/pip || ! -x /opt/wechat/wechat || ! -x /opt/QQ/qq || ! -x /init ]]; then
    echo "Expected the prepared Selkies application image" >&2
    exit 1
fi

# Only request named packages. In particular, x11-xserver-utils needs cpp,
# and the desktop needs libgcc-s1, libstdc++6, libatomic1 and libgomp1.
# dpkg will fail the build on a reverse dependency instead of removing it.
packages=()
installed="$(dpkg-query -W -f='${db:Status-Status} ${Package}\n')"
while read -r status name; do
    [[ "$status" == installed ]] || continue
    case "$name" in
        docker-ce|docker-ce-cli|docker-buildx-plugin|docker-compose-plugin|containerd.io|\
        cmake|cmake-data|make|git|git-man|gcc|g++|gcc-13|g++-13|\
        gcc-*-linux-gnu|g++-*-linux-gnu|binutils|binutils-common|binutils-*-linux-gnu|\
        libbinutils|libctf-nobfd0|libctf0|libgprofng0|libcc1-0|\
        libgcc-13-dev|libstdc++-13-dev|libc6-dev|libc-dev-bin|linux-libc-dev|\
        libcrypt-dev|libxkbcommon-dev|rpcsvc-proto|libasan8|libhwasan0|liblsan0|libtsan2|libubsan1)
            packages+=("$name") ;;
    esac
done <<< "$installed"
if (( ${#packages[@]} )); then
    dpkg --purge "${packages[@]}"
fi
rm -f /etc/s6-overlay/s6-rc.d/user/contents.d/svc-docker
rm -rf /etc/s6-overlay/s6-rc.d/svc-docker
rm -f /usr/local/bin/dind /usr/local/bin/dockerd-entrypoint.sh

# Pixelflux 1.6 installed the CUDA runtime compiler. 2.2.3 no longer requires it.
# Respect other packages in reused application images that still declare it.
if /lsiopy/bin/pip show nvidia-cuda-nvrtc 2>/dev/null | grep -Eq '^Required-by:[[:space:]]*$'; then
    /lsiopy/bin/pip uninstall -y nvidia-cuda-nvrtc
fi
apt-get check
audit="$(dpkg --audit)"
if [[ -n "$audit" ]]; then
    echo "$audit" >&2
    exit 1
fi
