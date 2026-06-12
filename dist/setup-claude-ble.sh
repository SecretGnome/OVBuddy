#!/bin/bash
# Prepare BlueZ for ClaudeBuddy BLE discovery (run as root or via sudo).
set -e

BLUETOOTHD=""
for p in /usr/libexec/bluetooth/bluetoothd /usr/sbin/bluetoothd; do
    if [ -x "$p" ]; then
        BLUETOOTHD="$p"
        break
    fi
done

if [ -z "$BLUETOOTHD" ]; then
    echo "setup-claude-ble: bluetoothd not found" >&2
    exit 1
fi

mkdir -p /etc/systemd/system/bluetooth.service.d
cat > /etc/systemd/system/bluetooth.service.d/ovbuddy-claude.conf <<EOF
[Service]
ExecStart=
ExecStart=${BLUETOOTHD} --experimental
EOF

systemctl daemon-reload
systemctl enable bluetooth >/dev/null 2>&1 || true
systemctl restart bluetooth

# Unblock any soft-blocked Bluetooth rfkill entries (persists across reboots)
for rf in /sys/class/rfkill/rfkill*; do
    if [ -f "$rf/type" ] && [ "$(cat "$rf/type")" = "bluetooth" ]; then
        echo 1 > "$rf/state" 2>/dev/null || true
    fi
done

# Adapter: connectable + LE (bless registers LE advertisement separately)
if command -v btmgmt >/dev/null 2>&1; then
    btmgmt -i hci0 power on 2>/dev/null || true
    btmgmt -i hci0 connectable on 2>/dev/null || true
    btmgmt -i hci0 le on 2>/dev/null || true
fi

echo "setup-claude-ble: bluetoothd restarted with --experimental"
