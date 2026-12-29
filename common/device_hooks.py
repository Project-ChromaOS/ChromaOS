"""Resolve explicitly trusted device hooks without executing manifest text."""
import json
from pathlib import Path


def device_hooks(device: Path, config: dict, *, allow: bool) -> dict[str, Path]:
    hooks = config.get("hooks", {})
    if not isinstance(hooks, dict) or set(hooks) - {"initramfs", "rootfs", "verify"}:
        raise ValueError("hooks must map initramfs, rootfs or verify to device scripts")
    if hooks and not allow:
        raise ValueError("Review hooks in device.yaml before using --allow-device-hooks")
    root = device.resolve()
    scripts = {}
    for stage, name in hooks.items():
        if not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError(f"Invalid hooks.{stage} path")
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"Missing or external hooks.{stage} script")
        scripts[stage] = path
    return scripts


def load_manifest(path: Path) -> dict:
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
