# `qcom-adreno` SoC GPU Profile

Shared Mesa / Freedreno / Turnip / `minigbm` userland profile for Qualcomm Snapdragon Adreno GPUs running open-source mainline `drm/msm` (`device.gpu_profile: qcom-adreno`).

## Layout

- `rootfs/usr/lib64/`:
  - `libgallium_dri.so`, `libgallium-26.3.1.so`, `dri/{msm,freedreno,swrast,kms_swrast,virgl,virtio_gpu,svga}_dri.so`
  - `libEGL.so.1.0.0`, `libGLESv2.so.2.0.0`, `libglapi.so`
  - `libminigbm.so.1.0.0` (with `msm` KMS/DRM support)
  - `libvulkan_freedreno.so`, `libvulkan.so*`, `freedreno_host.json`, and `usr/share/vulkan/icd.d/` (Turnip Vulkan)
- `state/unencrypted/android/vendor_up/lib64/`:
  - ARC++ / Android GPU userland libraries staged onto `STATE`
