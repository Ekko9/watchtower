#!/usr/bin/env bash
set -euo pipefail
umask 022
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd -- "$(dirname -- "$0")"
if [[ "$#" == 1 && "$1" == "--help" ]]; then
    echo 'sudo bash install.sh [--db sqlite|mysql] [--allow IP或网段] [--port 8080] [--prometheus URL|off] [--yes]'
    echo 'bash install.sh --check    离线自检，使用临时 SQLite 和本机随机端口'
    echo 'sudo bash upgrade.sh       升级 /opt/watch 下的现有平台'
    exit
fi
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo "需要 Linux x86_64（glibc 2.17+）"; exit 1; }
if [[ "$#" == 1 && "$1" == "--check" ]]; then
    work=$(mktemp -d /var/tmp/watch-check.XXXXXXXX)
else
    [[ $EUID == 0 && -d /run/systemd/system ]] || { echo '安装需要 root 和 systemd，离线检查可用 --check'; exit 1; }
    exec 9>/run/watchtower-install.lock
    flock -n 9 || { echo '另一个安装进程正在运行'; exit 1; }
    mkdir -p /opt
    work=$(mktemp -d /opt/.watch-install.XXXXXXXX)
fi
trap 'rm -rf -- "$work"' EXIT
echo '正在校验发布文件…'
sha256sum -c --quiet SHA256SUMS
tar -xzf python.tar.gz --no-same-owner -C "$work"
py="$work/python/bin/python3.12"
"$py" -I -B -c 'import ssl, sqlite3, sys; print(sys.version.split()[0], ssl.OPENSSL_VERSION)'
"$py" -I -B setup_linux.py "$work" "$@"
