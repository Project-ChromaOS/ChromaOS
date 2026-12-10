# Device Porting Guide

To bring up a new ARM64 Android tablet or phone on **Project ChromaOS**, scaffold a `device-<vendor>-<codename>` repository with `tools/new-device.py`:

```bash
python3 tools/new-device.py \
  --vendor <vendor> \
  --codename <codename> \
  --soc <soc> \
  --gpu-profile generic-drm \
  --kver <kernel_version>
```

Available UEFI SoC configs in [`Project-ChromaOS/UEFI-ChromaOS`](https://github.com/Project-ChromaOS/UEFI-ChromaOS/tree/master/configs): `msm8916_defconfig`, `sdm660_defconfig`, `sdm845_defconfig`, `sc8280xp_defconfig`, `sm8550_defconfig`, `sm8750_defconfig`, `sm8850_defconfig`, `qcs8750_defconfig`.

## Minimal `device-<vendor>-<codename>` Layout

```text
device-<vendor>-<codename>/
├── device.yaml
├── README.md
├── boot/
│   ├── uefi.img          # Built from Project-ChromaOS/UEFI-ChromaOS
│   └── dtbo.img          # Optional vendor DTBO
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
