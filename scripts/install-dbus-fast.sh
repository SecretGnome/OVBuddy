#!/bin/bash

# Install pre-built dbus-fast on Raspberry Pi (wheel preferred, tarball fallback).
# Usage: ./scripts/install-dbus-fast.sh [wheel-or-archive] [--user|--system]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

set -e

INSTALL_PREFERENCE="user"
ARCHIVE_ARG=""

for arg in "$@"; do
    case $arg in
        --user) INSTALL_PREFERENCE="user" ;;
        --system) INSTALL_PREFERENCE="system" ;;
        *)
            if [ -z "$ARCHIVE_ARG" ]; then
                ARCHIVE_ARG="$arg"
            fi
            ;;
    esac
done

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
    echo -e "${RED}Error: PI_HOST, PI_USER, and PI_PASSWORD must be set${NC}"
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

_arch_to_wheel_tag() {
    case "$1" in
        armv6l) echo "linux_armv6l" ;;
        armv7l) echo "linux_armv7l" ;;
        aarch64) echo "linux_aarch64" ;;
        *) echo "linux_$1" ;;
    esac
}

_select_matching_wheel() {
    local py_tag="cp$(echo "$1" | tr -d '.')"
    local plat_tag
    plat_tag=$(_arch_to_wheel_tag "$2")
    local dir="$3"
    local best=""
    for w in "$dir"/dbus_fast-*.whl; do
        [ -f "$w" ] || continue
        local base
        base=$(basename "$w")
        if [[ "$base" == *"${py_tag}"* ]] && [[ "$base" == *"${plat_tag}"* ]]; then
            best="$w"
            break
        fi
    done
    echo "$best"
}

RETRIEVED_DIR="retrieved-packages"
PACKAGE_PATH=""

TARGET_PY=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "python3 --version | grep -oE '[0-9]+\\.[0-9]+' | head -1")
TARGET_ARCH=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "uname -m")

if [ -n "$ARCHIVE_ARG" ]; then
    if [[ "$ARCHIVE_ARG" == *"/"* ]]; then
        PACKAGE_PATH="$ARCHIVE_ARG"
    else
        PACKAGE_PATH="${RETRIEVED_DIR}/$ARCHIVE_ARG"
    fi
else
    PACKAGE_PATH=$(_select_matching_wheel "$TARGET_PY" "$TARGET_ARCH" "$RETRIEVED_DIR")
    if [ -z "$PACKAGE_PATH" ] || [ ! -f "$PACKAGE_PATH" ]; then
        for t in "$RETRIEVED_DIR"/dbus-fast-*.tar.gz; do
            [ -f "$t" ] || continue
            tbase=$(basename "$t")
            if [[ "$tbase" == *"python${TARGET_PY}"* ]] && [[ "$tbase" == *"${TARGET_ARCH}"* ]]; then
                PACKAGE_PATH="$t"
                break
            fi
        done
    fi
fi

if [ -z "$PACKAGE_PATH" ] || [ ! -f "$PACKAGE_PATH" ]; then
    echo -e "${RED}Error: no matching dbus-fast package in ${RETRIEVED_DIR}/${NC}"
    echo "Expected wheel tags: cp${TARGET_PY//./} + $(_arch_to_wheel_tag "$TARGET_ARCH")"
    echo "Run: ./scripts/retrieve-dbus-fast.sh"
    exit 1
fi

echo -e "${YELLOW}Installing dbus-fast from $(basename "$PACKAGE_PATH") to ${PI_USER}@${PI_SSH_HOST}${NC}"
echo "  Target Python: $TARGET_PY  arch: $TARGET_ARCH"
echo ""

if [[ "$PACKAGE_PATH" == *.whl ]]; then
    WHEEL_NAME=$(basename "$PACKAGE_PATH")
    PY_TAG="cp${TARGET_PY//./}"
    PLAT=$(_arch_to_wheel_tag "$TARGET_ARCH")
    if [[ "$WHEEL_NAME" != *"${PY_TAG}"* ]]; then
        echo -e "${YELLOW}  Warning: wheel may not match Python ${TARGET_PY} (expected ${PY_TAG} in filename)${NC}"
    fi
    if [[ "$WHEEL_NAME" != *"${PLAT}"* ]]; then
        echo -e "${YELLOW}  Warning: wheel may not match architecture ${TARGET_ARCH} (expected ${PLAT})${NC}"
    fi

    REMOTE_WHEEL="/tmp/${WHEEL_NAME}"
    sshpass -p "$PI_PASSWORD" scp $SCP_OPTS "$PACKAGE_PATH" "${PI_USER}@${PI_SSH_HOST}:${REMOTE_WHEEL}"

    if [ "$INSTALL_PREFERENCE" = "system" ]; then
        PIP_CMD="sudo pip3 install --break-system-packages"
    else
        PIP_CMD="pip3 install --user --break-system-packages"
    fi

    sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
        $PIP_CMD '$REMOTE_WHEEL' && rm -f '$REMOTE_WHEEL'
    " || {
        echo -e "${RED}pip install wheel failed${NC}"
        exit 1
    }
else
    ARCHIVE_NAME=$(basename "$PACKAGE_PATH")
    REMOTE_ARCHIVE="/tmp/${ARCHIVE_NAME}"
    USER_SITE=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "python3 -c 'import site; print(site.getusersitepackages())'")
    sshpass -p "$PI_PASSWORD" scp $SCP_OPTS "$PACKAGE_PATH" "${PI_USER}@${PI_SSH_HOST}:${REMOTE_ARCHIVE}"
    if [ "$INSTALL_PREFERENCE" = "system" ]; then
        SITE=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "python3 -c 'import site; print(site.getsitepackages()[0])'")
        sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
            sudo mkdir -p '$SITE' && cd '$SITE' && sudo tar -xzf '$REMOTE_ARCHIVE' && rm -f '$REMOTE_ARCHIVE'
        "
    else
        sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
            mkdir -p '$USER_SITE' && cd '$USER_SITE' && tar -xzf '$REMOTE_ARCHIVE' && rm -f '$REMOTE_ARCHIVE'
        "
    fi
fi

INSTALLED=$(sshpass -p "$PI_PASSWORD" ssh $SSH_OPTS "${PI_USER}@${PI_SSH_HOST}" "
    python3 -c 'import dbus_fast; print(getattr(dbus_fast, \"__version__\", \"ok\"))' 2>&1
")
if [ $? -eq 0 ]; then
    echo -e "${GREEN}✓ dbus_fast installed (version: ${INSTALLED})${NC}"
else
    echo -e "${RED}Import failed: ${INSTALLED}${NC}"
    exit 1
fi
