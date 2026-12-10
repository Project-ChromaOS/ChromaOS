# `generic-drm` Profile

Minimal fallback `gpu_profile` for initial hardware bring-up or non-Adreno DRM/KMS targets where device-specific Mesa / Panfrost / Panthor / VirGL libraries either come from the stock base image or live inside the device's own `rootfs-overlay/`.

Set in `device.yaml`:

```yaml
device:
  gpu_profile: generic-drm
```

During early bring-up before hardware 3D acceleration works, combine this with `--use-gl=angle --use-angle=swiftshader` in `chrome.add_flags` and add your board's display controller driver to `boot.early_modules` and `/dev/dri/renderD128` to `boot.drm_wait_paths`.
