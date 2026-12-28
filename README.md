# ChromaOS

[![CI](https://github.com/Project-ChromaOS/ChromaOS/actions/workflows/ci.yml/badge.svg)](https://github.com/Project-ChromaOS/ChromaOS/actions/workflows/ci.yml)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE)
![Arch: ARM64](https://img.shields.io/badge/Arch-ARM64-informational)

**Universal bare-metal builder & portability layer for running FydeOS (VMware ARM64) and mainline Linux desktops on Android hardware.**

Part of [**Project ChromaOS**](https://github.com/Project-ChromaOS) · [**Website**](https://code002.xyz) · [**Porting Handbook**](https://github.com/Project-ChromaOS/docs)

```mermaid
flowchart LR
  VM["Official FydeOS VMware (.vmdk/.ova)"] --> Builder["tools/chroma-build.py"]
  Dev["device.yaml + Image/DTB/modules"] --> Builder
  FW["Project-ChromaOS/firmware (firmware_sets)"] --> Builder
  SoC["soc/<gpu_profile> (Mesa/Turnip/minigbm)"] --> Builder
  CC["cros-container (unshare + pivot_root)"] --> Builder
  Builder --> Out["Verified Release (esp/ + fydeos.img or raw GPT)"]
```

## Why This Exists

Rebuilding ChromiumOS/FydeOS from full source for every smartphone and tablet requires hundreds of gigabytes of storage and immense build infrastructure. **ChromaOS** takes an unmodified official **FydeOS for VMware (ARM64)** disk image (`.vmdk` / `.ova`) and turns it into a device-ready bare-metal release by cleanly separating four layers:

1. **Universal `initramfs` (`initramfs/init.c`)**:
   - Cmdline-driven ARM64 static `/init` supporting **loopback images** on NTFS (`win_data`), ext4/f2fs (`userdata`), or exFAT/FAT32, AND **direct raw GPT partitions** (`chroma.rootdev=PARTLABEL=...`).
2. **Surgical Runtime Patchers (`common/patchers.py`)**:
   - Dynamically patches `libbrillo-storage.so` (`loop.max_part=15` minor shift `lsr w1, wN, #4`), wraps `/sbin/chromeos_startup`, configures ARC++ `config.json` for mainline Linux (`binderfs`, `/run/arc/bpf`, `sdcardfs_stub`), and injects device-declared early DRM probes without storing proprietary patched binaries in Git.
3. **SoC GPU Profiles (`soc/`)**:
   - Reusable Mesa / Freedreno / Turnip / `minigbm` userland overlays shared across all devices using the same GPU family (e.g., `soc/qcom-adreno`).
4. **Declarative Device Repositories (`device_<vendor>/<codename>`)**:
   - Driven solely by `device.yaml` + kernel `Image`/DTB/modules + firmware + UCM2/Upstart hardware helpers.

## Quick Build

```bash
# 1. Validate device manifest and assets
python3 tools/validate-device.py --device ../device_xiaomi/piano --strict-files

# 2. Build bare-metal release from official FydeOS VMware image
sudo python3 tools/chroma-build.py \
  --vmware /path/to/chromiumos.vmdk \
  --device ../device_xiaomi/piano \
  --mode loopback \
  --size-gb 20 \
  --gzip \
  --out ./dist/xiaomi-piano

# 3. Verify GPT CRC32, ext4 integrity, ROOT-A patches & BLS ESP layout
sudo python3 tools/verify-image.py \
  --release ./dist/xiaomi-piano \
  --kver 7.4.0-rc6-piano-fydeos
```

Use `--mode raw` to build a single self-contained GPT disk image (`chroma-<codename>.img`) ready to `dd` to USB/SD or a dedicated flash block device.

## ChromebookOS (Android 17 Desktop)

Experimental bare-metal bring-up for **ChromebookOS / Android 17 Desktop** (`arsp-26Q3-desktop-release`, `3200x2136` Turnip, touch, Wi-Fi 7, Type-C OTG/PD-PPS, audio) is available under [`chromebookos/`](chromebookos/README.md) and integrated into [`Project-ChromaOS/build`](https://github.com/Project-ChromaOS/build) (`TASK=chromebookos`).

## Reference & Supported Devices

| Device | Codename | SoC | `gpu_profile` | Repository | Status |
|---|---|---|---|---|---|
| Xiaomi Pad 8 Pro | `piano` | Snapdragon 8 Elite (`sm8750`) | [`qcom-adreno`](soc/README.md) | [`device_xiaomi/piano`](https://github.com/Project-ChromaOS/device_xiaomi/tree/main/piano) | Reference hardware |

## Development & Tests

```bash
bash initramfs/build_initrd.sh /tmp/initrd-test.img
python3 -m unittest discover -s tests -v
```

See [`docs/PORTING_GUIDE.md`](docs/PORTING_GUIDE.md) or the complete [**Project ChromaOS Porting Handbook**](https://github.com/Project-ChromaOS/docs) to port a new device.

## Community

- **Website (官网)**: [https://code002.xyz](https://code002.xyz)
- **QQ Group (交流群)**: `1092274657`
