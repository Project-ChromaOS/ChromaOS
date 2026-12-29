import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from common.device_hooks import device_hooks  # noqa: E402


class DeviceHooks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.device = self.root / "device"
        self.device.mkdir()

    def test_default_and_opt_in(self):
        self.assertEqual(device_hooks(self.device, {}, allow=False), {})
        script = self.device / "stage.sh"
        script.touch()
        config = {"hooks": {"initramfs": "stage.sh"}}
        with self.assertRaisesRegex(ValueError, "--allow-device-hooks"):
            device_hooks(self.device, config, allow=False)
        self.assertEqual(device_hooks(self.device, config, allow=True), {"initramfs": script})

    def test_reject_bad_or_escaping_hooks(self):
        outside = self.root / "other.py"
        outside.touch()
        (self.device / "link").symlink_to(outside)
        for name in ("../other.py", str(outside), "link", "missing", "", True, ".", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                device_hooks(self.device, {"hooks": {"verify": name}}, allow=True)
        for hooks in (None, [], {"unknown": "a"}):
            with self.assertRaises(ValueError):
                device_hooks(self.device, {"hooks": hooks}, allow=True)

    def test_mapped_seed_and_debug_defaults(self):
        import runpy
        build = runpy.run_path(str(REPO / "tools/chroma-build.py"))
        seed = self.root / "guest.tar.zst"
        seed.write_bytes(b"modified")
        (self.root / "guest.tar.zst.sha256").write_text("0" * 64)
        with self.assertRaisesRegex(ValueError, "checksum"):
            build["install_mapped_linux"](self.root, self.root, seed)

        cfg = {"device": {"name": "Tablet", "codename": "tab"},
               "kernel": {"version": "1"},
               "boot": {"kernel": "Image", "dtb": "tab.dtb", "esp_subdir": "os",
                        "bootmgr": "external"}}
        for name in ("Image", "tab.dtb", "initrd"):
            (self.device / name).touch()
        for idx, debug in enumerate((True, False, True)):
            if idx == 1:
                cfg["hooks"] = {"initramfs": "stage.sh"}
            elif idx == 2:
                cfg["boot"]["debug"] = True
            esp = self.root / str(idx)
            build["build_esp_tree"](esp, self.device, cfg, self.device / "initrd", mode="loopback")
            entry = next((esp / "loader/entries").glob("*.conf")).read_text().split()
            for arg in ("cros_debug", "enforcing=0", "chromiumos.allow_overlayfs"):
                self.assertEqual(arg in entry, debug)

    def test_validation_never_executes_hook(self):
        stamp = self.root / "ran"
        (self.device / "post.py").write_text(f"open({str(stamp)!r}, 'w').close()")
        manifest = {"device": {"vendor": "acme", "codename": "tab", "soc": "arm"},
                    "kernel": {"version": "1"}, "hooks": {"rootfs": "post.py"},
                    "boot": {"kernel": "Image", "dtb": "tab.dtb", "esp_subdir": "os"}}
        for ext in ("yaml", "json"):
            (self.device / ("device." + ext)).write_text(json.dumps(manifest))
        subprocess.run([sys.executable, "-B", REPO / "tools/validate-device.py", "--device", self.device],
                       check=True, capture_output=True)
        self.assertFalse(stamp.exists())
        (self.device / "post.py").unlink()
        result = subprocess.run([sys.executable, "-B", REPO / "tools/validate-device.py", "--device",
                                 self.device], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"hooks.rootfs", result.stderr)

    @unittest.skipUnless(all(shutil.which(t) for t in ("cpio", "gzip", "aarch64-linux-gnu-gcc")),
                         "requires ARM64 cross tools and cpio")
    def test_initramfs_contents_and_stage_failure(self):
        script = REPO / "initramfs/build_initrd.sh"
        out = self.root / "initrd.img"
        hook = self.device / "stage.sh"

        def contents(*args):
            import gzip
            subprocess.run(["bash", script, out, *args], cwd=self.root, check=True, capture_output=True)
            return subprocess.check_output(["cpio", "-it", "--quiet"],
                                           input=gzip.decompress(out.read_bytes())).decode().splitlines()

        default = contents()
        self.assertIn("init", default)
        self.assertNotIn("device-init", default)
        hook.write_text('install -m755 /bin/true "$1/device-init"\n')
        self.assertIn("device-init", contents(hook))
        hook.write_text("exit 0\n")
        with self.assertRaises(subprocess.CalledProcessError):
            contents(hook)
