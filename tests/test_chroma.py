import importlib.util
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

CHROMA_ROOT = Path(__file__).resolve().parent.parent

import sys

sys.path.insert(0, str(CHROMA_ROOT))
from common import patchers  # noqa: E402


def _load_tool(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, CHROMA_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


chroma_build = _load_tool("chroma_build", "tools/chroma-build.py")
verify_image = _load_tool("verify_image", "tools/verify-image.py")
validate_device = _load_tool("validate_device", "tools/validate-device.py")
new_device = _load_tool("new_device", "tools/new-device.py")


class TestPatchers(unittest.TestCase):
    def test_readonly_rtc_keeps_network_and_disk_sync(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config = root / "etc/tlsdate/tlsdated.conf"
            config.parent.mkdir(parents=True)
            original = "should-save-disk yes\nshould-sync-hwclock  yes\nsource\n host example.org\nend\n"
            config.write_text(original)
            for _ in range(2):
                patchers.configure_tlsdated_clock(root)
                self.assertEqual(config.read_text(), original.replace("hwclock  yes", "hwclock  no"))
            config.write_text(original + "should-sync-hwclock no\n")
            with self.assertRaises(ValueError):
                patchers.configure_tlsdated_clock(root)

    def test_loop_minor_callsite_register_widths(self):
        # Pi 5 and VMware both pass an int. The compiler may use a 32-bit MOV
        # or a 64-bit MOV for that argument. Keep unrelated constructors intact.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            so = root / "usr/lib64/libbrillo-storage.so"
            so.parent.mkdir(parents=True)
            so.write_bytes(struct.pack("<5I", 0x2A1503E1, 0, 0xAA1703E1, 0, 0x2A1603E1))
            dis = """0000000000000000 <_ZN6brillo17LoopDeviceManager21SearchLoopDevicePathsEi@@Base>:
   0: 2a1503e1 mov w1, w21
   4: 97fffad0 bl bfc0 <_ZN6brillo10LoopDeviceC1Ei>
   8: aa1703e1 mov x1, x23
   c: 97fffa05 bl bfc0 <_ZN6brillo10LoopDeviceC1Ei>
0000000000000010 <another_function>:
  10: 2a1603e1 mov w1, w22
  14: 97fffad0 bl bfc0 <_ZN6brillo10LoopDeviceC1Ei>
"""
            with patch.object(patchers.subprocess, "run") as run, \
                    patch.object(patchers, "_vaddr_to_offset", side_effect=lambda _, addr: addr):
                run.return_value.stdout = dis
                patchers.patch_libbrillo_storage(root)
                self.assertEqual(struct.unpack("<5I", so.read_bytes()),
                                 (0x53047EA1, 0, 0x53047EE1, 0, 0x2A1603E1))
                run.return_value.stdout = dis.replace("2a1503e1", "53047ea1").replace("aa1703e1", "53047ee1")
                self.assertIn("already patched (2", patchers.patch_libbrillo_storage(root))

    def test_patch_chromeos_startup_and_clobber(self):
        with tempfile.TemporaryDirectory() as td:
            rootfs = Path(td)
            sbin = rootfs / "sbin"
            sbin.mkdir(parents=True)
            (sbin / "chromeos_startup").write_bytes(b"\x7fELFdummy")
            (sbin / "clobber-state").write_bytes(b"\x7fELFclobber")

            notes = patchers.patch_chromeos_startup(rootfs, loopback_mode=True)
            self.assertTrue(any("wrapped /sbin/chromeos_startup" in n for n in notes))
            self.assertTrue((sbin / "chromeos_startup.bin").is_file())
            self.assertIn("--encrypted_stateful", (sbin / "chromeos_startup").read_text(encoding="utf-8"))
            self.assertEqual((sbin / "clobber-state").read_text(encoding="utf-8"), "#!/bin/sh\nexit 1\n")

    def test_patch_dlcservice(self):
        with tempfile.TemporaryDirectory() as td:
            rootfs = Path(td)
            usr_sbin = rootfs / "usr/sbin"
            usr_sbin.mkdir(parents=True)
            (usr_sbin / "dlcservice").write_bytes(b"\x7fELF\x00org.chromium.DlcService\x00tail")

            note = patchers.patch_dlcservice(rootfs)
            self.assertIn("1 occurrence", note)
            real = (usr_sbin / "dlcservice.real").read_bytes()
            self.assertIn(b"org.chromium.DlcRealSvc\x00", real)
            self.assertNotIn(b"org.chromium.DlcService\x00", real)
            self.assertEqual(patchers.patch_dlcservice(rootfs), "dlcservice.real already patched")

    def test_patch_android_config(self):
        with tempfile.TemporaryDirectory() as td:
            rootfs = Path(td)
            arc_dir = rootfs / "opt/google/containers/android"
            arc_dir.mkdir(parents=True)
            cfg = {
                "mounts": [
                    {"destination": "/sys/fs/bpf", "type": "bpf", "source": "bpf", "options": ["rw"]},
                    {"destination": "/config/sdcardfs", "type": "sdcardfs", "source": "sdcardfs"},
                ],
                "linux": {
                    "devices": [
                        {"path": "/dev/binder", "type": "c", "major": 10, "minor": 1},
                    ],
                    "resources": {"devices": [{"allow": True, "type": "c", "major": 10, "minor": 1}]},
                    "altSyscall": "android",
                },
            }
            (arc_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

            note = patchers.patch_android_config(rootfs, [(226, 0, "/dev/dri/card0"), (226, 128, "/dev/dri/renderD128")])
            self.assertIn("mainline binderfs/bpf/DRM", note)
            out = json.loads((arc_dir / "config.json").read_text(encoding="utf-8"))
            self.assertNotIn("altSyscall", out["linux"])
            dests = {m["destination"]: m for m in out["mounts"]}
            self.assertIn("/var/run/arc/binderfs", dests)
            self.assertEqual(dests["/sys/fs/bpf"]["source"], "/run/arc/bpf")
            self.assertEqual(dests["/config/sdcardfs"]["source"], "/run/arc/sdcardfs_stub")
            dev_paths = [d["path"] for d in out["linux"]["devices"]]
            self.assertNotIn("/dev/binder", dev_paths)
            self.assertIn("/dev/dri/card0", dev_paths)
            self.assertIn("/dev/dri/renderD128", dev_paths)

    def test_patch_udev_ui_flags_and_cras(self):
        with tempfile.TemporaryDirectory() as td:
            rootfs = Path(td)
            (rootfs / "etc/init").mkdir(parents=True)
            (rootfs / "usr/share/cros/init").mkdir(parents=True)
            (rootfs / "etc/init/udev-trigger-early.conf").write_text("start on startup\nscript\n  udevadm trigger\nend script\n", encoding="utf-8")
            (rootfs / "usr/share/cros/init/ui-pre-start").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            (rootfs / "etc/chrome_dev.conf").write_text("--remove-me\n--keep-me\n", encoding="utf-8")
            (rootfs / "etc/init/ui.override").write_text("env CHROME_FLAGS=\"--remove-me --other\"\n", encoding="utf-8")
            (rootfs / "usr/share/cros/init/cras-env.sh").write_text(
                'DIR="$(cros_config /audio/main cras-config-dir)"\n'
                'DSP_CONFIG="--dsp_config=${device_config_dir}/dsp.ini"\n',
                encoding="utf-8",
            )

            udev_notes = patchers.patch_udev_and_ui_pre_start(rootfs, ["msm"], ["/dev/dri/renderD128"])
            self.assertEqual(len(udev_notes), 2)
            self.assertIn("modprobe -q msm || true", (rootfs / "etc/init/udev-trigger-early.conf").read_text(encoding="utf-8"))
            self.assertIn("# BEGIN CHROMAOS UI DRM", (rootfs / "usr/share/cros/init/ui-pre-start").read_text(encoding="utf-8"))

            patchers.patch_chrome_flags(rootfs, ["--use-vulkan=native"], ["--remove-me"])
            flags_out = (rootfs / "etc/chrome_dev.conf").read_text(encoding="utf-8")
            self.assertNotIn("--remove-me", flags_out)
            self.assertIn("--use-vulkan=native", flags_out)
            self.assertNotIn("--remove-me", (rootfs / "etc/init/ui.override").read_text(encoding="utf-8"))

            patchers.patch_cras_init(rootfs)
            cras_txt = (rootfs / "usr/share/cros/init/cras-env.sh").read_text(encoding="utf-8")
            self.assertIn("2>/dev/null || true", cras_txt)
            self.assertIn('if [ -f "${device_config_dir}/dsp.ini" ]', cras_txt)


class TestGPTAndValidator(unittest.TestCase):
    @staticmethod
    def _make_synthetic_gpt(path: Path, initial_mib: int = 8) -> None:
        sector_sz = 512
        total_sectors = (initial_mib * 1024 * 1024) // sector_sz
        num_parts = 128
        part_sz = 128
        tbl = bytearray(num_parts * part_sz)

        # Entry 0: STATE (sectors 34..2047)
        name_utf16 = "STATE".encode("utf-16le")
        tbl[0:16] = b"\x00\x01\x02\x03" * 4
        tbl[16:32] = b"\x10\x11\x12\x13" * 4
        struct.pack_into("<QQ", tbl, 32, 34, 2047)
        tbl[56 : 56 + len(name_utf16)] = name_utf16
        tbl_crc = zlib.crc32(tbl) & 0xFFFFFFFF

        hdr = bytearray(sector_sz)
        hdr[:8] = b"EFI PART"
        struct.pack_into("<II", hdr, 8, 0x00010000, 92)
        struct.pack_into("<QQQQ", hdr, 24, 1, total_sectors - 1, 34, total_sectors - 34)
        struct.pack_into("<QIII", hdr, 72, 2, num_parts, part_sz, tbl_crc)
        prim_crc = zlib.crc32(hdr[:92]) & 0xFFFFFFFF
        struct.pack_into("<I", hdr, 16, prim_crc)

        with path.open("wb") as f:
            f.truncate(total_sectors * sector_sz)
            f.seek(450)
            f.write(struct.pack("<B3xII", 0xee, 1, total_sectors - 1))
            f.seek(510)
            f.write(b"\x55\xaa")
            f.seek(sector_sz)
            f.write(hdr)
            f.seek(2 * sector_sz)
            f.write(tbl)

    def test_resize_gpt_and_verify_crc(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "disk.img"
            self._make_synthetic_gpt(img, initial_mib=4)
            parts = chroma_build.resize_gpt_and_state(img, size_gb=1)
            self.assertIn("STATE", parts)
            expected_last = (1 * (1024**3) // 512) - 34
            self.assertEqual(parts["STATE"]["last_lba"], expected_last)
            with img.open("rb") as f:
                f.seek(458)
                self.assertEqual(struct.unpack("<I", f.read(4))[0], expected_last + 33)
            verify_image.check_gpt_crc(img)
            with img.open("r+b") as f:
                f.seek(-33 * 512, 2)
                f.write(b"bad")
            with self.assertRaisesRegex(AssertionError, "Backup GPT partition array mismatch"):
                verify_image.check_gpt_crc(img)

    def test_validate_device_accepts_generic_and_rejects_bad_profile(self):
        with tempfile.TemporaryDirectory() as td:
            dev = Path(td)
            manifest = {
                "device": {"vendor": "generic", "codename": "testpad", "soc": "rk3588", "gpu_profile": "generic-drm"},
                "boot": {"kernel": "kernel/Image", "dtb": "kernel/test.dtb", "esp_subdir": "testpad"},
                "kernel": {"version": "6.12.0-chroma"},
            }
            (dev / "device.json").write_text(json.dumps(manifest), encoding="utf-8")
            (dev / "device.yaml").write_text("unused: fallback-to-json-when-no-pyyaml\n", encoding="utf-8")
            # If PyYAML is installed, write proper YAML directly
            try:
                import yaml  # type: ignore

                (dev / "device.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
            except ImportError:
                pass
            self.assertEqual(validate_device.validate_device_dir(dev, strict_files=False), [])

            manifest["device"]["gpu_profile"] = "nonexistent-gpu"
            try:
                import yaml  # type: ignore

                (dev / "device.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
            except ImportError:
                (dev / "device.json").write_text(json.dumps(manifest), encoding="utf-8")
            errs = validate_device.validate_device_dir(dev, strict_files=False)
            self.assertTrue(any("gpu_profile" in e for e in errs))

    def test_new_device_scaffold_passes_validator(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "device_acme" / "slate"
            new_device.create_device_skeleton(
                out_dir=out,
                vendor="acme",
                codename="slate",
                soc="sm8550",
                name="Acme Slate",
                gpu_profile="qcom-adreno",
                kver="7.4.0-acme",
            )
            self.assertEqual(validate_device.validate_device_dir(out, strict_files=False), [])
            self.assertTrue((out / "flash.sh").is_file())
            self.assertTrue((out / "README.md").is_file())

    def test_build_esp_tree_external_bootmgr_vs_raw(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dev = root / "dev"
            (dev / "kernel").mkdir(parents=True)
            (dev / "kernel/Image").write_bytes(b"IMG")
            (dev / "kernel/board.dtb").write_bytes(b"DTB")
            initrd = root / "initrd-chroma.img"
            initrd.write_bytes(b"INITRD")
            cfg = {
                "os_label": "FydeOS 23.1",
                "device": {"vendor": "xiaomi", "codename": "piano", "name": "Xiaomi Pad 8 Pro", "soc": "sm8750"},
                "boot": {
                    "bootmgr": "external",
                    "kernel": "kernel/Image",
                    "dtb": "kernel/board.dtb",
                    "esp_subdir": "fydeos",
                    "image_relpath": "/fydeos/fydeos.img",
                },
                "kernel": {"version": "7.4.0"},
            }

            lb_esp = root / "esp_lb"
            chroma_build.build_esp_tree(lb_esp, dev, cfg, initrd, mode="loopback")
            self.assertFalse((lb_esp / "EFI").exists())
            self.assertFalse((lb_esp / "loader/loader.conf").exists())
            bls = (lb_esp / "loader/entries/chroma-piano.conf").read_text(encoding="utf-8")
            self.assertIn("chroma.img=/fydeos/fydeos.img", bls)
            self.assertNotIn("chroma.partlabel=", bls)
            self.assertIn("audit=0", bls)
            cfg["boot"]["audit"] = "userspace"

            raw_esp = root / "esp_raw"
            chroma_build.build_esp_tree(raw_esp, dev, cfg, initrd, mode="raw")
            self.assertTrue((raw_esp / "EFI/Boot/bootaa64.efi").is_file())
            raw_bls = (raw_esp / "loader/entries/chroma-piano.conf").read_text(encoding="utf-8")
            self.assertIn("chroma.rootdev=PARTLABEL=ROOT-A", raw_bls)
            self.assertNotIn("audit=", raw_bls)

    def test_hybrid_mbr_is_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "mixed.raw"
            self._make_synthetic_gpt(img, initial_mib=4)
            with img.open("r+b") as f:
                f.seek(466)
                f.write(b"\x83")
                f.seek(0)
                before = f.read(512)
            chroma_build.resize_gpt_and_state(img, 1)
            with img.open("rb") as f:
                self.assertEqual(f.read(512), before)

    def test_validate_firmware_sets(self):
        with tempfile.TemporaryDirectory() as td:
            dev = Path(td)
            manifest = {
                "device": {"vendor": "xiaomi", "codename": "piano", "soc": "sm8750"},
                "boot": {"kernel": "kernel/Image", "dtb": "kernel/b.dtb", "esp_subdir": "fydeos"},
                "kernel": {
                    "version": "7.4.0",
                    "firmware_sets": ["common/regulatory", "soc/qcom-sm8750"],
                },
            }
            import yaml  # type: ignore

            (dev / "device.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
            self.assertEqual(validate_device.validate_device_dir(dev, strict_files=False), [])

            manifest["kernel"]["firmware_sets"] = "common/regulatory"
            (dev / "device.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
            errs = validate_device.validate_device_dir(dev, strict_files=False)
            self.assertTrue(any("firmware_sets" in e for e in errs))

    def test_stage_firmware_sets_preserves_symlinks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fw_repo = root / "firmware"
            set_a = fw_repo / "common/regulatory"
            set_a.mkdir(parents=True)
            (set_a / "regulatory.db").write_bytes(b"DB")
            dst = root / "rootfs/lib/firmware"
            count = chroma_build.stage_firmware_sets(["common/regulatory"], fw_repo, dst)
            self.assertEqual(count, 1)
            self.assertEqual((dst / "regulatory.db").read_bytes(), b"DB")
            with self.assertRaises(RuntimeError):
                chroma_build.stage_firmware_sets(["missing/set"], fw_repo, dst)


class TestChromebookOS(unittest.TestCase):
    def test_chromebookos_assets_and_config(self):
        cb = CHROMA_ROOT / "chromebookos"
        for name in (
            "README.md",
            "preinit.c",
            "netbpfload_piano.c",
            "keymint_soft.c",
            "bootcontrol_soft.c",
            "stub_ipc.c",
            "prepare_chromebookos.sh",
            "update_overlays_and_initrd.sh",
            "rebuild_initrd.sh",
            "deploy_adb.sh",
            "deploy_adb.ps1",
            "piano_7.4_rc6.config",
        ):
            self.assertTrue((cb / name).is_file(), f"missing chromebookos/{name}")

        cfg_text = (cb / "piano_7.4_rc6.config").read_text(encoding="utf-8")
        self.assertIn('CONFIG_LOCALVERSION="-ChromaOS"', cfg_text)
        self.assertIn("CONFIG_RUST=y", cfg_text)
        self.assertIn("CONFIG_ANDROID_BINDER_IPC_RUST=y", cfg_text)

    def test_chromebookos_syntax_and_cross_compile(self):
        import shutil
        import subprocess

        cb = CHROMA_ROOT / "chromebookos"
        if shutil.which("bash"):
            for sh_name in ("prepare_chromebookos.sh", "update_overlays_and_initrd.sh", "rebuild_initrd.sh", "deploy_adb.sh"):
                subprocess.run(["bash", "-n", str(cb / sh_name)], check=True)

        cc = shutil.which("aarch64-linux-gnu-gcc")
        if cc:
            with tempfile.TemporaryDirectory() as td:
                for c_name in ("preinit.c", "netbpfload_piano.c"):
                    subprocess.run(
                        [cc, "-static", "-O2", "-Wall", "-Wextra", "-Werror", str(cb / c_name), "-o", str(Path(td) / c_name)],
                        check=True,
                    )


if __name__ == "__main__":
    unittest.main()
