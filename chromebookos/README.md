# ChromebookOS (Android 17 Desktop) Bare-Metal Support

Experimental bare-metal bring-up layer for running **ChromebookOS / Android 17 Desktop** (`arsp-26Q3-desktop-release`, tested with Dell XPS Googlebook `mica` `17.CL3B.260622.301.R2` ARM64 recovery image) on **Xiaomi Pad 8 Pro (`piano` / `sm8750`)** via **UEFI-ChromaOS** without modifying HyperOS (`sda33`, `sda34`), `boot_a`, `uefi_a`, or `dtbo_a`.

## Verified Bring-Up Status (`piano` / `sm8750`, Kernel `7.4.0-rc6-ChromaOS`)

- **Display**: Native `3200x2136` via `msm` DRM + Mesa Turnip (`vulkan.adreno.so` with `TU_DEBUG=noubwc` and `u_gralloc_fallback.c` returning `DRM_FORMAT_MOD_LINEAR` for `snapalloc` handles without `gmsm` magic).
- **System & Stability**: `CONFIG_RUST=y` + `CONFIG_ANDROID_BINDER_IPC_RUST=y`, `system_server` + `NexusLauncherActivity` desktop UI, VINTF `IWeaver` stub (`android.hardware.weaver-service.android-desktop.xml`), `post-fs-data` keystore/spblob reset for `keymint_soft`, and `tmpfs` mounts on `/mnt/user`, `/mnt/pass_through`, and `/mnt/runtime` for `vold` `emulated` storage.
- **Touch & USB Input**: `NT36532` THP (`piano_touchd` in `class core`), `pmic_pwrkey` / `pmic_resin` (`qcom_pon`), and USB OTG HID (`USB Optical Mouse`).
- **Wi-Fi 7 (`WCN7860`)**: `ath12k_wifi7` + `qrtr_mhi` + `/dev/wlan` symlink shim (`2.4 GHz` / `5 GHz`, 802.11ax).
- **Type-C / OTG / Power**: `qcom_pd_mapper` + `qcom_spmi_adc5*` + `xiaomi_mca` + `ucsi_glink` + `qcom_usb_vbus_regulator` (`PD_PPS` fast charging and USB host role switching).
- **Audio**: `snd_aloop` (`id=hamoax1e80100cr`) + `stub_ipc.c` (`libagmipcservice.so`, `libpalipcservice.so`, `libpaleventnotifier.so`).

## Architecture & Partition Layout

- **ESP (`/dev/block/sda35`, FAT32)**: `chromebookos/Image`, `chromebookos/sm8750-xiaomi-piano-desktop.dtb`, `chromebookos/initramfs.img`, and BLS entry `chromebookos.conf`.
- **Host Storage (`/dev/block/sda38`, ext4 -> `/mnt_linux/chromebookos/`)**:
  - `images/`: `system.img`, `vendor.img`, `product.img`, `system_ext.img` (`loop0..loop3`, read-only) and `metadata.img`, `userdata.img`, `persist.img`, `misc.img` (`loop4..loop7`, read-write).
  - `overlays/`: Per-partition `upper/` and `work/` directories mounted as `overlayfs` before `chroot /newroot /system/bin/init`.

## Shims & Scripts

| Component | Purpose |
|---|---|
| [`preinit.c`](preinit.c) | Static ARM64 `/init` mounting `devtmpfs`, loading 144 early modules, attaching `loop0..loop7`, mounting `overlayfs`, and `chroot`ing into Android `init`. |
| [`prepare_chromebookos.sh`](prepare_chromebookos.sh) | Slices `super` and system partitions from an official ChromebookOS recovery `.bin` and stages initial overlays. |
| [`update_overlays_and_initrd.sh`](update_overlays_and_initrd.sh) | Cross-compiles shims, generates `init.piano.rc`, VINTF/`build.prop` overrides, packs `overlays.tar`, and calls `rebuild_initrd.sh`. |
| [`rebuild_initrd.sh`](rebuild_initrd.sh) | Builds `preinit`, resolves `modules.dep` closure, and emits `initramfs.img` + `chromebookos.conf`. |
| [`deploy_adb.sh`](deploy_adb.sh) / [`deploy_adb.ps1`](deploy_adb.ps1) | Pushes `images/`, `overlays.tar`, kernel `Image`/DTB/`initramfs.img`, and BLS entry to device over ADB/TWRP. |
| [`netbpfload_piano.c`](netbpfload_piano.c) | Lightweight BPF loader shim setting `bpf.progs_loaded=1` for `netd`. |
| [`keymint_soft.c`](keymint_soft.c) | Software KeyMint AIDL shim wrapping `libkeymint_fake_latest.so`. |
| [`bootcontrol_soft.c`](bootcontrol_soft.c) | Software `IBootControl` AIDL shim reporting slot `_a` healthy/bootable. |
| [`stub_ipc.c`](stub_ipc.c) | Stubs `registerService()` / `registerPalNotifierService()` for `dras.core.audio`. |
| [`piano_7.4_rc6.config`](piano_7.4_rc6.config) | Kernel `7.4.0-rc6-ChromaOS` configuration (`CONFIG_LOCALVERSION="-ChromaOS"`, Rust Binder enabled). |

## Quick Build

```bash
# Via Project-ChromaOS/build orchestrator:
./compile.sh BOARD=xiaomi-piano TASK=chromebookos RECOVERY=/path/to/recovery.bin

# Or standalone inside chromebookos/:
bash prepare_chromebookos.sh /path/to/recovery.bin /tmp/chromebookos_out
bash update_overlays_and_initrd.sh
```

Environment overrides: `KVER`, `MODS_DIR`, `OUT`, `SYS_MOUNT`, `CC_ANDROID`, `DEVICE_DIR`, `FW_DIR`, `VULKAN_TURNIP`, `ADB_PUB`.

## Known Issues & Notes

- **Hot-plug `/dev/input/event*` race**: Because `preinit.c` mounts `devtmpfs` on `/dev`, newly hot-plugged USB HID nodes are briefly `0600 root:root` before `ueventd` updates permissions, which can cause Android `EventHub` to hit `Permission denied`. Patching `input_devnode()` in kernel `drivers/input/input.c` to `*mode = 0660` with `gid = 1004` (`AID_INPUT`) eliminates this race.
- **Bluetooth**: `com.google.android.bluetooth` currently aborts in `hci_backend_aidl.cc:43` (`initializationComplete`) and needs further HAL/firmware bring-up.
- **Mesa Turnip (`snapalloc`)**: With `vendor.gralloc.disable_ubwc=1`, Mesa's `u_gralloc_fallback.c` must return `DRM_FORMAT_MOD_LINEAR` instead of `DRM_FORMAT_MOD_INVALID` so `tu_image_init` avoids `TILE6_3` corruption.
