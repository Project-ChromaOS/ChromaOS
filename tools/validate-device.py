#!/usr/bin/env python3
"""
Validate a Project ChromaOS device repository (device.yaml schema & references).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

CHROMA_ROOT = Path(__file__).resolve().parent.parent


def load_yaml_or_json(path: Path) -> dict:
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except ImportError:
        json_alt = path.with_suffix(".json")
        if json_alt.is_file():
            data = json.loads(json_alt.read_text(encoding="utf-8"))
        else:
            raise RuntimeError("PyYAML is required to parse device.yaml (pip install pyyaml)")
    if not isinstance(data, dict):
        raise ValueError("device.yaml root must be a YAML mapping")
    return data


def validate_device_dir(device_dir: Path, strict_files: bool = False) -> list[str]:
    """Return a list of validation errors (empty list means valid)."""
    errors: list[str] = []
    manifest = device_dir / "device.yaml"
    if not manifest.is_file():
        return [f"Missing device.yaml in {device_dir}"]

    try:
        cfg = load_yaml_or_json(manifest)
    except Exception as exc:
        return [f"Failed to parse {manifest}: {exc}"]

    device = cfg.get("device")
    if not isinstance(device, dict):
        errors.append("Missing required 'device' mapping")
        device = {}
    for key in ("vendor", "codename", "soc"):
        val = device.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"device.{key} must be a non-empty string")
        elif not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", val):
            errors.append(f"device.{key} ({val!r}) contains invalid characters")

    overlays = cfg.get("overlays", {})
    if not isinstance(overlays, dict) or not isinstance(overlays.get("soc_state", True), bool):
        errors.append("overlays.soc_state must be boolean")

    gpu_profile = device.get("gpu_profile")
    if gpu_profile is not None:
        if not isinstance(gpu_profile, str) or not gpu_profile.strip():
            errors.append("device.gpu_profile must be a non-empty string when set")
        elif not (CHROMA_ROOT / "soc" / gpu_profile).is_dir():
            errors.append(f"Unknown device.gpu_profile {gpu_profile!r} (not found under {CHROMA_ROOT / 'soc'})")

    boot = cfg.get("boot")
    if not isinstance(boot, dict):
        errors.append("Missing required 'boot' mapping")
        boot = {}
    for key in ("kernel", "dtb", "esp_subdir"):
        val = boot.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"boot.{key} must be a non-empty string")

    for list_key in ("cmdline", "early_modules", "drm_wait_paths"):
        val = boot.get(list_key)
        if val is not None and (not isinstance(val, list) or not all(isinstance(x, str) for x in val)):
            errors.append(f"boot.{list_key} must be a list of strings")

    timeout = boot.get("timeout")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 0):
        errors.append("boot.timeout must be a non-negative integer")

    bootmgr = boot.get("bootmgr")
    if bootmgr is not None and bootmgr not in ("systemd-boot", "external"):
        errors.append("boot.bootmgr must be 'systemd-boot' or 'external'")

    uefi_repo = boot.get("uefi_repo")
    if uefi_repo is not None and (not isinstance(uefi_repo, str) or not uefi_repo.strip()):
        errors.append("boot.uefi_repo must be a non-empty string when set")

    kernel = cfg.get("kernel")
    if not isinstance(kernel, dict):
        errors.append("Missing required 'kernel' mapping")
        kernel = {}
    kver = kernel.get("version")
    if not isinstance(kver, str) or not kver.strip():
        errors.append("kernel.version must be a non-empty string")

    fw_sets = kernel.get("firmware_sets")
    if fw_sets is not None and (not isinstance(fw_sets, list) or not all(isinstance(x, str) and x.strip() for x in fw_sets)):
        errors.append("kernel.firmware_sets must be a list of non-empty strings")

    android = cfg.get("android")
    if isinstance(android, dict) and "dri_devices" in android:
        dri = android["dri_devices"]
        if not isinstance(dri, list):
            errors.append("android.dri_devices must be a list")
        else:
            for idx, entry in enumerate(dri):
                if (
                    not isinstance(entry, list)
                    or len(entry) != 3
                    or not isinstance(entry[0], int)
                    or not isinstance(entry[1], int)
                    or not isinstance(entry[2], str)
                ):
                    errors.append(f"android.dri_devices[{idx}] must be [major, minor, path]")

    if strict_files:
        for rel in (boot.get("kernel"), boot.get("dtb"), boot.get("uefi"), boot.get("dtbo"), kernel.get("modules"), kernel.get("firmware")):
            if rel and not (device_dir / str(rel)).exists():
                errors.append(f"Referenced asset does not exist: {rel}")
        fw_repo = CHROMA_ROOT.parent / "firmware"
        if fw_sets and fw_repo.is_dir():
            for rel_set in fw_sets:
                if not (fw_repo / str(rel_set)).is_dir():
                    errors.append(f"Referenced firmware_set not found under {fw_repo}: {rel_set}")

    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a Project ChromaOS device repository")
    ap.add_argument("--device", required=True, type=Path, help="Path to device_<vendor>/<codename>")
    ap.add_argument(
        "--strict-files",
        action="store_true",
        help="Require referenced binary assets (Image, dtb, uefi, modules, firmware) to exist on disk",
    )
    args = ap.parse_args()

    errors = validate_device_dir(args.device.resolve(), strict_files=args.strict_files)
    if errors:
        for err in errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        return 1

    print(f"[PASS] {args.device.resolve()} device.yaml validated" + (" (strict files)" if args.strict_files else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
