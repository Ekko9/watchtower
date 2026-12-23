#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ $# != 0 ]]; then echo '用法：sudo bash upgrade.sh'; exit 2; fi
exec bash ./install.sh --upgrade
