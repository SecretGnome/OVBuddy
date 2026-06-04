# dbus-fast installation

`dbus-fast` is a compiled dependency of **bless** (ClaudeBuddy BLE). On Raspberry Pi Zero class hardware (`armv6l`, Python 3.11), building it during `pip install bless` can take a long time.

OVBuddy caches a **pre-built pip wheel** from your Pi so future deploys install in seconds instead of recompiling.

## Typical artifact

After one successful deploy (or `pip install bless`), retrieve saves a wheel like:

`retrieved-packages/dbus_fast-5.0.17-cp311-cp311-linux_armv6l.whl`

- **Import name**: `dbus_fast`
- **PyPI name**: `dbus-fast`
- **Tags**: `cp311` = Python 3.11, `linux_armv6l` = 32-bit ARM Pi Zero

Wheels are **not** committed to git (`retrieved-packages/` is gitignored). Back up the file if you use multiple workstations.

## Workflow

1. Deploy once (or install bless on the Pi) so pip builds and caches the wheel.
2. While the pip cache still has the wheel, on your Mac:

   ```bash
   ./scripts/retrieve-dbus-fast.sh
   ```

3. Future deploys install the wheel **before** `bleak` / `bless`:

   ```bash
   cd scripts && ./deploy.sh
   ```

   You should not see `Building wheel for dbus-fast` on matching Pi + Python versions.

## Scripts

| Script | Purpose |
|--------|---------|
| [`scripts/retrieve-dbus-fast.sh`](../scripts/retrieve-dbus-fast.sh) | Copy wheel from Pi `~/.cache/pip/wheels` (tarball fallback from site-packages) |
| [`scripts/install-dbus-fast.sh`](../scripts/install-dbus-fast.sh) | Install wheel or tarball on the Pi via SSH |
| [`scripts/deploy.sh`](../scripts/deploy.sh) | Auto-install matching wheel from `retrieved-packages/` before bless |

### Retrieve sources

Primary: newest `dbus_fast-*.whl` under:

- `~/.cache/pip/wheels/`
- `$(python3 -m pip cache dir)/wheels`

Example path from a Pi build:

`/home/pi/.cache/pip/wheels/ac/1b/15/9d4584271b29f6b86dfb0f55df5c9d7cc2b067628ec2630fc4/`

Fallback: tarball of `dbus_fast/` + `dbus_fast-*.dist-info/` if the cache was purged but `import dbus_fast` still works.

### Install on Pi

```bash
./scripts/install-dbus-fast.sh              # newest matching wheel
./scripts/install-dbus-fast.sh --user       # user site-packages (default)
./scripts/install-dbus-fast.sh dbus_fast-5.0.17-cp311-cp311-linux_armv6l.whl
```

## Compatibility

A wheel is only valid for the **same Python minor version** and **same ARM ABI**:

| `uname -m` | Wheel platform tag |
|------------|-------------------|
| `armv6l` | `linux_armv6l` |
| `armv7l` | `linux_armv7l` |
| `aarch64` | `linux_aarch64` |

Pi OS 64-bit (`aarch64`) needs a separate wheel from an `aarch64` build. `bleak` and `bless` still install from piwheels as usual; only **dbus-fast** needs this cache step.

## Troubleshooting

- **No wheel found on retrieve**: run retrieve soon after deploy; avoid `pip cache purge` on the Pi.
- **Deploy still compiles dbus-fast**: wheel missing or tags mismatch — check `python3 --version` and `uname -m`, re-run retrieve on that Pi.
- **bless works but retrieve fails**: ensure `python3 -c "import dbus_fast"` succeeds on the Pi first.

See also [`doc/CLAUDE_BUDDY.md`](CLAUDE_BUDDY.md) and [`doc/ZEROCONF_INSTALLATION.md`](ZEROCONF_INSTALLATION.md) (similar pre-built package flow).
