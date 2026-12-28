#!/usr/bin/env python3
"""
Scaffold a new Project ChromaOS device_<vendor>/<codename> board tree.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

CHROMA_ROOT = Path(__file__).resolve().parent.parent


def _slug(value: str, field: str) -> str:
    val = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", val):
        raise ValueError(f"{field} ({val!r}) must match [a-z0-9][a-z0-9._-]*")
    return val


def create_device_skeleton(
    out_dir: Path,
    vendor: str,
    codename: str,
    soc: str,
    name: str = "",
    gpu_profile: str = "generic-drm",
    kver: str = "7.4.0-chroma",
    esp_subdir: str = "",
    overwrite: bool = False,
) -> Path:
    vendor = _slug(vendor, "vendor")
    codename = _slug(codename, "codename")
    soc = _slug(soc, "soc")
    gpu_profile = gpu_profile.strip()
    if gpu_profile and not (CHROMA_ROOT / "soc" / gpu_profile).is_dir():
        raise ValueError(f"Unknown gpu_profile {gpu_profile!r} (expected subdir under {CHROMA_ROOT / 'soc'})")

    manifest_path = out_dir / "device.yaml"
    if manifest_path.exists() and not overwrite:
        raise FileExistsError(f"{manifest_path} already exists (pass --force to overwrite)")

    for rel in (
        "boot",
        "kernel",
        "firmware",
        "rootfs-overlay/etc/init",
        "rootfs-overlay/usr/share/alsa/ucm2",
        "state-overlay",
    ):
        d = out_dir / rel
        d.mkdir(parents=True, exist_ok=True)
        (d / ".gitkeep").write_text("", encoding="utf-8")

    display_name = name.strip() or f"{vendor.title()} {codename}"
    subdir = (esp_subdir or f"chroma-{codename}").strip("/")
    cfg = {
        "os_label": "FydeOS",
        "device": {
            "vendor": vendor,
            "codename": codename,
            "name": display_name,
            "soc": soc,
            "gpu_profile": gpu_profile,
        },
        "boot": {
            "uefi": "boot/uefi.img",
            "kernel": "kernel/Image",
            "dtb": f"kernel/{soc}-{vendor}-{codename}.dtb",
            "esp_subdir": subdir,
            "image_relpath": f"/{subdir}/fydeos.img",
            "partlabel": "win_data",
            "rootpart": 3,
            "timeout": 3,
            "cmdline": ["cpuidle.governor=teo"],
            "early_modules": [],
            "drm_wait_paths": ["/dev/dri/renderD128"],
        },
        "kernel": {
            "repo": "Project-ChromaOS/linux-chromaos",
            "version": kver,
            "modules": "kernel/modules.tar.zst",
            "firmware": "firmware/firmware.tar.zst",
            "prune_old_modules": True,
        },
        "features": {
            "crostini_bridge": True,
        },
        "android": {
            "dri_devices": [
                [226, 0, "/dev/dri/card0"],
                [226, 1, "/dev/dri/card1"],
            ],
        },
        "chrome": {
            "remove_flags": [
                "--disable-features=FallbackToSWIfGLES3NotSupported",
                "--remote-debugging-port=9229",
            ],
            "add_flags": [
                "--ignore-gpu-blocklist",
                "--enable-gpu-rasterization",
            ],
        },
        "overlays": {
            "rootfs": "rootfs-overlay",
            "state": "state-overlay",
        },
    }

    try:
        import yaml  # type: ignore

        manifest_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    except ImportError:
        manifest_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        (out_dir / "device.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    (out_dir / ".gitignore").write_text(".DS_Store\n*.tmp\n*.bak\ndist/\n", encoding="utf-8")
    (out_dir / "README.md").write_text(
        f"# device_{vendor} / {codename}\n\n"
        f"Device enablement package for **{display_name} (`{codename}` / `{soc}`)** "
        "under [Project ChromaOS](https://github.com/Project-ChromaOS/ChromaOS).\n\n"
        "## Build\n\n"
        "```bash\n"
        f"python3 tools/validate-device.py --device ../device_{vendor}/{codename} --strict-files\n"
        "sudo python3 tools/chroma-build.py \\\n"
        "  --vmware /path/to/chromiumos.vmdk \\\n"
        f"  --device ../device_{vendor}/{codename} \\\n"
        "  --mode loopback --size-gb 20 --gzip \\\n"
        f"  --out ./dist/{vendor}-{codename}\n"
        "```\n",
        encoding="utf-8",
    )

    flash_sh = out_dir / "flash.sh"
    flash_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'SLOT="${1:-a}"\n'
        'if [[ -f "$SCRIPT_DIR/boot/dtbo_a.img" ]]; then fastboot flash "dtbo_${SLOT}" "$SCRIPT_DIR/boot/dtbo_a.img"; fi\n'
        'fastboot flash "uefi_${SLOT}" "$SCRIPT_DIR/boot/uefi.img"\n',
        encoding="utf-8",
    )
    flash_sh.chmod(0o755)
    return out_dir


def main() -> int:
    ap = argparse.ArgumentParser(description="Scaffold a new Project ChromaOS device repository")
    ap.add_argument("--vendor", required=True, help="Device vendor slug (e.g. xiaomi, oneplus)")
    ap.add_argument("--codename", required=True, help="Board/device codename (e.g. piano, kebab)")
    ap.add_argument("--soc", required=True, help="SoC family identifier (e.g. sm8750, sm8550, rk3588)")
    ap.add_argument("--name", default="", help="Human-readable device model name")
    ap.add_argument("--gpu-profile", default="generic-drm", help="SoC GPU profile under ChromaOS/soc/")
    ap.add_argument("--kver", default="7.4.0-chroma", help="Expected kernel version under /lib/modules")
    ap.add_argument("--esp-subdir", default="", help="ESP & host image subdirectory name")
    ap.add_argument("--out", type=Path, help="Output directory (default: ../device_<vendor>/<codename>)")
    ap.add_argument("--force", action="store_true", help="Overwrite existing device.yaml")
    args = ap.parse_args()

    out = args.out or (CHROMA_ROOT.parent / f"device_{args.vendor.strip().lower()}" / args.codename.strip().lower())
    try:
        created = create_device_skeleton(
            out_dir=out.resolve(),
            vendor=args.vendor,
            codename=args.codename,
            soc=args.soc,
            name=args.name,
            gpu_profile=args.gpu_profile,
            kver=args.kver,
            esp_subdir=args.esp_subdir,
            overwrite=args.force,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(f"[PASS] Scaffolded device repo at {created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
