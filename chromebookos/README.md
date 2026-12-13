# ChromebookOS (Android 17 Desktop) Bare-Metal Support

Experimental bare-metal bring-up layer for running **ChromebookOS / Android 17 Desktop** (`arsp-26Q3-desktop-release`, tested with Dell XPS Googlebook `mica` `17.CL3B.260622.301.R2` ARM64 recovery image) on **Xiaomi Pad 8 Pro (`piano` / `sm8750`)** via **UEFI-ChromaOS** without modifying HyperOS (`sda33`, `sda34`), `boot_a`, `uefi_a`, or `dtbo_a`.

## Verified Bring-Up Status (`piano` / `sm8750`, Kernel `7.4.0-rc6-chromaos`)
- **Display**: Native `3200x2136` via `msm` DRM + Mesa Turnip (`vulkan.adreno.so` with `TU_DEBUG=noubwc` and `u_gralloc_fallback.c` `DRM_FORMAT_MOD_LINEAR` fallback for `snapalloc`).
- **System & Stability**: `CONFIG_RUST=y` + `CONFIG_ANDROID_BINDER_IPC_RUST=y`, `system_server` + `NexusLauncherActivity` desktop UI, VINTF `IWeaver` stub, `post-fs-data` keystore/spblob reset for `keymint_soft`, and `tmpfs` mounts on `/mnt/user`, `/mnt/pass_through`, and `/mnt/runtime` for `vold` `emulated` storage.
- **Touch & USB Input**: `NT36532` THP (`piano_touchd` in `class core`), `pmic_pwrkey` / `pmic_resin` (`qcom_pon`), and USB OTG HID (`USB Optical Mouse`).
- **Wi-Fi 7 (`WCN7860`)**: `ath12k_wifi7` + `qrtr_mhi` + `/dev/wlan` shim (`2.4 GHz` / `5 GHz`, 11ax).
- **Type-C / OTG / Power**: `qcom_pd_mapper` + `qcom_spmi_adc5*` + `xiaomi_mca` + `ucsi_glink` + `qcom_usb_vbus_regulator`.
- **Audio**: `snd_aloop` (`id=hamoax1e80100cr`) + `stub_ipc.c` (`libagmipcservice.so`, `libpalipcservice.so`, `libpaleventnotifier.so`).

## Layout
- `prepare_chromebookos.sh` — Extracts/prepares `super` (`system`, `vendor`, `product`, `system_ext`) and partition images from a ChromebookOS recovery `.bin`.
- `preinit.c` — Static ARM64 `/init` that mounts `devtmpfs`, loads early kernel modules (`144` modules), sets up loopback/overlayfs mounts, and `chroot`s into Android `/system/bin/init`.
- `update_overlays_and_initrd.sh` — Compiles shims (`netbpfload_piano.c`, `keymint_soft.c`, `bootcontrol_soft.c`, `stub_ipc.c`), builds `init.piano.rc` + VINTF/prop overlays, packs `overlays.tar`, and invokes `rebuild_initrd.sh`.
- `rebuild_initrd.sh` — Builds `preinit`, packages `modules.dep` + kernel modules, and produces `initramfs.img` + `chromebookos.conf`.
- `piano_7.4_rc6.config` — Kernel `7.4.0-rc6-chromaos` configuration.
- `deploy_adb.ps1` — Helper script for staging/deploying boot & overlay artifacts.
