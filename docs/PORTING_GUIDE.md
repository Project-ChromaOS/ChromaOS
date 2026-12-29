# Device Porting Guide

Use `--fydeos` (or `--vmware`) to select the base image. For a read-only
hardware clock, set `features.sync_hwclock: false` to keep network and
disk time synchronization without writing the RTC. Set `boot.audit: userspace`
to let auditd enable auditing during startup. Set `overlays.soc_state: false`
when the board supplies its own SoC files and the STATE overlay would mask them.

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
