#!/usr/bin/env bash
# deploy-sd.sh — deploy the OVBuddy app to a Raspberry Pi via SD card.
#
# Works for updates AND fresh installs. Insert the Pi's SD card into your Mac,
# run this script, eject the card, and insert it back into the Pi. On the next
# boot the Pi will install the new app files, restart services, and reboot.
#
# USAGE
# ─────
# 1. Shut down the Pi and insert its SD card into your Mac.
#    The boot partition is auto-detected; no path argument needed:
#
#      scripts/deploy-sd.sh
#
#    Or pass the boot partition path explicitly:
#
#      scripts/deploy-sd.sh /Volumes/bootfs
#
# 2. The script bundles dist/ and stages it on the boot partition.
#    On the next Pi boot:
#      - Running services are stopped
#      - App files are installed to /home/pi/ovbuddy/
#      - config*.json is deployed (WiFi from dist when last_wifi_ssid is set)
#      - System services are updated (systemd units)
#      - The staging bundle is removed
#      - The Pi reboots into the new code
#
# OPTIONS
#   --with-config     Also deploy web_settings.json (config*.json is always deployed)
#   --override-wifi   Always use WiFi from dist/config.json
#   --preserve-wifi   Keep WiFi credentials already on the Pi
#   --user NAME     Pi username (default: pi)
#   --app-dir DIR   Install path on the Pi (default: /home/pi/ovbuddy)
#   --no-services   Skip running install-all-services.sh after deploy
#   -h, --help      Show this help

set -euo pipefail

DEPLOY_ARCHIVE_NAME="ovbuddy-deploy.tar.gz"
DEPLOY_SCRIPT_NAME="ovbuddy-deploy.sh"
DEPLOY_LOG_NAME="ovbuddy-deploy.log"

die()  { printf 'error: %s\n' "$*" >&2; exit 1; }
info() { printf '  %s\n' "$*"; }

# ── resolve paths ─────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DIST_DIR="$PROJECT_ROOT/dist"

[[ -d "$DIST_DIR" ]] || die "dist/ not found at $DIST_DIR"

# ── locate boot partition ─────────────────────────────────────────────────────

find_boot() {
    [[ -n "${1-}" ]] && { [[ -d "$1" ]] || die "not a directory: $1"; echo "$1"; return; }

    local candidates=(
        /Volumes/bootfs       # macOS — Raspberry Pi OS Bookworm
        /Volumes/boot         # macOS — Raspberry Pi OS legacy
        /Volumes/system-boot  # macOS — Ubuntu Server
        /media/"$USER"/bootfs
        /media/"$USER"/boot
        /media/"$USER"/system-boot
        /mnt/bootfs
        /mnt/boot
    )
    for p in "${candidates[@]}"; do
        [[ -d "$p" ]] && { echo "$p"; return; }
    done

    die "no Pi boot partition found — insert the SD card first, or pass the path as an argument"
}

# ── detect OS type ────────────────────────────────────────────────────────────

detect_os() {
    local boot="$1"
    if [[ -f "$boot/network-config" || -f "$boot/user-data" ]]; then
        echo "ubuntu"; return
    fi
    local bn; bn=$(basename "$boot")
    if [[ "$bn" == "bootfs" ]]; then
        echo "bookworm"; return
    fi
    if [[ -f "$boot/config.txt" ]] && grep -q "arm_64bit\|auto_initramfs" "$boot/config.txt" 2>/dev/null; then
        echo "bookworm"; return
    fi
    echo "legacy"
}

pi_boot_path() {
    case "$1" in
        bookworm|ubuntu) echo "/boot/firmware" ;;
        *)               echo "/boot" ;;
    esac
}

read_default_app_from_dist() {
    python3 -c "
import json, sys
try:
    with open(sys.argv[1], encoding='utf-8') as f:
        print(json.load(f).get('default_app', '?'))
except Exception as e:
    print(f'? ({e})', file=sys.stderr)
    print('?')
" "$DIST_DIR/config.json" 2>/dev/null || echo "?"
}

read_wifi_ssid_from_dist() {
    python3 -c "
import json, sys
try:
    with open(sys.argv[1], encoding='utf-8') as f:
        print(str(json.load(f).get('last_wifi_ssid', '') or '').strip())
except Exception:
    print('')
" "$DIST_DIR/config.json" 2>/dev/null || echo ""
}

validate_dist_config() {
    local wifi_merge_mode="${1:-smart}"
    local cfg="$DIST_DIR/config.json"
    [[ -f "$cfg" ]] || return 0

    local display_type default_app
    display_type=$(python3 -c "
import json, sys
try:
    print(json.load(open(sys.argv[1])).get('display_type', ''))
except Exception:
    print('')
" "$cfg" 2>/dev/null || echo "")
    default_app=$(python3 -c "
import json, sys
try:
    print(json.load(open(sys.argv[1])).get('default_app', ''))
except Exception:
    print('')
" "$cfg" 2>/dev/null || echo "")

    if [[ "$display_type" != "eink" && "$display_type" != "lcd" ]]; then
        die "dist/config.json: display_type='$display_type' is invalid — must be 'eink' or 'lcd'"
    fi

    local app_lower
    app_lower=$(printf '%s' "$default_app" | tr '[:upper:]' '[:lower:]' | tr -d ' _')
    if [[ "$app_lower" == "claudebuddy" && "$display_type" != "lcd" ]]; then
        die "dist/config.json: ClaudeBuddy requires display_type='lcd' (got '$display_type')"
    fi

    local wifi_ssid_in_dist; wifi_ssid_in_dist=$(read_wifi_ssid_from_dist)
    if [[ "$wifi_merge_mode" == "override" && -z "$wifi_ssid_in_dist" ]]; then
        info "WiFi WARN      : --override-wifi set but no SSID in dist — Pi will boot without network!"
    fi

    info "config check   : default_app=$default_app  display_type=$display_type  ← verify this matches your hardware"
}

# ── patch cmdline.txt ─────────────────────────────────────────────────────────

deploy_run_path() {
    # Bookworm mounts the FAT boot partition at /boot/firmware (not /boot).
    echo "$(pi_boot_path "$1")/${DEPLOY_SCRIPT_NAME}"
}

patch_cmdline() {
    local boot="$1" run_path="$2"
    local file="$boot/cmdline.txt"
    [[ -f "$file" ]] || die "cmdline.txt not found in $boot"

    cp "$file" "$file.bak"

    local content
    content=$(tr -d '\n' < "$file")
    content=$(printf '%s' "$content" \
        | sed 's/ systemd\.run=[^ ]*//g' \
        | sed 's/ systemd\.run_success_action=[^ ]*//g' \
        | sed 's/ systemd\.run_failure_action=[^ ]*//g' \
        | sed 's/ systemd\.unit=[^ ]*//g')

    printf '%s systemd.run=%s systemd.run_success_action=reboot systemd.unit=kernel-command-line.target\n' \
        "$content" "$run_path" > "$file"

    if ! grep -qF "systemd.run=${run_path}" "$file"; then
        die "failed to patch cmdline.txt with systemd.run=${run_path}"
    fi

    info "patched cmdline.txt  (systemd.run=${run_path})"
}

# ── write the on-Pi deploy script ─────────────────────────────────────────────

write_deploy_script() {
    local dest="$1" pi_boot="$2" install_dir="$3" pi_user="$4" run_services="$5"
    local wifi_merge_mode="${6:-smart}"
    local env_wifi_b64_ssid="${7:-}" env_wifi_b64_pass="${8:-}"

    cat > "$dest" <<SCRIPT
#!/bin/bash
set -euo pipefail

INSTALL_DIR="${install_dir}"
PI_USER="${pi_user}"
# Bookworm mounts the FAT partition at /boot/firmware (setup-sd-card.sh uses the same layout).
PI_BOOT="${pi_boot}"
if [[ ! -f "\${PI_BOOT}/${DEPLOY_SCRIPT_NAME}" ]]; then
    if [[ -f "/boot/firmware/${DEPLOY_SCRIPT_NAME}" ]]; then
        PI_BOOT="/boot/firmware"
    elif [[ -f "/boot/${DEPLOY_SCRIPT_NAME}" ]]; then
        PI_BOOT="/boot"
    fi
fi
ARCHIVE="\${PI_BOOT}/${DEPLOY_ARCHIVE_NAME}"
LOG="\${PI_BOOT}/${DEPLOY_LOG_NAME}"
STAMP="\${INSTALL_DIR}/.sd-deploy-stamp"
RUN_SERVICES="${run_services}"

log() {
    local msg="\$(date -Iseconds) \$*"
    echo "\$msg"
    echo "\$msg" >> "\$LOG"
}

log "OVBuddy SD deploy starting (install_dir=\$INSTALL_DIR)"

deploy_failed() {
    local ec=\$?
    if [[ \$ec -ne 0 ]]; then
        log "deploy FAILED (exit \$ec) — clearing cmdline hook"
        mount -o remount,rw "\${PI_BOOT}" 2>/dev/null || true
        sed -i 's/ systemd\\.run=[^ ]*//g; s/ systemd\\.run_success_action=[^ ]*//g; s/ systemd\\.run_failure_action=[^ ]*//g; s/ systemd\\.unit=[^ ]*//g' \\
            "\${PI_BOOT}/cmdline.txt" 2>/dev/null || true
        rm -f "\${PI_BOOT}/${DEPLOY_ARCHIVE_NAME}" "\${PI_BOOT}/${DEPLOY_SCRIPT_NAME}"
        sync
    fi
}
trap deploy_failed EXIT

# ── stop running services ──────────────────────────────────────────────────────
for svc in ovbuddy ovbuddy-web ovbuddy-wifi; do
    systemctl stop "\$svc" 2>/dev/null || true
done

# ── backup existing config files before overwrite ─────────────────────────────
mkdir -p "\$INSTALL_DIR"
CONFIG_BACKUP=""
CONFIG_OVBUDDY_BACKUP=""
if [[ -f "\$INSTALL_DIR/config.json" ]]; then
    CONFIG_BACKUP="\$(mktemp)"
    cp "\$INSTALL_DIR/config.json" "\$CONFIG_BACKUP"
    log "backed up existing config.json"
fi
if [[ -f "\$INSTALL_DIR/config_ovbuddy.json" ]]; then
    CONFIG_OVBUDDY_BACKUP="\$(mktemp)"
    cp "\$INSTALL_DIR/config_ovbuddy.json" "\$CONFIG_OVBUDDY_BACKUP"
    log "backed up existing config_ovbuddy.json"
fi

# ── install files ──────────────────────────────────────────────────────────────
tar -xzf "\$ARCHIVE" -C "\$INSTALL_DIR"
find "\$INSTALL_DIR" -name "*.py" -exec touch {} \\;
find "\$INSTALL_DIR" -name "*.sh" -exec chmod +x {} \\;
chown -R "\$PI_USER:\$PI_USER" "\$INSTALL_DIR"
log "files installed to \$INSTALL_DIR"

# ── remount boot partition read-write so config.txt and cmdline.txt can be patched ──
mount -o remount,rw "\${PI_BOOT}" 2>/dev/null || true

# ── enable SPI in boot config if not already set ──────────────────────────────
BOOT_CONFIG="\${PI_BOOT}/config.txt"
if [[ -f "\$BOOT_CONFIG" ]]; then
    if ! grep -qxF "dtparam=spi=on" "\$BOOT_CONFIG" 2>/dev/null; then
        echo "dtparam=spi=on" >> "\$BOOT_CONFIG"
        log "enabled SPI in \$BOOT_CONFIG"
    else
        log "SPI already enabled in \$BOOT_CONFIG"
    fi
else
    log "WARNING: \$BOOT_CONFIG not found — SPI may not be enabled, display may not work"
fi

# ── pre-inject WiFi from .env (baked in at deploy time) ───────────────────────
ENV_WIFI_B64_SSID="${env_wifi_b64_ssid}"
ENV_WIFI_B64_PASS="${env_wifi_b64_pass}"
if [[ -n "\$ENV_WIFI_B64_SSID" && -f "\$INSTALL_DIR/config.json" ]]; then
    python3 - "\$INSTALL_DIR/config.json" "\$ENV_WIFI_B64_SSID" "\$ENV_WIFI_B64_PASS" <<'PYEOF'
import json, sys, base64
cfg_path = sys.argv[1]
ssid = base64.b64decode(sys.argv[2]).decode()
pw   = base64.b64decode(sys.argv[3]).decode() if sys.argv[3] else ""
with open(cfg_path, encoding="utf-8") as f:
    cfg = json.load(f)
cfg["last_wifi_ssid"] = ssid
if pw:
    cfg["last_wifi_password"] = pw
with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2, ensure_ascii=False)
print(f"pre-injected WiFi from .env: {ssid}")
PYEOF
    log "WiFi from .env injected into config.json"
fi

# ── WiFi credentials: smart merge (see WIFI_MERGE_MODE) ───────────────────────
WIFI_MERGE_MODE="${wifi_merge_mode}"
if [[ "\$WIFI_MERGE_MODE" != "override" && -n "\$CONFIG_BACKUP" && -f "\$INSTALL_DIR/config.json" ]]; then
    python3 - "\$CONFIG_BACKUP" "\$INSTALL_DIR/config.json" "\$WIFI_MERGE_MODE" <<'PYEOF'
import json, sys
backup_path, cfg_path, mode = sys.argv[1], sys.argv[2], sys.argv[3]
wifi_keys = ("known_wifis", "last_wifi_ssid", "last_wifi_password")

def deployed_has_wifi(cfg):
    if not isinstance(cfg, dict):
        return False
    if str(cfg.get("last_wifi_ssid", "")).strip():
        return True
    known = cfg.get("known_wifis")
    return isinstance(known, dict) and bool(known)

try:
    with open(backup_path, encoding="utf-8") as f:
        old = json.load(f)
    with open(cfg_path, encoding="utf-8") as f:
        new = json.load(f)
    if mode == "preserve" or (mode == "smart" and not deployed_has_wifi(new)):
        if isinstance(old, dict):
            for k in wifi_keys:
                if k in old and old[k]:
                    new[k] = old[k]
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(new, f, indent=2, ensure_ascii=False)
        print("preserved WiFi credentials from previous Pi config")
    else:
        print("using WiFi credentials from deployed config.json")
except Exception as e:
    print(f"warning: WiFi merge failed: {e}", file=sys.stderr)
PYEOF
    rm -f "\$CONFIG_BACKUP"
elif [[ "\$WIFI_MERGE_MODE" == "override" ]]; then
    log "WiFi credentials: using deployed config.json (override)"
    rm -f "\$CONFIG_BACKUP"
else
    rm -f "\$CONFIG_BACKUP"
fi

# ── OVBuddy user settings: restore from backup (stations, lines, etc.) ────────
if [[ -n "\$CONFIG_OVBUDDY_BACKUP" && -f "\$INSTALL_DIR/config_ovbuddy.json" ]]; then
    python3 - "\$CONFIG_OVBUDDY_BACKUP" "\$INSTALL_DIR/config_ovbuddy.json" <<'PYEOF'
import json, sys
backup_path, cfg_path = sys.argv[1], sys.argv[2]
# Keys the user may have customised — preserve them over the deployed defaults.
user_keys = ("stations", "lines", "refresh_interval", "destination_prefixes_to_remove",
             "destination_exceptions", "max_departures", "departure_layout",
             "destination_scroll", "force_scroll", "scroll_speed_factor")
try:
    with open(backup_path, encoding="utf-8") as f:
        old = json.load(f)
    with open(cfg_path, encoding="utf-8") as f:
        new = json.load(f)
    if isinstance(old, dict):
        for k in user_keys:
            if k in old:
                new[k] = old[k]
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(new, f, indent=2, ensure_ascii=False)
    print("restored user OVBuddy settings (stations, lines, etc.) from previous config")
except Exception as e:
    print(f"warning: OVBuddy config restore failed: {e}", file=sys.stderr)
PYEOF
    rm -f "\$CONFIG_OVBUDDY_BACKUP"
else
    rm -f "\$CONFIG_OVBUDDY_BACKUP"
fi

# ── passwordless sudo (mirrors setup-sd-card.sh firstrun.sh) ──────────────────
# Ensure the Pi user can run sudo without a password so the first SSH deploy works.
# deploy.sh will replace this broad rule with granular per-command rules on first run.
if [[ ! -f /etc/sudoers.d/ovbuddy ]]; then
    mkdir -p /etc/sudoers.d
    echo "\$PI_USER ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/ovbuddy
    chmod 0440 /etc/sudoers.d/ovbuddy
    log "passwordless sudo configured for \$PI_USER"
fi

# ── package installation service (runs after network is up on next boot) ───────
# We cannot apt-get/pip here because networking is not yet up (systemd.run runs
# before network-online.target). Instead, install a one-shot service that fires
# after networking is available. This mirrors what deploy.sh does over SSH.
log "creating ovbuddy-packages.service (runs on next boot after network)"
cat > /etc/systemd/system/ovbuddy-packages.service << 'PKGEOF'
[Unit]
Description=OVBuddy Package Installation
After=network-online.target
Wants=network-online.target
ConditionPathExists=!/etc/ovbuddy-packages-done

[Service]
Type=oneshot
RemainAfterExit=yes
# Give the network a moment to settle before hitting apt mirrors.
ExecStartPre=/bin/sleep 10
# System packages
ExecStart=/usr/bin/apt-get update -qq
ExecStart=/usr/bin/apt-get install -y git avahi-daemon bluez bluetooth pi-bluetooth python3 python3-pip python3-pil libopenjp2-7 libtiff6 python3-lgpio python3-gpiozero python3-spidev hostapd dnsmasq
# Python packages (try break-system-packages first; --user as fallback)
ExecStart=/bin/bash -c 'pip3 install --break-system-packages flask requests Pillow pyqrcode pypng zeroconf ifaddr lgpio luma.lcd bleak bless 2>/dev/null || pip3 install --user flask requests Pillow pyqrcode pypng zeroconf ifaddr lgpio luma.lcd bleak bless'
# Enable mDNS so Pi is reachable as *.local
ExecStart=/bin/systemctl enable --now avahi-daemon
# Restart app services now that packages are in place
ExecStart=/bin/bash -c 'systemctl restart ovbuddy 2>/dev/null || true'
ExecStart=/bin/bash -c 'systemctl restart ovbuddy-web 2>/dev/null || true'
ExecStart=/bin/touch /etc/ovbuddy-packages-done

[Install]
WantedBy=multi-user.target
PKGEOF
systemctl enable ovbuddy-packages.service
log "ovbuddy-packages.service enabled"

# ── record deploy stamp ────────────────────────────────────────────────────────
DEFAULT_APP="?"
if [[ -f "\$INSTALL_DIR/config.json" ]]; then
    DEFAULT_APP=\$(python3 -c "import json; print(json.load(open('\$INSTALL_DIR/config.json')).get('default_app','?'))" 2>/dev/null || echo "?")
fi
date -Iseconds > "\$STAMP"
echo "default_app=\$DEFAULT_APP" >> "\$STAMP"
log "deployed default_app=\$DEFAULT_APP (stamp: \$STAMP)"

SCRIPT

    cat >> "$dest" <<SCRIPT
# ── install / refresh systemd services ────────────────────────────────────────
# Auto-detect fresh install (service not yet registered) even without --with-services.
FRESH_INSTALL=false
[[ ! -f "/etc/systemd/system/ovbuddy.service" ]] && FRESH_INSTALL=true

if [[ "\$RUN_SERVICES" == "true" || "\$FRESH_INSTALL" == "true" ]]; then
    if [[ "\$FRESH_INSTALL" == "true" && "\$RUN_SERVICES" != "true" ]]; then
        log "fresh install detected — running service install (ovbuddy.service not in systemd)"
    else
        log "running service install (--with-services)"
    fi
    SERVICE_INSTALLER="\$INSTALL_DIR/install-all-services.sh"
    if [[ -f "\$SERVICE_INSTALLER" ]]; then
        if timeout 120 bash "\$SERVICE_INSTALLER"; then
            log "services installed/updated"
        else
            log "WARNING: service install failed or timed out after 120s"
        fi
    else
        log "WARNING: \$SERVICE_INSTALLER not found — services may not start on reboot"
    fi
fi

# ── cleanup ────────────────────────────────────────────────────────────────────
rm -f "\${PI_BOOT}/${DEPLOY_ARCHIVE_NAME}"
mount -o remount,rw "\$PI_BOOT" 2>/dev/null || true
sed -i 's/ systemd\\.run=[^ ]*//g; s/ systemd\\.run_success_action=[^ ]*//g; s/ systemd\\.run_failure_action=[^ ]*//g; s/ systemd\\.unit=[^ ]*//g' \\
    "\${PI_BOOT}/cmdline.txt" 2>/dev/null || true
rm -f "\${PI_BOOT}/${DEPLOY_SCRIPT_NAME}"
sync

log "OVBuddy SD deploy complete. Rebooting..."
/sbin/reboot
SCRIPT

    chmod +x "$dest"
    if [[ ! -x "$dest" ]]; then
        die "failed to make ${DEPLOY_SCRIPT_NAME} executable on boot partition"
    fi
}

# ── usage ─────────────────────────────────────────────────────────────────────

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS] [BOOT_PATH]

Deploy OVBuddy app files to a Pi via SD card.

Arguments:
  BOOT_PATH       Path to the mounted boot partition (auto-detected if omitted)

Options:
  --with-config     Also deploy web_settings.json
  --preserve-wifi   Keep WiFi credentials already on the Pi (ignore dist/config.json)
  --override-wifi   Always use WiFi from dist/config.json (skip Pi merge entirely)
                    Default: deploy WiFi from dist when last_wifi_ssid is set there,
                    otherwise preserve credentials already on the Pi
  --user NAME       Pi username (default: pi)
  --app-dir DIR   App install path on the Pi (default: /home/pi/ovbuddy)
  --with-services Run install-all-services.sh after deploy (slow; may run apt)
                  Default: auto-detected — runs install if service files are missing,
                  skips it on known-good Pi (file-only update)
  -h, --help      Show this help
EOF
    exit 0
}

# ── main ──────────────────────────────────────────────────────────────────────

main() {
    local boot_arg="" with_web_settings=false pi_user="pi"
    local install_dir="/home/pi/ovbuddy" run_services=false force_os=""
    local wifi_merge_mode="smart"

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --with-config)    with_web_settings=true; shift ;;
            --preserve-wifi)  wifi_merge_mode="preserve"; shift ;;
            --override-wifi)  wifi_merge_mode="override"; shift ;;
            --user)           pi_user="$2"; shift 2 ;;
            --app-dir)        install_dir="$2"; shift 2 ;;
            --with-services)  run_services=true; shift ;;
            --no-services)    run_services=false; shift ;;  # legacy alias
            --os)             force_os="$2"; shift 2 ;;
            -h|--help)        usage ;;
            -*)               die "unknown option: $1" ;;
            *)                boot_arg="$1"; shift ;;
        esac
    done

    # Load .env for WIFI_SSID / WIFI_PASSWORD / WIFI_COUNTRY (optional)
    local env_file="$PROJECT_ROOT/.env"
    if [[ -f "$env_file" ]]; then
        set -a
        # shellcheck source=/dev/null
        source "$env_file"
        set +a
    fi

    printf '\nOVBuddy SD Card Deploy\n──────────────────────\n'

    local boot; boot=$(find_boot "$boot_arg")
    info "boot partition : $boot"

    local os
    if [[ -n "$force_os" ]]; then
        os="$force_os"
        info "OS type        : $os (forced)"
    else
        os=$(detect_os "$boot")
        info "OS type        : $os"
    fi

    local pi_boot; pi_boot=$(pi_boot_path "$os")
    local default_app; default_app=$(read_default_app_from_dist)
    local wifi_ssid; wifi_ssid=$(read_wifi_ssid_from_dist)

    # If dist/config.json has no WiFi but .env does, use the .env credentials
    local env_b64_ssid="" env_b64_pass=""
    if [[ -z "$wifi_ssid" && -n "${WIFI_SSID:-}" && "$wifi_merge_mode" != "preserve" ]]; then
        wifi_ssid="${WIFI_SSID}"
        env_b64_ssid=$(printf '%s' "${WIFI_SSID}" | base64)
        env_b64_pass=$(printf '%s' "${WIFI_PASSWORD:-}" | base64)
    fi

    info "Pi boot path   : $pi_boot"
    info "install dir    : $install_dir (user: $pi_user)"
    info "default_app    : $default_app (from dist/config.json)"
    info "config         : always deployed"
    case "$wifi_merge_mode" in
        preserve)
            info "WiFi           : preserve Pi credentials (--preserve-wifi)" ;;
        override)
            info "WiFi           : from dist/config.json (--override-wifi)" ;;
        *)
            if [[ -n "$wifi_ssid" && -n "$env_b64_ssid" ]]; then
                info "WiFi           : deploy $wifi_ssid (from .env)"
            elif [[ -n "$wifi_ssid" ]]; then
                info "WiFi           : deploy $wifi_ssid from dist/config.json"
            else
                info "WiFi           : preserve Pi credentials (none set in dist or .env)"
            fi ;;
    esac
    $with_web_settings \
        && info "web_settings   : included (--with-config)" \
        || info "web_settings   : skipped"
    $run_services \
        && info "services       : reinstall via install-all-services.sh (--with-services)" \
        || info "services       : auto-detect (will install if missing on Pi, skip if already present)"
    printf '\n'

    # ── check free space on boot partition ───────────────────────────────────
    local dist_kb; dist_kb=$(du -sk "$DIST_DIR" | awk '{print $1}')
    local free_kb
    if free_kb=$(df -k "$boot" 2>/dev/null | awk 'NR==2{print $4}'); then
        if (( free_kb < dist_kb + 2048 )); then
            die "not enough space on boot partition (need ~${dist_kb}KB, have ${free_kb}KB)"
        fi
        info "space check    : OK (${free_kb}KB free, need ~${dist_kb}KB)"
    fi
    printf '\n'

    # ── validate dist/config.json before bundling ─────────────────────────────
    validate_dist_config "$wifi_merge_mode"
    printf '\n'

    # ── build tar archive (always include config*.json) ───────────────────────
    printf 'Bundling app files…\n'

    local archive_path="$boot/$DEPLOY_ARCHIVE_NAME"
    local tar_exclude=()
    if ! $with_web_settings; then
        tar_exclude=(--exclude="./web_settings.json")
    fi

    rm -f "$archive_path"

    tar -czf "$archive_path" \
        ${tar_exclude[@]+"${tar_exclude[@]}"} \
        -C "$DIST_DIR" \
        .

    # Verify config is in the bundle
    if ! tar -tzf "$archive_path" | grep -q '^\./config\.json$'; then
        die "config.json missing from deploy archive"
    fi

    local bundled_app
    bundled_app=$(tar -xOf "$archive_path" ./config.json | python3 -c "import json,sys; print(json.load(sys.stdin).get('default_app','?'))" 2>/dev/null || echo "?")
    if [[ "$bundled_app" != "$default_app" ]]; then
        die "bundle default_app mismatch: dist=$default_app archive=$bundled_app"
    fi

    local archive_kb; archive_kb=$(du -sk "$archive_path" | awk '{print $1}')
    info "archive        : $DEPLOY_ARCHIVE_NAME (${archive_kb}KB, default_app=$bundled_app)"

    # ── write the deploy script ───────────────────────────────────────────────
    local script_path="$boot/$DEPLOY_SCRIPT_NAME"
    rm -f "$script_path" "$boot/$DEPLOY_LOG_NAME"
    write_deploy_script "$script_path" "$pi_boot" "$install_dir" "$pi_user" "$run_services" "$wifi_merge_mode" "$env_b64_ssid" "$env_b64_pass"
    info "deploy script  : $DEPLOY_SCRIPT_NAME (verified executable)"

    # ── patch cmdline.txt ─────────────────────────────────────────────────────
    local run_path; run_path=$(deploy_run_path "$os")
    patch_cmdline "$boot" "$run_path"
    sync

    cat <<EOF

Done. On next boot the Pi will:
  1. Stop running OVBuddy services
  2. Install app files to ${install_dir} (default_app=${bundled_app})
  3. Enable SPI in config.txt if not already set
  4. Apply WiFi from dist/config.json$( [[ -n "$wifi_ssid" && "$wifi_merge_mode" != "preserve" ]] && echo " ($wifi_ssid)" || echo " (or preserve Pi credentials if unset)" )
  5. Install systemd service units if missing (fresh Pi) or if --with-services was passed
  6. Remove the deploy bundle, restore cmdline.txt, and reboot
  7. After network connects: install all apt + pip packages (ovbuddy-packages.service)
  8. Display should show the IP/QR screen for web config at :8080

If WiFi is not configured, connect to the AP (${bundled_app} uses ap_ssid from config).

After boot, re-insert the SD card and read the deploy log:
  cat ${boot}/${DEPLOY_LOG_NAME}
  → last line "deploy complete" = success
  → "WARNING" or "deploy FAILED" lines = check those for the root cause
  → file missing = deploy never ran; check ${boot}/cmdline.txt for:
    systemd.run=${run_path}

Safely eject the card and insert it into the Pi.
EOF

    # ── Mac-side: install bleak for tools/mac-bridge/bridge.py ───────────────
    echo ""
    echo "Checking Mac-side Terminal Buddy dependencies..."
    if ! python3 -c "import bleak" 2>/dev/null; then
        echo "  Installing bleak (BLE bridge for Claude Code terminal)..."
        BLEAK_OK=false
        if command -v uv &>/dev/null; then
            uv pip install bleak 2>/dev/null && BLEAK_OK=true || true
        fi
        if [ "$BLEAK_OK" = false ]; then
            python3 -m pip install --user bleak 2>/dev/null && BLEAK_OK=true || true
        fi
        if [ "$BLEAK_OK" = false ]; then
            python3 -m pip install --break-system-packages bleak 2>/dev/null && BLEAK_OK=true || true
        fi
        if [ "$BLEAK_OK" = false ]; then
            pip3 install --break-system-packages bleak 2>/dev/null && BLEAK_OK=true || true
        fi
        if [ "$BLEAK_OK" = false ]; then
            BRIDGE_VENV="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../tools/mac-bridge/.venv"
            if python3 -m venv "$BRIDGE_VENV" 2>/dev/null && "$BRIDGE_VENV/bin/pip" install bleak 2>/dev/null; then
                BLEAK_OK=true
                echo "  ℹ bleak installed in local venv: ${BRIDGE_VENV}"
                echo "    Update your MCP server config to use: ${BRIDGE_VENV}/bin/python"
            fi
        fi
        if [ "$BLEAK_OK" = true ] && python3 -c "import bleak" 2>/dev/null; then
            echo "  ✓ bleak installed"
        else
            echo "  ⚠ Could not install bleak automatically"
            echo "    Try: pip3 install --break-system-packages bleak"
            echo "    Or:  uv pip install bleak   (brew install uv)"
        fi
    else
        echo "  ✓ bleak already installed"
    fi
}

main "$@"
