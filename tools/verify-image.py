#!/usr/bin/env python3
"""
Automated offline verification suite for built Project ChromaOS releases.
Checks GPT headers & CRC32, STATE ext4 integrity, ROOT-A patches & kernel
modules/firmware, BLS ESP consistency, and universal initramfs contents.
"""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.device_hooks import device_hooks, load_manifest  # noqa: E402


def check_gpt_crc(img: Path) -> None:
    size = img.stat().st_size
    total_sectors = size // 512
    with img.open("rb") as f:
        f.seek(512)
        hdr = bytearray(f.read(512))
        assert hdr[:8] == b"EFI PART", "Invalid primary GPT signature"
        hdr_sz, orig_crc = struct.unpack("<II", hdr[12:20])
        hdr_zero = bytearray(hdr)
        struct.pack_into("<I", hdr_zero, 16, 0)
        assert (zlib.crc32(hdr_zero[:hdr_sz]) & 0xFFFFFFFF) == orig_crc, "Primary GPT header CRC mismatch"

        part_lba, num_parts, part_sz, tbl_crc = struct.unpack("<QIII", hdr[72:92])
        f.seek(part_lba * 512)
        tbl = f.read(num_parts * part_sz)
        assert (zlib.crc32(tbl) & 0xFFFFFFFF) == tbl_crc, "Primary GPT partition array CRC mismatch"

        f.seek((total_sectors - 1) * 512)
        bhdr = bytearray(f.read(512))
        assert bhdr[:8] == b"EFI PART", "Invalid backup GPT signature"
        bhdr_sz, b_orig_crc = struct.unpack("<II", bhdr[12:20])
        bhdr_zero = bytearray(bhdr)
        struct.pack_into("<I", bhdr_zero, 16, 0)
        assert (zlib.crc32(bhdr_zero[:bhdr_sz]) & 0xFFFFFFFF) == b_orig_crc, "Backup GPT header CRC mismatch"
        backup_lba, b_num, b_size, b_crc = struct.unpack_from("<QIII", bhdr, 72)
        assert (b_num, b_size, b_crc) == (num_parts, part_sz, tbl_crc), "Inconsistent GPT arrays"
        assert struct.unpack_from("<QQ", bhdr, 24) == (total_sectors - 1, 1), "Wrong backup GPT geometry"
        f.seek(backup_lba * 512)
        assert f.read(len(tbl)) == tbl, "Backup GPT partition array mismatch"
    print(f"[PASS] GPT primary + backup CRC32 verified ({size / (1024**3):.2f} GiB)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify built Project ChromaOS output directory")
    ap.add_argument("--release", required=True, type=Path, help="Built release directory")
    ap.add_argument("--kver", required=True, help="Expected kernel version under /lib/modules")
    ap.add_argument("--device", type=Path, help="Device directory for additional image checks")
    ap.add_argument("--allow-device-hooks", action="store_true", help="Run a reviewed device verification script")
    args = ap.parse_args()
    if not __debug__:
        ap.error("Verification requires Python assertions")
    hooks = {}
    if args.device:
        hooks = device_hooks(args.device, load_manifest(args.device / "device.yaml"),
                             allow=args.allow_device_hooks)
    elif args.allow_device_hooks:
        ap.error("--allow-device-hooks requires --device")

    rel = args.release.resolve()
    work = Path(tempfile.mkdtemp(prefix="chroma-verify-"))
    try:
        # 1. Verify SHA256SUMS.txt
        sha = rel / "SHA256SUMS.txt"
        assert sha.is_file(), "Missing SHA256SUMS.txt"
        subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=str(rel), check=True)
        print("[PASS] SHA256SUMS.txt verified")

        # 2. Verify ESP + BLS entry + initrd cpio
        esp = rel / "esp"
        if (esp / "EFI").exists():
            assert (esp / "EFI/Boot/bootaa64.efi").is_file(), "Missing EFI/Boot/bootaa64.efi"
        entries = list((esp / "loader/entries").glob("*.conf"))
        assert len(entries) >= 1, "No BLS .conf entry found"
        bls_txt = entries[0].read_text(encoding="utf-8")
        for key in ("linux ", "initrd ", "options "):
            assert key in bls_txt, f"Missing {key} in {entries[0].name}"
        for line in bls_txt.splitlines():
            for key in ("linux ", "initrd ", "devicetree "):
                if line.startswith(key):
                    p = esp / line.split(None, 1)[1].lstrip("/")
                    assert p.is_file(), f"BLS references missing file: {p}"
            if line.startswith("initrd "):
                ip = esp / line.split(None, 1)[1].lstrip("/")
                cpio_list = subprocess.check_output(
                    f"gzip -dc '{ip}' | cpio -t 2>/dev/null",
                    shell=True,
                    text=True,
                )
                assert "init\n" in cpio_list or cpio_list.startswith("init\n") or "./init" in cpio_list, "init missing from initrd"
        print(f"[PASS] ESP + BLS ({entries[0].name}) + initrd cpio verified")

        # 3. Locate disk image (raw or gzipped), skipping esp/ and firmware/
        imgs = list(rel.rglob("*.img")) + list(rel.rglob("*.img.gz"))
        disk_imgs = [
            p for p in imgs
            if "esp" not in p.relative_to(rel).parts
            and "firmware" not in p.relative_to(rel).parts
        ]
        assert disk_imgs, "No disk image found in release"
        disk = disk_imgs[0]
        if disk.name.endswith(".gz"):
            raw = work / "check.raw"
            with gzip.open(disk, "rb") as fin, raw.open("wb") as fout:
                shutil.copyfileobj(fin, fout, length=4 * 1024 * 1024)
        else:
            raw = disk

        check_gpt_crc(raw)

        # Parse GPT partitions using same struct layout
        with raw.open("rb") as f:
            f.seek(512)
            hdr = f.read(512)
            part_lba, num_parts, part_sz = struct.unpack("<QII", hdr[72:88])
            f.seek(part_lba * 512)
            tbl = f.read(num_parts * part_sz)
        parts = {}
        for i in range(num_parts):
            ent = tbl[i * part_sz : (i + 1) * part_sz]
            if ent[:16] == b"\x00" * 16:
                continue
            fl, ll = struct.unpack("<QQ", ent[32:48])
            nm = ent[56:128].decode("utf-16le", "ignore").rstrip("\x00")
            parts[nm] = (fl * 512, (ll - fl + 1) * 512)

        for req in ("STATE", "ROOT-A", "EFI-SYSTEM"):
            assert req in parts, f"Missing GPT partition {req}"

        # e2fsck -n on STATE and ROOT-A
        for pname in ("STATE", "ROOT-A"):
            off, sz = parts[pname]
            ldev = subprocess.check_output(
                ["losetup", "-f", "--show", "-r", "-o", str(off), "--sizelimit", str(sz), str(raw)],
                text=True,
            ).strip()
            try:
                subprocess.run(["e2fsck", "-fn", ldev], check=True)
            finally:
                subprocess.run(["losetup", "-d", ldev], check=False)
            print(f"[PASS] e2fsck -fn {pname} clean")

        # Mount ROOT-A and check patches + modules + firmware
        mnt = work / "mnt_root"
        mnt.mkdir(parents=True, exist_ok=True)
        off, sz = parts["ROOT-A"]
        ldev = subprocess.check_output(
            ["losetup", "-f", "--show", "-r", "-o", str(off), "--sizelimit", str(sz), str(raw)],
            text=True,
        ).strip()
        try:
            subprocess.run(["mount", "-o", "ro", ldev, str(mnt)], check=True)
            assert (mnt / "lib/modules" / args.kver).is_dir(), f"Missing /lib/modules/{args.kver}"
            assert (mnt / "lib/firmware").is_dir(), "Missing /lib/firmware"
            if not (mnt / "lib/firmware/regulatory.db").is_file():
                print("[WARN] /lib/firmware/regulatory.db not found (ok if Wi-Fi is unused)")
            assert (mnt / "etc/init/binderfs.conf").is_file(), "Missing binderfs.conf"
            assert (mnt / "sbin/chromeos_startup.bin").is_file(), "Missing chromeos_startup.bin"
            assert (mnt / "usr/sbin/dlcservice.real").is_file(), "Missing dlcservice.real"
            if "verify" in hooks:
                subprocess.run([sys.executable, "-IB", hooks["verify"], mnt, esp, entries[0], args.kver],
                               check=True)
            dis = subprocess.check_output(
                ["aarch64-linux-gnu-objdump", "-d", str(mnt / "usr/lib64/libbrillo-storage.so")],
                text=True,
            )
            # Ensure every LoopDeviceC1 callsite inside SearchLoopDevicePaths uses lsr w1, w*, #4
            in_fn = False
            prev_ln = ""
            loop_calls = 0
            for ln in dis.splitlines():
                if "<_ZN6brillo17LoopDeviceManager21SearchLoopDevicePathsEi" in ln:
                    in_fn = True
                    continue
                if in_fn and ln and not ln.startswith(" ") and "<" in ln:
                    in_fn = False
                if in_fn and "_ZN6brillo10LoopDeviceC1" in ln and "\tbl\t" in ln:
                    loop_calls += 1
                    assert "lsr\tw1, w" in prev_ln and ", #4" in prev_ln, f"Unpatched callsite before: {ln} (prev={prev_ln})"
                prev_ln = ln
            assert loop_calls >= 1, "No LoopDeviceC1 callsites found in SearchLoopDevicePaths"
            print(f"[PASS] ROOT-A patches, modules ({args.kver}), firmware, and ELF loop fix ({loop_calls} callsites) verified")
        finally:
            subprocess.run(["umount", str(mnt)], check=False)
            subprocess.run(["losetup", "-d", ldev], check=False)

        print("ALL VERIFICATION CHECKS PASSED")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
