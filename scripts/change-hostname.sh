#!/bin/bash

# Script to change the Pi's hostname (mDNS name) remotely.
# After rebooting, the Pi will be reachable at <new-name>.local

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Load .env
if [ ! -f .env ]; then
    echo -e "${RED}Error: .env file not found!${NC}"
    echo "Please create a .env file with PI_HOST, PI_USER, PI_PASSWORD."
    exit 1
fi
set -a; source .env; set +a

if [ -z "$PI_HOST" ] || [ -z "$PI_USER" ] || [ -z "$PI_PASSWORD" ]; then
    echo -e "${RED}Error: PI_HOST, PI_USER, and PI_PASSWORD must be set in .env${NC}"
    exit 1
fi

if ! command -v sshpass &> /dev/null; then
    echo -e "${RED}Error: sshpass is required${NC}"
    echo "  macOS: brew install hudochenkov/sshpass/sshpass"
    echo "  Linux: apt-get install sshpass"
    exit 1
fi

# Resolve to IP — try PI_HOST first, then fall back to ovbuddy.local so the script
# still works when .env has already been updated to the new name but the Pi hasn't
# been renamed yet.
SSH_OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10"
PI_SSH_HOST=""
for try_host in "$PI_HOST" "ovbuddy.local"; do
    PI_IP=$(ping -c 1 -W 1 "$try_host" 2>/dev/null | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1)
    if [ -n "$PI_IP" ]; then
        PI_SSH_HOST="$PI_IP"
        break
    fi
done
if [ -z "$PI_SSH_HOST" ]; then
    echo -e "${RED}Error: Cannot reach the Pi — is it online?${NC}"
    exit 1
fi

# Read current hostname from Pi
CURRENT_HOSTNAME=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "hostname" 2>/dev/null | tr -d '[:space:]')

echo -e "${BLUE}=== Pi Hostname Changer ===${NC}"
echo ""
echo -e "Current hostname : ${YELLOW}${CURRENT_HOSTNAME}${NC}  (reachable as ${YELLOW}${CURRENT_HOSTNAME}.local${NC})"
echo ""

# Prompt for new hostname
if [ -n "$1" ]; then
    NEW_HOSTNAME="$1"
else
    read -rp "New hostname (leave empty to cancel): " NEW_HOSTNAME
fi

NEW_HOSTNAME=$(echo "$NEW_HOSTNAME" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9-')

if [ -z "$NEW_HOSTNAME" ]; then
    echo "Cancelled."
    exit 0
fi

if [ "$NEW_HOSTNAME" = "$CURRENT_HOSTNAME" ]; then
    echo -e "${YELLOW}Hostname is already '${NEW_HOSTNAME}' — nothing to do.${NC}"
    exit 0
fi

# Validate: must start/end with alphanumeric, max 63 chars
if [[ ! "$NEW_HOSTNAME" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; then
    echo -e "${RED}Error: '${NEW_HOSTNAME}' is not a valid hostname.${NC}"
    echo "  Use lowercase letters, digits, and hyphens only. Must not start or end with a hyphen."
    exit 1
fi
if [ ${#NEW_HOSTNAME} -gt 63 ]; then
    echo -e "${RED}Error: hostname must be 63 characters or fewer.${NC}"
    exit 1
fi

echo ""
echo -e "  ${CURRENT_HOSTNAME}.local  →  ${GREEN}${NEW_HOSTNAME}.local${NC}"
echo ""
read -rp "Apply this change and reboot? [y/N] " CONFIRM
case "$CONFIRM" in
    [yY][eE][sS]|[yY]) ;;
    *) echo "Cancelled."; exit 0 ;;
esac

echo ""
echo -e "${YELLOW}Applying hostname change...${NC}"

# Run all privileged commands in one sudo -S bash -c block so we only need to
# supply the password once. Commands inside the subshell run with their own
# stdin/stdout, so shell redirections (>) work normally for writing files.
sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" \
    "echo '${PI_PASSWORD}' | sudo -S bash -c '
        set -e

        # Write new hostname
        echo \"${NEW_HOSTNAME}\" > /etc/hostname

        # Update /etc/hosts: replace 127.0.1.1 line if present, otherwise append it
        if grep -q \"127\.0\.1\.1\" /etc/hosts; then
            sed -i \"s/^127\.0\.1\.1.*/127.0.1.1\t${NEW_HOSTNAME}/\" /etc/hosts
        else
            printf \"127.0.1.1\t${NEW_HOSTNAME}\n\" >> /etc/hosts
        fi

        # Apply immediately (also rewrites /etc/hostname atomically)
        hostnamectl set-hostname \"${NEW_HOSTNAME}\"

        # Restart avahi so the new mDNS name is advertised after reboot
        systemctl restart avahi-daemon 2>/dev/null || true

        echo \"Hostname updated to ${NEW_HOSTNAME}\"
    ' && echo '${PI_PASSWORD}' | sudo -S reboot" 2>/dev/null

echo -e "${GREEN}Done!${NC}"
echo ""
echo "The Pi is rebooting. After ~30 seconds it will be reachable at:"
echo -e "  ${GREEN}${NEW_HOSTNAME}.local${NC}"
echo ""
echo "Update PI_HOST in your .env file:"
echo "  PI_HOST=${NEW_HOSTNAME}.local"
