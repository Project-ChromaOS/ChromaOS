# SoC GPU Profiles (`soc/`)

`ChromaOS` separates **SoC-wide GPU userland overlays** from device repositories so multiple devices sharing the same GPU family reuse a single tested Mesa / Vulkan / `minigbm` stack.

Set `device.gpu_profile` in `device.yaml` to one of the profiles below, or omit it to use the VMware base image's built-in stack.

| Profile | Target Hardware | Included Userland | Status |
|---|---|---|---|
| `qcom-adreno` | Qualcomm Snapdragon (Adreno 6xx / 7xx / 8xx) | Freedreno + Turnip Vulkan (`vulkan.freedreno.so`) + `msm` `minigbm` | Maintained (`sm8750` reference) |
| `generic-drm` | Generic KMS/DRM (ARM Mali Panfrost/Panthor, llvmpipe, virtual/bring-up) | Minimal base profile (relies on VMware image stock Mesa/minigbm or `device-*/rootfs-overlay`) | Template / Fallback |

## Adding a New SoC Profile

Create `soc/<profile-name>/rootfs/...` mirroring target `ROOT-A` paths:
- `usr/lib64/dri/` (`*_dri.so`)
- `usr/lib64/libgbm.so*` / `usr/lib64/gbm/`
- `usr/lib64/libvulkan_*.so` & `usr/share/vulkan/icd.d/*.json`
- `etc/udev/rules.d/` (if non-standard render/card permissions are needed)
