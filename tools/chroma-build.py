#!/usr/bin/env python3
"""
Project ChromaOS Universal Bare-Metal Image Builder

Converts an official FydeOS for VMware (ARM64) image (.vmdk / .ova / .raw)
into a portable, flashable bare-metal target package driven by a device's
declarative `device.yaml` manifest.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

CHROMA_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CHROMA_ROOT))

from common.device_hooks import device_hooks, load_manifest as load_yaml
from common.patchers import (
    configure_tlsdated_clock,
    patch_android_config,
    patch_chrome_flags,
    patch_chromeos_startup,
    patch_cras_init,
    patch_dlcservice,
    patch_libbrillo_storage,
    patch_udev_and_ui_pre_start,
)


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=check)


def copy_tree(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    for root, dirs, files in os.walk(src, followlinks=False):
        rel = Path(root).relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for d in dirs:
            s_dir = Path(root) / d
            t_dir = target_dir / d
            if s_dir.is_symlink():
                if t_dir.exists() or t_dir.is_symlink():
                    t_dir.unlink()
                os.symlink(os.readlink(s_dir), t_dir)
        for f in files:
            s_file = Path(root) / f
            t_file = target_dir / f
            if t_file.exists() or t_file.is_symlink():
                t_file.unlink()
            if s_file.is_symlink():
                os.symlink(os.readlink(s_file), t_file)
            else:
                shutil.copy2(s_file, t_file)


def install_mapped_linux(rootfs: Path, repo: Path, seed: Path) -> None:
    digest = seed.with_name(seed.name + ".sha256").read_text().split()[0]
    with seed.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("Linux seed checksum mismatch")
    lib = rootfs / "usr/lib/cros-container"
    lib.mkdir(parents=True, exist_ok=True)
    for filename in ("cros_containerd.py", "container_mgr.py", "desktop.py", "mapped.py", "files.py", "launch.sh", "pb.py"):
        shutil.copyfile(repo / "lib/cros-container" / filename, lib / filename)
    (lib / "guest").mkdir(exist_ok=True)
    for filename in ("xwayland-run", "session.py"):
        shutil.copyfile(repo / "guest" / filename, lib / "guest" / filename)
    sftp = lib / "guest/sftp-server"
    with sftp.open("wb") as target:
        subprocess.run(["tar", "--zstd", "-xOf", seed, "./usr/lib/openssh/sftp-server"], stdout=target, check=True)
    sftp.chmod(0o755)
    shutil.copyfile(seed, lib / "debian13-arm64.tar.zst")
    (lib / "mapped.conf").write_text(digest + "\n")
    for filename, dest in (("cros-container-bootstrap", "cros-container-bootstrap"), ("vsh.py", "vsh")):
        binary = rootfs / "usr/bin" / dest
        binary.unlink(missing_ok=True)
        shutil.copyfile(repo / "bin" / filename, binary)
        binary.chmod(0o755)
    jobs = rootfs / "etc/init"
    shutil.copyfile(repo / "mapped/cros-container.conf", jobs / "cros-container.conf")
    for name in ("vm_concierge", "vm_concierge_nodefer", "vm_cicerone", "seneschal"):
        if (jobs / (name + ".conf")).is_file():
            (jobs / (name + ".override")).write_text("manual\n")
    print("  Debian 13 native bridge, verified offline seed:", digest)


def extract_archive(archive: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    name = archive.name
    if name.endswith(".tar.zst") or name.endswith(".tzst"):
        run(["tar", "--zstd", "-xf", str(archive), "-C", str(dst)])
    elif name.endswith(".tar.gz") or name.endswith(".tgz"):
        run(["tar", "-xzf", str(archive), "-C", str(dst)])
    elif name.endswith(".tar.xz"):
        run(["tar", "-xJf", str(archive), "-C", str(dst)])
    elif name.endswith(".tar"):
        run(["tar", "-xf", str(archive), "-C", str(dst)])
    else:
        raise ValueError(f"Unsupported archive format: {archive}")


def stage_firmware_sets(fw_sets: list[str], fw_repo: Path, dst_dir: Path) -> int:
    """Copy declared shared firmware set directories into dst_dir (/lib/firmware)."""
    fw_root = fw_repo.resolve()
    if not fw_root.is_dir():
        raise RuntimeError(f"Firmware repository not found at {fw_repo}")
    for rel_set in fw_sets:
        set_src = (fw_root / rel_set).resolve()
        if not set_src.is_dir() or fw_root not in set_src.parents:
            raise RuntimeError(f"Firmware set {rel_set!r} not found under {fw_repo}")
        copy_tree(set_src, dst_dir)
    return len(fw_sets)


def parse_gpt(raw_path: Path) -> dict[str, dict]:
    with raw_path.open("rb") as f:
        f.seek(512)
        hdr = f.read(512)
        if hdr[:8] != b"EFI PART":
            raise RuntimeError(f"Invalid GPT signature in {raw_path}")
        part_lba, num_parts, part_sz = struct.unpack("<QII", hdr[72:88])
        f.seek(part_lba * 512)
        tbl = f.read(num_parts * part_sz)

    parts = {}
    for i in range(num_parts):
        ent = tbl[i * part_sz : (i + 1) * part_sz]
        if ent[:16] == b"\x00" * 16:
            continue
        first_lba, last_lba = struct.unpack("<QQ", ent[32:48])
        name = ent[56:128].decode("utf-16le", "ignore").rstrip("\x00")
        parts[name] = {
            "index": i + 1,
            "entry_idx": i,
            "first_lba": first_lba,
            "last_lba": last_lba,
            "offset": first_lba * 512,
            "size": (last_lba - first_lba + 1) * 512,
        }
    return parts


def resize_gpt_and_state(raw_path: Path, size_gb: int) -> dict[str, dict]:
    """
    Truncate/extend raw ChromiumOS/FydeOS GPT image to `size_gb` GiB, relocate
    backup GPT header + entries to the new end of image, and expand `STATE` (p1)
    to fill all remaining space up to LBA (total_sectors - 34).
    """
    target_bytes = size_gb * (1024**3)
    total_sectors = target_bytes // 512

    parts = parse_gpt(raw_path)
    if "STATE" not in parts:
        raise RuntimeError("GPT does not contain a STATE partition")
    state_ent = parts["STATE"]
    new_state_last = total_sectors - 34
    if new_state_last <= state_ent["first_lba"]:
        raise RuntimeError(f"Target size {size_gb} GiB is too small for STATE partition")

    # Ensure no other partition sits past new_state_last
    for name, info in parts.items():
        if name != "STATE" and info["last_lba"] >= new_state_last:
            raise RuntimeError(f"Partition {name} overlaps target disk size {size_gb} GiB")

    with raw_path.open("r+b") as f:
        # The FydeOS guest image has a single protective MBR entry. Its
        # sector count must follow the resized GPT. Leave hybrid MBRs alone.
        mbr = f.read(512)
        if (mbr[510:512] == b"\x55\xaa" and mbr[450] == 0xee and
                not any(mbr[466:510:16]) and struct.unpack_from("<I", mbr, 454)[0] == 1):
            f.seek(458)
            f.write(struct.pack("<I", min(total_sectors - 1, 0xffffffff)))
        f.seek(512)
        hdr = bytearray(f.read(512))
        hdr_sz = struct.unpack("<I", hdr[12:16])[0]
        part_lba, num_parts, part_sz = struct.unpack("<QII", hdr[72:88])
        f.seek(part_lba * 512)
        tbl = bytearray(f.read(num_parts * part_sz))

        # Update STATE partition last_lba
        idx = state_ent["entry_idx"]
        struct.pack_into("<Q", tbl, idx * part_sz + 40, new_state_last)

        # Compute new partition array CRC32
        tbl_crc = zlib.crc32(tbl) & 0xFFFFFFFF
        struct.pack_into("<I", hdr, 88, tbl_crc)

        # Update Primary GPT header fields (MyLBA=1, AltLBA=total-1, LastUsable=total-34)
        struct.pack_into("<QQQQ", hdr, 24, 1, total_sectors - 1, 34, total_sectors - 34)
        struct.pack_into("<I", hdr, 16, 0)
        prim_crc = zlib.crc32(hdr[:hdr_sz]) & 0xFFFFFFFF
        struct.pack_into("<I", hdr, 16, prim_crc)

        # Truncate / extend image file sparsely
        f.truncate(target_bytes)

        # Write Primary GPT table & header
        f.seek(part_lba * 512)
        f.write(tbl)
        f.seek(512)
        f.write(hdr)

        # Build & write Backup GPT table & header at end of image
        tbl_sectors = (len(tbl) + 511) // 512
        backup_tbl_lba = total_sectors - 1 - tbl_sectors
        bak_hdr = bytearray(hdr)
        struct.pack_into("<QQ", bak_hdr, 24, total_sectors - 1, 1)
        struct.pack_into("<Q", bak_hdr, 72, backup_tbl_lba)
        struct.pack_into("<I", bak_hdr, 16, 0)
        bak_crc = zlib.crc32(bak_hdr[:hdr_sz]) & 0xFFFFFFFF
        struct.pack_into("<I", bak_hdr, 16, bak_crc)

        f.seek(backup_tbl_lba * 512)
        f.write(tbl)
        f.seek((total_sectors - 1) * 512)
        f.write(bak_hdr)

    return parse_gpt(raw_path)


def convert_input_to_raw(src: Path, raw_dst: Path, work_dir: Path) -> None:
    low = src.name.lower()
    if low.endswith(".ova"):
        ova_dir = work_dir / "ova"
        ova_dir.mkdir(parents=True, exist_ok=True)
        run(["tar", "-xf", str(src), "-C", str(ova_dir)])
        vmdks = sorted(ova_dir.rglob("*.vmdk"))
        if not vmdks:
            raise RuntimeError(f"No .vmdk found inside {src}")
        src = vmdks[0]
        low = src.name.lower()

    if low.endswith(".vmdk"):
        run(["qemu-img", "convert", "-f", "vmdk", "-O", "raw", str(src), str(raw_dst)])
    elif low.endswith(".img.gz") or low.endswith(".raw.gz"):
        print(f"+ gzip -dc {src} > {raw_dst}", flush=True)
        with gzip.open(src, "rb") as fin, raw_dst.open("wb") as fout:
            shutil.copyfileobj(fin, fout, length=4 * 1024 * 1024)
    elif low.endswith(".raw") or low.endswith(".img"):
        print(f"+ cp --sparse=always {src} {raw_dst}", flush=True)
        run(["cp", "--sparse=always", str(src), str(raw_dst)])
    else:
        raise ValueError(f"Unsupported input image format: {src}")


class LoopMount:
    def __init__(self, image: Path, offset: int, sizelimit: int, mnt_dir: Path, fstype: str | None = None):
        self.image = image
        self.offset = offset
        self.sizelimit = sizelimit
        self.mnt_dir = mnt_dir
        self.fstype = fstype
        self.loop_dev: str | None = None

    def __enter__(self) -> Path:
        self.mnt_dir.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [
                "losetup",
                "-f",
                "--show",
                "-o",
                str(self.offset),
                "--sizelimit",
                str(self.sizelimit),
                str(self.image),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.loop_dev = res.stdout.strip()
        cmd = ["mount", "-o", "rw"]
        if self.fstype:
            cmd += ["-t", self.fstype]
        cmd += [self.loop_dev, str(self.mnt_dir)]
        run(cmd)
        return self.mnt_dir

    def __exit__(self, exc_type, exc, tb) -> None:
        subprocess.run(["sync"], check=False)
        subprocess.run(["umount", str(self.mnt_dir)], check=False)
        if self.loop_dev:
            subprocess.run(["losetup", "-d", self.loop_dev], check=False)


def expand_state_ext4(raw_path: Path, state_info: dict) -> None:
    res = subprocess.run(
        [
            "losetup",
            "-f",
            "--show",
            "-o",
            str(state_info["offset"]),
            "--sizelimit",
            str(state_info["size"]),
            str(raw_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    ldev = res.stdout.strip()
    try:
        # e2fsck returns 0 or 1 (errors corrected)
        r = run(["e2fsck", "-fy", ldev], check=False)
        if r.returncode not in (0, 1):
            raise RuntimeError(f"e2fsck -fy failed on {ldev} with code {r.returncode}")
        run(["resize2fs", ldev])
    finally:
        subprocess.run(["losetup", "-d", ldev], check=False)


def build_esp_tree(
    esp_dir: Path,
    device_dir: Path,
    cfg: dict,
    initrd_path: Path,
    mode: str,
) -> None:
    dev = cfg["device"]
    boot = cfg["boot"]
    codename = dev["codename"]
    title = dev.get("name", codename)
    esp_sub = boot.get("esp_subdir", "chroma")
    img_rel = boot.get("image_relpath", "/fydeos/fydeos.img")

    bootmgr = str(boot.get("bootmgr", "systemd-boot")).strip().lower()
    use_builtin_bootmgr = (mode == "raw") or (bootmgr != "external")

    loader_dir = esp_dir / "loader"
    entries_dir = loader_dir / "entries"
    payload_dir = esp_dir / esp_sub
    entries_dir.mkdir(parents=True, exist_ok=True)
    payload_dir.mkdir(parents=True, exist_ok=True)

    entry_id = f"chroma-{codename}"
    if use_builtin_bootmgr:
        copy_tree(CHROMA_ROOT / "esp-base/EFI", esp_dir / "EFI")
        (loader_dir / "loader.conf").write_text(
            f"default {entry_id}\ntimeout {boot.get('timeout', 3)}\n",
            encoding="utf-8",
        )

    kernel_src = device_dir / boot["kernel"]
    dtb_src = device_dir / boot["dtb"]
    shutil.copy2(kernel_src, payload_dir / "Image")
    shutil.copy2(dtb_src, payload_dir / dtb_src.name)
    shutil.copy2(initrd_path, payload_dir / initrd_path.name)

    # audit=0 permanently disables the audit socket. Omitting the option
    # lets auditd enable it after boot without queueing early boot events.
    audit = boot.get("audit", False)
    base_opts = [
        "acpi=off",
        *([] if audit == "userspace" else ["audit=1" if audit else "audit=0"]),
        "loop.max_part=15",
        "console=tty0",
        "loglevel=4",
        "init=/init",
        "rootwait",
        "ro",
        "noresume",
        "chromiumos.allow_overlayfs",
        "cros_efi",
        "cros_debug",
        "enforcing=0",
    ]
    extra_opts = list(boot.get("cmdline", []))
    opts = base_opts + [o for o in extra_opts if o not in base_opts]

    if mode == "raw":
        opts.append("chroma.rootdev=PARTLABEL=ROOT-A")
    else:
        if boot.get("partlabel"):
            opts.append(f"chroma.partlabel={boot['partlabel']}")
        opts.append(f"chroma.img={img_rel}")
        opts.append(f"chroma.rootpart={boot.get('rootpart', 3)}")

    bls_lines = [
        f"title {title} ({cfg.get('os_label', 'ChromaOS / FydeOS')})",
        f"version {cfg['kernel']['version']}",
        "architecture aa64",
        f"linux /{esp_sub}/Image",
        f"initrd /{esp_sub}/{initrd_path.name}",
        f"devicetree /{esp_sub}/{dtb_src.name}",
        "options " + " ".join(opts),
        "",
    ]
    (entries_dir / f"{entry_id}.conf").write_text("\n".join(bls_lines), encoding="utf-8")


def write_sha256sums(out_dir: Path) -> None:
    lines = []
    for p in sorted(out_dir.rglob("*")):
        if not p.is_file() or p.name == "SHA256SUMS.txt":
            continue
        h = hashlib.sha256()
        with p.open("rb") as f:
            while chunk := f.read(4 * 1024 * 1024):
                h.update(chunk)
        rel = p.relative_to(out_dir).as_posix()
        lines.append(f"{h.hexdigest()}  {rel}")
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build a portable Project ChromaOS flashable release.")
    ap.add_argument("--vmware", "--fydeos", required=True, type=Path, help="FydeOS ARM64 base (.vmdk, .ova, .raw or .img)")
    ap.add_argument("--device", required=True, type=Path, help="Path to device_<vendor>/<codename> directory")
    ap.add_argument("--out", required=True, type=Path, help="Output release directory")
    ap.add_argument("--mode", choices=["loopback", "raw", "both"], default="loopback")
    ap.add_argument("--size-gb", type=int, default=20, help="Target disk size in GiB (default: 20)")
    ap.add_argument("--linux-rootfs", type=Path, help="Optional Debian 13 ARM64 rootfs tarball/dir to pre-bake into STATE/debian13/rootfs")
    ap.add_argument("--cros-container", type=Path, help="Optional path to standalone cros-container repo")
    ap.add_argument("--firmware-repo", type=Path, help="Optional path to shared Project-ChromaOS/firmware repo")
    ap.add_argument("--gzip", action="store_true", help="Compress output .img to .img.gz")
    ap.add_argument("--keep-work", action="store_true", help="Keep temporary working directory")
    ap.add_argument("--allow-device-hooks", action="store_true",
                    help="Run reviewed build scripts declared in device.yaml")
    args = ap.parse_args()

    device_dir = args.device.resolve()
    cfg = load_yaml(device_dir / "device.yaml")
    hooks = device_hooks(device_dir, cfg, allow=args.allow_device_hooks)
    linux_seed = cfg.get("features", {}).get("linux_seed")
    if linux_seed and (args.linux_rootfs or not cfg["features"].get("crostini_bridge")):
        ap.error("linux_seed requires crostini_bridge without --linux-rootfs")
    codename = cfg["device"]["codename"]
    kver = cfg["kernel"]["version"]

    work_dir = Path(tempfile.mkdtemp(prefix=f"chroma-{codename}-"))
    try:
        print(f"=== [1/6] Building universal initramfs ===")
        initrd_path = work_dir / "initrd-chroma.img"
        initrd_cmd = ["bash", str(CHROMA_ROOT / "initramfs/build_initrd.sh"), str(initrd_path)]
        if "initramfs" in hooks:
            initrd_cmd.append(str(hooks["initramfs"]))
        run(initrd_cmd)

        print(f"=== [2/6] Converting & resizing FydeOS base ({args.size_gb} GiB) ===")
        raw_img = work_dir / "chroma.raw"
        convert_input_to_raw(args.vmware.resolve(), raw_img, work_dir)
        parts = resize_gpt_and_state(raw_img, args.size_gb)
        expand_state_ext4(raw_img, parts["STATE"])

        print(f"=== [3/6] Patching ROOT-A ({kver}) ===")
        root_p = parts["ROOT-A"]
        with LoopMount(raw_img, root_p["offset"], root_p["size"], work_dir / "mnt_root") as rootfs:
            # 3a. Optional prune of VMware modules
            if cfg["kernel"].get("prune_old_modules", True):
                mod_root = rootfs / "lib/modules"
                if mod_root.is_dir():
                    for child in list(mod_root.iterdir()):
                        if child.name != kver:
                            shutil.rmtree(child, ignore_errors=True)

            # 3b. Install device kernel modules & firmware
            mods_spec = cfg["kernel"].get("modules")
            if mods_spec:
                mods_src = device_dir / mods_spec
                if mods_src.is_dir():
                    copy_tree(mods_src, rootfs / "lib/modules")
                else:
                    extract_archive(mods_src, rootfs / "lib/modules")

            fw_sets = cfg["kernel"].get("firmware_sets") or []
            fw_repo = args.firmware_repo.resolve() if args.firmware_repo else (CHROMA_ROOT.parent / "firmware")
            if fw_sets:
                if not fw_repo.is_dir() and cfg["kernel"].get("firmware"):
                    pass
                else:
                    staged = stage_firmware_sets(fw_sets, fw_repo, rootfs / "lib/firmware")
                    print(f"  staged {staged} firmware set(s) from {fw_repo}")

            fw_spec = cfg["kernel"].get("firmware")
            if fw_spec and (device_dir / fw_spec).exists():
                fw_src = device_dir / fw_spec
                if fw_src.is_dir():
                    copy_tree(fw_src, rootfs / "lib/firmware")
                else:
                    extract_archive(fw_src, rootfs / "lib/firmware")

            # 3c. Universal bare-metal rootfs overlay & optional Crostini bridge
            copy_tree(CHROMA_ROOT / "common/rootfs", rootfs)
            cc_repo = args.cros_container.resolve() if args.cros_container else (CHROMA_ROOT.parent / "cros-container")
            cc_fallback = CHROMA_ROOT / "common/cros-container"
            if cfg.get("features", {}).get("crostini_bridge", True):
                if linux_seed and not (cc_repo / "mapped/cros-container.conf").is_file():
                    raise ValueError("Missing native cros-container implementation")
                if (cc_repo / "upstart").is_dir():
                    copy_tree(cc_repo / "upstart", rootfs / "etc/init")
                    copy_tree(cc_repo / "dbus", rootfs / "etc/dbus-1/system.d")
                    copy_tree(cc_repo / "dlc", rootfs / "opt/google/dlc")
                    if linux_seed:
                        install_mapped_linux(rootfs, cc_repo, (device_dir / linux_seed).resolve())
                    elif (cc_repo / "bin/vsh").is_file():
                        (rootfs / "usr/bin").mkdir(parents=True, exist_ok=True)
                        shutil.copy2(cc_repo / "bin/vsh", rootfs / "usr/bin/vsh")
                        (rootfs / "usr/bin/vsh").chmod(0o4755)
                else:
                    for sub in ["etc", "opt", "usr"]:
                        copy_tree(cc_fallback / sub, rootfs / sub)
                print("  dlcservice:", patch_dlcservice(rootfs))

            # 3d. SoC GPU layer
            gpu_profile = cfg["device"].get("gpu_profile")
            if gpu_profile:
                soc_rootfs = CHROMA_ROOT / "soc" / gpu_profile / "rootfs"
                copy_tree(soc_rootfs, rootfs)

            # 3e. Device rootfs overlay
            dev_rootfs = device_dir / cfg.get("overlays", {}).get("rootfs", "rootfs-overlay")
            copy_tree(dev_rootfs, rootfs)

            # 3f. Surgical universal patchers
            print("  libbrillo-storage:", patch_libbrillo_storage(rootfs))
            if cfg.get("features", {}).get("sync_hwclock") is False:
                print("  tlsdated:", configure_tlsdated_clock(rootfs))
            for note in patch_chromeos_startup(rootfs, loopback_mode=(args.mode != "raw")):
                print(" ", note)
            dri_nodes = [tuple(x) for x in cfg.get("android", {}).get("dri_devices", [[226, 0, "/dev/dri/card0"], [226, 1, "/dev/dri/card1"]])]
            print("  android:", patch_android_config(rootfs, dri_nodes))
            if "rootfs" in hooks:
                run([sys.executable, "-IB", str(hooks["rootfs"]), str(rootfs), str(CHROMA_ROOT)])
            for note in patch_udev_and_ui_pre_start(
                rootfs,
                cfg.get("boot", {}).get("early_modules", []),
                cfg.get("boot", {}).get("drm_wait_paths", []),
            ):
                print(" ", note)
            for note in patch_chrome_flags(
                rootfs,
                cfg.get("chrome", {}).get("add_flags", []),
                cfg.get("chrome", {}).get("remove_flags", []),
            ):
                print(" ", note)
            for note in patch_cras_init(rootfs):
                print(" ", note)

        print(f"=== [4/6] Patching STATE partition ===")
        state_p = parts["STATE"]
        with LoopMount(raw_img, state_p["offset"], state_p["size"], work_dir / "mnt_state") as statefs:
            if cfg.get("features", {}).get("crostini_bridge", True) and not linux_seed:
                if (cc_repo / "lib/cros-container").is_dir():
                    copy_tree(cc_repo / "lib/cros-container", statefs / "dev_image/lib/cros-container")
                    if (cc_repo / "guest/xwayland-run").is_file():
                        guest_dir = statefs / "dev_image/lib/cros-container/guest"
                        guest_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(cc_repo / "guest/xwayland-run", guest_dir / "xwayland-run")
                        (guest_dir / "xwayland-run").chmod(0o755)
                    if (cc_repo / "bin/cros-container-bootstrap").is_file():
                        (statefs / "dev_image/bin").mkdir(parents=True, exist_ok=True)
                        shutil.copy2(cc_repo / "bin/cros-container-bootstrap", statefs / "dev_image/bin/cros-container-bootstrap")
                        (statefs / "dev_image/bin/cros-container-bootstrap").chmod(0o755)
                else:
                    cc_dev = CHROMA_ROOT / "common/cros-container/dev_image"
                    copy_tree(cc_dev, statefs / "dev_image")

                if args.linux_rootfs:
                    lr_src = args.linux_rootfs.resolve()
                    lr_dst = statefs / "debian13/rootfs"
                    lr_dst.mkdir(parents=True, exist_ok=True)
                    if lr_src.is_dir():
                        copy_tree(lr_src, lr_dst)
                    else:
                        extract_archive(lr_src, lr_dst)
                    import json as _json
                    (statefs / "debian13/state.json").write_text(
                        _json.dumps(
                            {
                                "dlc_installed": True,
                                "disk_created": True,
                                "container_created": True,
                                "owner_id": "",
                                "username": "chronos",
                                "disk_size": 10 * 1024 * 1024 * 1024,
                            },
                            indent=2,
                        )
                        + "\n",
                        encoding="utf-8",
                    )
                    print("  pre-baked Linux container rootfs into STATE/debian13/rootfs")
            if gpu_profile and cfg.get("overlays", {}).get("soc_state", True):
                soc_state = CHROMA_ROOT / "soc" / gpu_profile / "state"
                copy_tree(soc_state, statefs)
            dev_state = device_dir / cfg.get("overlays", {}).get("state", "state-overlay")
            copy_tree(dev_state, statefs)

        print(f"=== [5/6] Staging flashable outputs in {args.out} ===")
        args.out.mkdir(parents=True, exist_ok=True)

        # Firmware / external UEFI instructions folder
        fw_out = args.out / "firmware"
        if cfg["boot"].get("uefi") or cfg["boot"].get("dtbo") or cfg["boot"].get("uefi_repo"):
            fw_out.mkdir(parents=True, exist_ok=True)
        if cfg["boot"].get("uefi"):
            shutil.copy2(device_dir / cfg["boot"]["uefi"], fw_out / "uefi.img")
        if cfg["boot"].get("dtbo"):
            shutil.copy2(device_dir / cfg["boot"]["dtbo"], fw_out / Path(cfg["boot"]["dtbo"]).name)
        if cfg["boot"].get("uefi_repo") and not cfg["boot"].get("uefi"):
            (fw_out / "UEFI-SOURCE.txt").write_text(
                f"External UEFI / BootManager repository: https://github.com/{cfg['boot']['uefi_repo']}\n"
                f"bootmgr mode: {cfg['boot'].get('bootmgr', 'external')}\n",
                encoding="utf-8",
            )

        if args.mode in ("loopback", "both"):
            lb_esp = args.out / "esp"
            build_esp_tree(lb_esp, device_dir, cfg, initrd_path, mode="loopback")
            img_rel = cfg["boot"].get("image_relpath", "/fydeos/fydeos.img").lstrip("/")
            img_target = args.out / img_rel
            img_target.parent.mkdir(parents=True, exist_ok=True)
            if args.gzip:
                gz_target = img_target.with_suffix(".img.gz")
                comp = shutil.which("pigz") or shutil.which("gzip")
                if comp:
                    print(f"+ {Path(comp).name} -6 -c {raw_img} > {gz_target}", flush=True)
                    with gz_target.open("wb") as fout:
                        subprocess.run([comp, "-6", "-c", str(raw_img)], stdout=fout, check=True)
                else:
                    with raw_img.open("rb") as fin, gzip.open(gz_target, "wb", compresslevel=6) as fout:
                        shutil.copyfileobj(fin, fout, length=4 * 1024 * 1024)
            else:
                run(["cp", "--sparse=always", str(raw_img), str(img_target)])

        if args.mode in ("raw", "both"):
            raw_out_img = work_dir / f"chroma-{codename}-raw.img"
            run(["cp", "--sparse=always", str(raw_img), str(raw_out_img)])
            efi_p = parts["EFI-SYSTEM"]
            with LoopMount(raw_out_img, efi_p["offset"], efi_p["size"], work_dir / "mnt_efi", fstype="vfat") as efifs:
                build_esp_tree(efifs, device_dir, cfg, initrd_path, mode="raw")
            final_raw = args.out / f"chroma-{codename}.img"
            if args.gzip:
                gz_raw = final_raw.with_suffix(".img.gz")
                comp = shutil.which("pigz") or shutil.which("gzip")
                if comp:
                    with gz_raw.open("wb") as fout:
                        subprocess.run([comp, "-6", "-c", str(raw_out_img)], stdout=fout, check=True)
                else:
                    with raw_out_img.open("rb") as fin, gzip.open(gz_raw, "wb", compresslevel=6) as fout:
                        shutil.copyfileobj(fin, fout, length=4 * 1024 * 1024)
            else:
                run(["cp", "--sparse=always", str(raw_out_img), str(final_raw)])

        print(f"=== [6/6] Generating SHA256SUMS.txt ===")
        write_sha256sums(args.out)
        print("BUILD SUCCESSFUL ->", args.out)
        return 0
    finally:
        if not args.keep_work:
            shutil.rmtree(work_dir, ignore_errors=True)
        else:
            print("Kept work dir:", work_dir)


if __name__ == "__main__":
    raise SystemExit(main())
