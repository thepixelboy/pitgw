#!/bin/bash
set +x
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

[[ $# == 2 ]] || die 'Usage: install.sh BUNDLE /absolute/path/to/pi-wrapper'
begin
verify_bundle "$1"
pi=$2
[[ $pi == /* && -f $pi && -x $pi ]] ||
    die 'Supply the installed Pi executable or an executable wrapper outside home.'
case $(realpath -e -- "$pi") in
    /home/*|/root/*|/run/user/*) die 'The adapter unit protects home directories.' ;;
esac
for path in "$LIVE" "$PREVIOUS" "$CONFIG" /var/lib/pitgw /var/lib/pitgw-rpc \
    /run/pitgw-rpc /etc/systemd/system/pitgw.service /etc/systemd/system/pitgw-rpc.service \
    /etc/systemd/system/pitgw.service.d /etc/systemd/system/pitgw-rpc.service.d; do
    [[ ! -e $path && ! -L $path ]] || die 'An existing installation or deployment path is present. Use update.sh.'
done
for unit in "$GATEWAY" "$ADAPTER"; do
    [[ $(systemctl show -p LoadState --value "$unit") == not-found ]] ||
        die 'A PiTGW unit already exists.'
done
for name in pitgw-gateway pitgw-adapter pitgw-ipc "$MAINT_GROUP"; do
    if getent group "$name" >/dev/null || getent passwd "$name" >/dev/null; then
        die 'A reserved PiTGW user or group already exists.'
    fi
done
prepare_packages
provisioning=1
groupadd --system pitgw-gateway
groupadd --system pitgw-adapter
groupadd --system pitgw-ipc
useradd --system --gid pitgw-gateway --no-create-home --home-dir /var/lib/pitgw \
    --shell /usr/sbin/nologin pitgw-gateway
useradd --system --gid pitgw-adapter --no-create-home --home-dir /var/lib/pitgw-rpc \
    --shell /usr/sbin/nologin pitgw-adapter
install -d -m 0755 "$CONFIG"
install -d -m 0700 "$CONFIG/credentials"
install -d -m 0700 -o pitgw-gateway -g pitgw-gateway /var/lib/pitgw
install -d -m 0700 -o pitgw-adapter -g pitgw-ipc \
    /var/lib/pitgw-rpc /var/lib/pitgw-rpc/work /var/lib/pitgw-rpc/sessions
install -m 0640 -g pitgw-gateway "$BUNDLE/packaging/systemd/gateway.example.toml" "$CONFIG/gateway.toml"
python3 -I - "$BUNDLE/packaging/systemd/adapter.example.toml" "$pi" >"$WORK/adapter.toml" <<'PY'
import json
import re
import sys
from pathlib import Path

sample = Path(sys.argv[1]).read_text()
print(re.sub(r'^executable = .*$', lambda _: f'executable = {json.dumps(sys.argv[2], ensure_ascii=False)}',
             sample, count=1, flags=re.M), end="")
PY
install -m 0640 -g pitgw-adapter "$WORK/adapter.toml" "$CONFIG/adapter.toml"
install_env "$LIVE"
for unit in "$GATEWAY" "$ADAPTER"; do
    install -m 0644 "$BUNDLE/packaging/systemd/$unit" "/etc/systemd/system/$unit"
done
install_gate
printf '[Service]\nSupplementaryGroups=pitgw-adapter\n' >"$WORK/config-group.conf"
install -m 0644 "$WORK/config-group.conf" "$(dirname "$DROPIN")/80-pitgw-config.conf"
systemctl daemon-reload
provisioning=0
printf 'Installed PiTGW commit %s. Services are stopped.\n' "$commit"
printf '%s\n' \
    'Set numeric Telegram user IDs in /etc/pitgw/gateway.toml.' \
    'Use a root-only editor to create /etc/pitgw/credentials/telegram-token with mode 0600.' \
    'Configure Pi credentials separately in the adapter account profile.' \
    'Follow docs/deployment.md to validate configuration and start the services.'
