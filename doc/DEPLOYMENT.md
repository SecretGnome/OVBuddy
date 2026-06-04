# Deployment

OVBuddy is deployed by copying `dist/` to the Pi and installing/refreshing systemd services.

## Prerequisites

- A booted Pi reachable over SSH
- `sshpass` on your workstation (required by `scripts/deploy.sh` for password auth)

## Create `.env` (required)

`scripts/deploy.sh` reads a `.env` file (project root).

```bash
cat > .env <<'EOF'
PI_HOST=ovbuddy.local
PI_USER=pi
PI_PASSWORD=your_password
EOF
```

Notes:
- `PI_HOST` can be an IP (recommended if `.local` isn't resolving yet).
- The same `.env` file is used by both the SD-card setup script and deployment script.
- `PI_HOST`, `PI_USER`, and `PI_PASSWORD` will be auto-constructed from `HOSTNAME`, `USERNAME`, and `USER_PASSWORD` if not explicitly set.

## Run deployment

```bash
cd scripts
./deploy.sh
```

What it does (high level):
- copies files to `/home/${PI_USER}/ovbuddy`
- installs Python/system dependencies (including pre-built **dbus-fast** / **zeroconf** from `retrieved-packages/` when present)
- installs/refreshes sudoers rules used by the web UI
- installs/refreshes Bonjour/mDNS fixes (Avahi)
- installs/refreshes systemd services (`ovbuddy`, `ovbuddy-web`, `ovbuddy-wifi`)

## Flags

- `-main`: deploy only `ovbuddy.py` (and web UI assets) for faster iteration
- `-reboot`: reboot after deploy and verify services come back
- `--skip-deploy`: skip file copy, but still run dependency/setup steps

Examples:

```bash
cd scripts
./deploy.sh -main
./deploy.sh -reboot
./deploy.sh --skip-deploy
```

## Pre-built packages (optional, faster deploys)

Some dependencies compile slowly on Pi Zero hardware. After the first slow install on a Pi, cache artifacts on your workstation:

| Package | Retrieve script | Doc |
|---------|-----------------|-----|
| zeroconf | `./scripts/retrieve-zeroconf.sh` | [`doc/ZEROCONF_INSTALLATION.md`](ZEROCONF_INSTALLATION.md) |
| dbus-fast (bless) | `./scripts/retrieve-dbus-fast.sh` | [`doc/DBUS_FAST_INSTALLATION.md`](DBUS_FAST_INSTALLATION.md) |

Place outputs in `retrieved-packages/` (gitignored). `deploy.sh` installs matching wheels/archives before pip would rebuild them.






