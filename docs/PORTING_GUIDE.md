# Device Porting Guide

To bring up a new ARM64 Android tablet or phone on **Project ChromaOS**, use [`Project-ChromaOS/build`](https://github.com/Project-ChromaOS/build) (`TASK=new-board`) or `tools/new-device.py` directly:

```bash
# Recommended (scaffolds both device_<vendor>/<codename> and build/boards/<vendor>-<codename>.yaml):
../build/compile.sh TASK=new-board --vendor <vendor> --codename <codename> --soc <soc> --gpu-profile generic-drm

# Or standalone inside ChromaOS:
python3 tools/new-device.py \
  --vendor <vendor> \
  --codename <codename> \
  --soc <soc> \
  --gpu-profile generic-drm \
  --kver <kernel_version>
```

ChromaOS supports both **boot-image injected UEFI + Visor** (`boot.bootmgr: external`, as used by [`Project-ChromaOS/UEFI-ChromaOS`](https://github.com/Project-ChromaOS/UEFI-ChromaOS) based on [`android_device_xiaomi_piano-uefi`](https://github.com/xiaomi-pad-8-pro-development/android_device_xiaomi_piano-uefi)) and standalone **`uefi.img` + `systemd-boot`** (`boot.bootmgr: systemd-boot`).

For wireless/SoC/board microcode, declare shared `kernel.firmware_sets` from [`Project-ChromaOS/firmware`](https://github.com/Project-ChromaOS/firmware) in `device.yaml` instead of duplicating `firmware.tar.zst`.

## Minimal `device_<vendor>/<codename>` Layout

```text
device_<vendor>/<codename>/
├── device.yaml
├── README.md
├── flash.sh
├── boot/                 # Optional standalone uefi.img / dtbo.img, or README pointing to Mu-Silicium / Visor ZIP repo
├── kernel/
│   ├── Image             # Near-mainline ARM64 kernel
│   ├── <board>.dtb       # Board Device Tree
│   └── modules.tar.zst   # /lib/modules/<version> tarball
├── firmware/
│   ├── firmware.manifest # SHA256 inventory
│   └── firmware.tar.zst  # /lib/firmware payload
├── rootfs-overlay/       # Optional Upstart units, ALSA UCM2, hardware daemons
└── state-overlay/        # Optional /mnt/stateful_partition extras
```

## Boot Modes & Partition Discovery

`initramfs` honors standard kernel command-line options emitted from `device.yaml`:

- **Dual-boot / Loopback mode (`--mode loopback`)**:
  - Put `fydeos.img` at `<host_partition>/fydeos/fydeos.img`.
  - By default `init` scans `PARTNAME` in order: `win_data`, `Data`, `userdata`, `chroma`, `linux`, and probes `ntfs3`, `ext4`, `f2fs`, `exfat`, `vfat`.
  - Override explicitly with `boot.partlabel` or `boot.image_relpath` in `device.yaml`.
- **Direct GPT / USB / SD mode (`--mode raw`)**:
  - `chroma-build.py` embeds the updated `esp/` into the GPT `EFI-SYSTEM` partition and passes `chroma.rootdev=PARTLABEL=ROOT-A`.

## Tips for New SoCs

1. **UFS / Storage / Display Clock Drivers**: Build UFS, `dispcc`, panel/backlight, and `gpio_shared_proxy` built-in (`=y`) if `initramfs` must mount `userdata`/`win_data` before modules load, or declare early DRM/PHY modules under `boot.early_modules`.
2. **Android 13 Container (`ARC++`)**: Mainline >= 6.x kernels need `CONFIG_ANDROID_BINDERFS=y` and `CONFIG_DRM_VKMS=m` (for Android `minigbm` when hardware KMS is primary); `common/patchers.py` automatically transforms `android/config.json`.
3. **Verify Before Flashing**: Run `sudo python3 tools/verify-image.py --release ./dist/<device> --kver <kernel_version>`.

## Optional device hooks

Generic images require no device scripts. For ports that need custom setup, a
device.yaml mapping named `hooks` may contain these relative paths.

| Key | Program and arguments | When it runs |
| --- | --- | --- |
| initramfs | Bash script with the staging root | Before packaging /init |
| rootfs | Python script with ROOT-A and the ChromaOS directory | After the device overlay and generic ARC configuration |
| verify | Python script with read-only ROOT-A, ESP, BLS entry and kernel release | During image verification |

The initramfs script must install a static executable at `/device-init`.
PID 1 calls it with `early` after mounting /dev, /proc and /sys, then
`host-mounted` after a successful loopback host mount. A nonzero result
triggers the fatal path. The `fatal` call runs only before switching root.
Stage `/private-host` to keep the loopback host mount out of the OS.
For boards with hooks, developer boot flags are off unless `boot.debug` is
explicitly true. Existing manifests without hooks retain the old boot options.

Set `features.linux_seed` to a Debian archive path relative to the device
directory to enable the mapped backend. Supply a matching `.sha256` file
and the companion cros-container checkout. This requires `crostini_bridge`
and cannot be combined with `--linux-rootfs`. Without a seed, the existing
STATE installation and daemon remain in use.

Review the entire device tree before enabling `--allow-device-hooks` on
chroma-build.py or verify-image.py. Both tools accept `--device DIR`.
These scripts run with the caller's privileges. Use an isolated build VM.
validate-device.py checks paths without running any hook. Omitting the
device during verification runs only the generic checks.
