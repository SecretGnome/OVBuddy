#!/bin/bash

# Retrieve pre-built dbus-fast from Raspberry Pi (pip wheel cache preferred).
# Usage: ./scripts/retrieve-dbus-fast.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

if [ ! -f .env ]; then
    echo -e "${RED}Error: .env file not found!${NC}"
    exit 1
fi

set -a
source .env
set +a

if [ -z "$PI_HOST" ] || [ -z "$PI_USER" ] || [ -z "$PI_PASSWORD" ]; then
    echo -e "${RED}Error: PI_HOST, PI_USER, and PI_PASSWORD must be set in .env${NC}"
    exit 1
fi

if ! command -v sshpass &> /dev/null; then
    echo -e "${RED}Error: sshpass is required${NC}"
    exit 1
fi

SSH_OPTS="-o StrictHostKeyChecking=no"
SCP_OPTS="-o StrictHostKeyChecking=no"

PI_SSH_HOST="$PI_HOST"
if [[ "$PI_HOST" == *.local ]]; then
    HOSTNAME_SHORT=$(echo "$PI_HOST" | sed 's/\.local$//')
    PI_IP=$(arp -a 2>/dev/null | grep -i "$HOSTNAME_SHORT" | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1)
    if [ -z "$PI_IP" ]; then
        PI_IP=$(ping -c 1 -W 1 "$PI_HOST" 2>/dev/null | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1)
    fi
    if [ -n "$PI_IP" ] && [[ "$PI_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        PI_SSH_HOST="$PI_IP"
    fi
fi

LOCAL_PACKAGES_DIR="retrieved-packages"
mkdir -p "$LOCAL_PACKAGES_DIR"

echo -e "${YELLOW}Retrieving dbus-fast from ${PI_USER}@${PI_SSH_HOST}${NC}"
echo ""

# --- Primary: pip wheel cache ---
echo -e "${BLUE}Step 1: Looking for dbus_fast wheel in pip cache...${NC}"
REMOTE_WHEEL=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" '
    WHEEL=$(find "$HOME/.cache/pip/wheels" -name "dbus_fast-*.whl" 2>/dev/null | sort | tail -1)
    if [ -z "$WHEEL" ]; then
        CACHE_DIR=$(python3 -m pip cache dir 2>/dev/null || true)
        if [ -n "$CACHE_DIR" ] && [ -d "$CACHE_DIR/wheels" ]; then
            WHEEL=$(find "$CACHE_DIR/wheels" -name "dbus_fast-*.whl" 2>/dev/null | sort | tail -1)
        fi
    fi
    echo "$WHEEL"
' | tr -d '\r')

if [ -n "$REMOTE_WHEEL" ]; then
    WHEEL_NAME=$(basename "$REMOTE_WHEEL")
    LOCAL_WHEEL="${LOCAL_PACKAGES_DIR}/${WHEEL_NAME}"
    echo "  Found wheel: $REMOTE_WHEEL"
    sshpass -p "$PI_PASSWORD" scp $SCP_OPTS "${PI_USER}@${PI_SSH_HOST}:${REMOTE_WHEEL}" "$LOCAL_WHEEL"
    if [ -f "$LOCAL_WHEEL" ]; then
        SIZE=$(du -h "$LOCAL_WHEEL" | cut -f1)
        echo -e "${GREEN}✓ Wheel saved: $LOCAL_WHEEL (${SIZE})${NC}"
        if [[ "$WHEEL_NAME" == *cp311* ]]; then
            echo "  Wheel tags: cp311 (Python 3.11)"
        fi
        if [[ "$WHEEL_NAME" == *linux_armv6l* ]]; then
            echo "  Platform: linux_armv6l (Pi Zero / armv6l)"
        fi
        echo ""
        echo -e "${YELLOW}  Note: retrieved-packages/ is gitignored — back up the wheel if you need it on another machine.${NC}"
        echo ""
        echo "Install on deploy with: cd scripts && ./deploy.sh"
        echo "Or manually: ./scripts/install-dbus-fast.sh"
        exit 0
    fi
    echo -e "${YELLOW}  Wheel download failed, trying tarball fallback...${NC}"
else
    echo -e "${YELLOW}  No wheel in pip cache${NC}"
fi

# --- Fallback: site-packages tarball ---
echo ""
echo -e "${BLUE}Step 2: Fallback — tarball from site-packages...${NC}"
DBUS_LOCATION=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
    python3 -c 'import dbus_fast; import os; print(os.path.dirname(dbus_fast.__file__))' 2>/dev/null || echo ''
")

if [ -z "$DBUS_LOCATION" ]; then
    echo -e "${RED}Error: dbus_fast is not installed on the Pi${NC}"
    echo "Install first: pip3 install --user --break-system-packages dbus-fast"
    echo "Or complete deploy (bless install) then re-run this script while pip cache still has the wheel."
    exit 1
fi

echo "  Found dbus_fast at: $DBUS_LOCATION"

PYTHON_VERSION=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "python3 --version | grep -oE '[0-9]+\\.[0-9]+' | head -1")
ARCH=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "uname -m")
VERSION=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
    python3 -c 'import importlib.metadata; print(importlib.metadata.version(\"dbus-fast\"))' 2>/dev/null || echo unknown
")

PACKAGE_BASE_DIR=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "dirname '$DBUS_LOCATION'")
ARCHIVE_NAME="dbus-fast-${VERSION}-python${PYTHON_VERSION}-${ARCH}.tar.gz"
ARCHIVE_PATH="/tmp/${ARCHIVE_NAME}"

sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
    cd '$PACKAGE_BASE_DIR'
    DBUS_DIR=\$(basename '$DBUS_LOCATION')
    tar czf '$ARCHIVE_PATH' \\
        --exclude='__pycache__' \\
        --exclude='*.pyc' \\
        \"\$DBUS_DIR\" \\
        dbus_fast-*.dist-info 2>/dev/null || \\
    tar czf '$ARCHIVE_PATH' --exclude='__pycache__' \"\$DBUS_DIR\"
    test -f '$ARCHIVE_PATH' && ls -lh '$ARCHIVE_PATH'
"

LOCAL_ARCHIVE="${LOCAL_PACKAGES_DIR}/${ARCHIVE_NAME}"
sshpass -p "$PI_PASSWORD" scp $SCP_OPTS "${PI_USER}@${PI_SSH_HOST}:${ARCHIVE_PATH}" "$LOCAL_ARCHIVE"
sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "rm -f '$ARCHIVE_PATH'" 2>/dev/null || true

if [ -f "$LOCAL_ARCHIVE" ]; then
    SIZE=$(du -h "$LOCAL_ARCHIVE" | cut -f1)
    echo -e "${GREEN}✓ Tarball saved: $LOCAL_ARCHIVE (${SIZE})${NC}"
    echo -e "${YELLOW}  Note: deploy prefers .whl; use install-dbus-fast.sh for tarball installs${NC}"
else
    echo -e "${RED}Error: failed to retrieve dbus-fast${NC}"
    exit 1
fi
