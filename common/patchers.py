"""
Universal bare-metal patchers for ChromiumOS / FydeOS VMware ARM64 userland.

These patchers adapt an unmodified VMware FydeOS rootfs dynamically at build
time without storing proprietary vendor binaries in version control.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Iterable


def configure_tlsdated_clock(rootfs: Path) -> str:
    """Keep network time and the disk timestamp on machines with a read-only RTC."""
    config = rootfs / "etc/tlsdate/tlsdated.conf"
    if not config.is_file():
        return "skipped (tlsdated.conf not found)"
    original = config.read_text(encoding="utf-8")
    updated, matches = re.subn(
        r"(?m)^(should-sync-hwclock[ \t]+)(?:yes|no)(?=[ \t]*(?:#|$))",
        r"\g<1>no", original,
    )
    if matches != 1:
        raise ValueError("Expected one should-sync-hwclock option in tlsdated.conf")
    if original != updated:
        config.write_text(updated, encoding="utf-8")
    return "kept hardware RTC read-only"


def patch_libbrillo_storage(rootfs: Path) -> str:
    """
    Fix brillo::LoopDeviceManager::SearchLoopDevicePaths for loop.max_part=15.

    With max_part=15, Linux assigns 16 minor numbers per loop device
    (minor = loop_idx * 16 + part). Upstream libbrillo passes raw `minor`
    into LoopDevice(device_number, ...), so we patch a 32- or 64-bit MOV to
    `lsr w1, w<reg>, #4` right before `bl LoopDevice::LoopDevice(...)`.
    """
    so_path = rootfs / "usr/lib64/libbrillo-storage.so"
    if not so_path.is_file():
        return "skipped (libbrillo-storage.so not found)"

    objdump = os.environ.get("OBJDUMP", "aarch64-linux-gnu-objdump")
    res = subprocess.run(
        [objdump, "-d", str(so_path)],
        capture_output=True,
        text=True,
        check=True,
    )

    in_fn = False
    prev_addr = None
    prev_word = None
    patches: list[tuple[int, int, int]] = []
    already_patched = 0

    bl_pat = re.compile(r"\bbl\b.*_ZN6brillo10LoopDeviceC1")
    insn_pat = re.compile(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$")

    for line in res.stdout.splitlines():
        if re.match(r"^[0-9a-f]+ <_ZN6brillo17LoopDeviceManager21SearchLoopDevicePathsEi[@>]", line):
            in_fn = True
            prev_addr = prev_word = None
            continue
        if in_fn and re.match(r"^[0-9a-f]+ <", line):
            in_fn = False
            continue
        if not in_fn:
            continue

        m = insn_pat.match(line)
        if not m:
            continue
        addr = int(m.group(1), 16)
        word = int(m.group(2), 16)
        mnemonic = m.group(3).strip()

        if bl_pat.search(mnemonic) and prev_word is not None and prev_addr is not None:
            # Already `lsr w1, w<Rn>, #4` -> 0x53047c01 | (Rn << 5)
            if (prev_word & 0xFFFFFC1F) == 0x53047C01:
                already_patched += 1
            # ORR {W,X}1, {W,X}ZR, {W,X}m. The constructor takes an int.
            # FydeOS Pi 5 uses W registers and VMware uses X registers.
            elif (prev_word & 0x7FE0FFFF) == 0x2A0003E1 and prev_addr + 4 == addr:
                rm = (prev_word >> 16) & 0x1F
                patches.append((prev_addr, prev_word, 0x53047C01 | (rm << 5)))

        prev_addr, prev_word = addr, word

    if not patches and already_patched > 0:
        return f"already patched ({already_patched} callsite(s))"
    if not patches:
        raise RuntimeError(
            "Could not locate SearchLoopDevicePaths -> LoopDevice::LoopDevice callsite in libbrillo-storage.so"
        )

    data = bytearray(so_path.read_bytes())
    applied = []
    for target_addr, orig_word, new_word in patches:
        orig_bytes = orig_word.to_bytes(4, "little")
        file_off = _vaddr_to_offset(so_path, target_addr)
        if data[file_off : file_off + 4] != orig_bytes:
            raise RuntimeError(
                f"Unexpected bytes at file_off={hex(file_off)} for vaddr={hex(target_addr)}"
            )
        data[file_off : file_off + 4] = new_word.to_bytes(4, "little")
        applied.append(f"{hex(target_addr)}:{orig_word:08x}->{new_word:08x}")

    so_path.write_bytes(data)
    return "patched " + ", ".join(applied)


def _vaddr_to_offset(elf_path: Path, vaddr: int) -> int:
    readelf = os.environ.get("READELF", "aarch64-linux-gnu-readelf")
    res = subprocess.run(
        [readelf, "-lW", str(elf_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line.startswith("LOAD"):
            continue
        parts = line.split()
        # LOAD Offset VirtAddr PhysAddr FileSiz MemSiz ...
        off = int(parts[1], 16)
        va = int(parts[2], 16)
        memsz = int(parts[5], 16)
        if va <= vaddr < va + memsz:
            return off + (vaddr - va)
    return vaddr


def patch_chromeos_startup(rootfs: Path, loopback_mode: bool = True) -> list[str]:
    """
    Wrap /sbin/chromeos_startup for encrypted stateful mount and optionally
    neutralize /sbin/clobber-state so powerwash cannot format loopback partitions.
    """
    notes = []
    startup = rootfs / "sbin/chromeos_startup"
    startup_bin = rootfs / "sbin/chromeos_startup.bin"

    if startup.is_file():
        header = startup.read_bytes()[:4]
        if header == b"\x7fELF":
            shutil.move(str(startup), str(startup_bin))
            startup.write_text(
                "#!/bin/sh\nexec /sbin/chromeos_startup.bin --encrypted_stateful \"$@\"\n",
                encoding="utf-8",
            )
            startup.chmod(0o755)
            notes.append("wrapped /sbin/chromeos_startup -> chromeos_startup.bin --encrypted_stateful")
        else:
            notes.append("/sbin/chromeos_startup already wrapped")

    if loopback_mode:
        clobber = rootfs / "sbin/clobber-state"
        clobber_bin = rootfs / "sbin/clobber-state.bin"
        if clobber.is_file() and clobber.read_bytes()[:4] == b"\x7fELF":
            shutil.move(str(clobber), str(clobber_bin))
        clobber.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        clobber.chmod(0o755)
        notes.append("guarded /sbin/clobber-state for loopback safety")

    return notes


def patch_dlcservice(rootfs: Path) -> str:
    """
    Rename org.chromium.DlcService -> org.chromium.DlcRealSvc inside dlcservice.real
    so cros-containerd can own org.chromium.DlcService for Crostini DLC requests.
    """
    orig = rootfs / "usr/sbin/dlcservice"
    real = rootfs / "usr/sbin/dlcservice.real"
    if not orig.is_file():
        return "skipped (dlcservice not found)"
    if not real.is_file():
        shutil.copy2(str(orig), str(real))
        real.chmod(0o755)

    data = bytearray(real.read_bytes())
    old_b = b"org.chromium.DlcService\x00"
    new_b = b"org.chromium.DlcRealSvc\x00"
    if new_b in data and old_b not in data:
        return "dlcservice.real already patched"
    count = data.count(old_b)
    if count == 0:
        raise RuntimeError("String org.chromium.DlcService not found in dlcservice.real")
    patched = bytes(data).replace(old_b, new_b)
    real.write_bytes(patched)
    return f"patched dlcservice.real ({count} occurrence)"


def patch_android_config(rootfs: Path, dri_devices: Iterable[tuple[int, int, str]]) -> str:
    """
    Adapt ARC++ container config.json for mainline >= 6.x kernels:
      - Remove downstream ChromiumOS altSyscall
      - Replace legacy /dev/binder,hwbinder,vndbinder with binderfs bind mount
      - Switch /sys/fs/bpf & /config/sdcardfs to host-prepared bind directories
      - Ensure specified DRM nodes (card0, card1, renderD128, ...) exist
    """
    cfg_path = rootfs / "opt/google/containers/android/config.json"
    if not cfg_path.is_file():
        return "skipped (android config.json not found)"

    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    mounts = cfg.get("mounts", [])
    has_binderfs = any(m.get("destination") == "/var/run/arc/binderfs" for m in mounts)
    if not has_binderfs:
        mounts.append(
            {
                "destination": "/var/run/arc/binderfs",
                "type": "bind",
                "source": "/dev/binderfs",
                "options": ["bind", "rw"],
            }
        )

    for m in mounts:
        if m.get("destination") == "/sys/fs/bpf":
            m["type"] = "bind"
            m["source"] = "/run/arc/bpf"
            opts = list(m.get("options", []))
            if "bind" not in opts:
                opts.insert(0, "bind")
            m["options"] = opts
        elif m.get("destination") == "/config/sdcardfs":
            m["type"] = "bind"
            m["source"] = "/run/arc/sdcardfs_stub"
            m["options"] = ["bind", "ro"]

    cfg["mounts"] = mounts

    linux_cfg = cfg.setdefault("linux", {})
    linux_cfg.pop("altSyscall", None)

    legacy_binder = {"/dev/binder", "/dev/hwbinder", "/dev/vndbinder"}
    devs = [d for d in linux_cfg.get("devices", []) if d.get("path") not in legacy_binder]
    existing_paths = {d.get("path") for d in devs}

    for major, minor, path in dri_devices:
        if path not in existing_paths:
            devs.append(
                {
                    "path": path,
                    "type": "c",
                    "major": major,
                    "minor": minor,
                    "fileMode": 438,
                    "uid": 0,
                    "gid": 0,
                }
            )
            existing_paths.add(path)

    linux_cfg["devices"] = devs
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return "updated android config.json for mainline binderfs/bpf/DRM"


def patch_udev_and_ui_pre_start(
    rootfs: Path,
    early_modules: list[str],
    drm_wait_paths: list[str],
) -> list[str]:
    """
    Inject device-declared early kernel module loads and DRM readiness waits
    into /etc/init/udev-trigger-early.conf and /usr/share/cros/init/ui-pre-start.
    """
    notes = []
    if not early_modules and not drm_wait_paths:
        return ["no early_modules or drm_wait_paths configured"]

    mod_lines = [f"  modprobe -q {m} || true" for m in early_modules]
    if drm_wait_paths:
        cond = " && ".join(f'[ -e "{p}" ]' for p in drm_wait_paths)
        wait_block = [
            "  _cw_i=0",
            "  while [ $_cw_i -lt 75 ]; do",
            f"    if {cond}; then break; fi",
            "    sleep 0.2",
            "    _cw_i=$((_cw_i + 1))",
            "  done",
            "  echo \"chroma-early: dri=$(ls /dev/dri 2>/dev/null | tr '\\n' ' ') i=${_cw_i}\" > /dev/kmsg || true",
        ]
    else:
        wait_block = []

    begin_mark = "  # BEGIN CHROMAOS EARLY DRM"
    end_mark = "  # END CHROMAOS EARLY DRM"
    snippet = "\n".join([begin_mark, *mod_lines, *wait_block, end_mark])

    udev_conf = rootfs / "etc/init/udev-trigger-early.conf"
    if udev_conf.is_file():
        txt = udev_conf.read_text(encoding="utf-8")
        txt = re.sub(
            r"\n?  # BEGIN CHROMAOS EARLY DRM[\s\S]*?  # END CHROMAOS EARLY DRM\n?",
            "\n",
            txt,
        )
        txt = txt.replace("\nscript\n", f"\nscript\n{snippet}\n", 1)
        udev_conf.write_text(txt, encoding="utf-8")
        notes.append("injected early DRM block into udev-trigger-early.conf")

    ui_pre = rootfs / "usr/share/cros/init/ui-pre-start"
    if ui_pre.is_file():
        txt = ui_pre.read_text(encoding="utf-8")
        txt = re.sub(
            r"\n?# BEGIN CHROMAOS UI DRM[\s\S]*?# END CHROMAOS UI DRM\n?",
            "\n",
            txt,
        )
        if drm_wait_paths:
            cond = " && ".join(f'[ -e "{p}" ]' for p in drm_wait_paths)
            ui_snippet = "\n".join(
                [
                    "",
                    "# BEGIN CHROMAOS UI DRM",
                    "rm -f /var/spool/crash/* 2>/dev/null || true",
                    f"if ! ({cond}); then",
                    *[f"  modprobe -q {m} || true" for m in early_modules],
                    "  _ui_i=0",
                    "  while [ $_ui_i -lt 300 ]; do",
                    f"    if {cond}; then break; fi",
                    "    sleep 0.2",
                    "    _ui_i=$((_ui_i + 1))",
                    "  done",
                    "  udevadm trigger --action=add --settle --subsystem-match=drm --subsystem-match=graphics || true",
                    "fi",
                    "echo \"ui-pre-start: dri=$(ls /dev/dri 2>/dev/null | tr '\\n' ' ')\" > /dev/kmsg || true",
                    "# END CHROMAOS UI DRM",
                    "",
                ]
            )
            txt = txt.rstrip() + "\n" + ui_snippet
            ui_pre.write_text(txt, encoding="utf-8")
            notes.append("injected DRM readiness wait into ui-pre-start")

    return notes


def patch_chrome_flags(
    rootfs: Path,
    add_flags: list[str],
    remove_flags: list[str],
) -> list[str]:
    notes = []
    dev_conf = rootfs / "etc/chrome_dev.conf"
    if dev_conf.is_file():
        lines = [
            ln.strip()
            for ln in dev_conf.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        lines = [ln for ln in lines if ln not in remove_flags]
        for fl in add_flags:
            if fl not in lines:
                lines.append(fl)
        dev_conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        notes.append("updated /etc/chrome_dev.conf")

    ui_ovr = rootfs / "etc/init/ui.override"
    if ui_ovr.is_file():
        txt = ui_ovr.read_text(encoding="utf-8")
        for fl in remove_flags:
            txt = txt.replace(f" {fl}", "").replace(f"{fl} ", "")
        ui_ovr.write_text(txt, encoding="utf-8")
        notes.append("cleaned /etc/init/ui.override")

    return notes


def patch_cras_init(rootfs: Path) -> list[str]:
    """Make CRAS startup scripts safe when cros_config/cpuset paths differ."""
    notes = []
    cras_env = rootfs / "usr/share/cros/init/cras-env.sh"
    if cras_env.is_file():
        txt = cras_env.read_text(encoding="utf-8")
        txt = txt.replace(
            '"$(cros_config /audio/main cras-config-dir)"',
            '"$(cros_config /audio/main cras-config-dir 2>/dev/null || true)"',
        )
        txt = txt.replace(
            '"$(cros_config /audio/main ucm-suffix)"',
            '"$(cros_config /audio/main ucm-suffix 2>/dev/null || true)"',
        )
        txt = txt.replace(
            '"$(cros_config /arc/build-properties product)"',
            '"$(cros_config /arc/build-properties product 2>/dev/null || true)"',
        )
        txt = txt.replace(
            'DSP_CONFIG="--dsp_config=${device_config_dir}/dsp.ini"',
            'if [ -f "${device_config_dir}/dsp.ini" ]; then DSP_CONFIG="--dsp_config=${device_config_dir}/dsp.ini"; else DSP_CONFIG=""; fi',
        )
        cras_env.write_text(txt, encoding="utf-8")
        notes.append("guarded cras-env.sh cros_config calls")

    cras_sh = rootfs / "usr/share/cros/init/cras.sh"
    if cras_sh.is_file():
        txt = cras_sh.read_text(encoding="utf-8")
        old_line = "        -f /sys/fs/cgroup/cpuset/user_space/media/tasks\n"
        if old_line in txt:
            txt = txt.replace(old_line, "")
            marker = "SECOND_MINIJAIL0_ARGS=("
            guard = (
                "if [ -w /sys/fs/cgroup/cpuset/user_space/media/tasks ]; then\n"
                "        FIRST_MINIJAIL0_ARGS+=(-f /sys/fs/cgroup/cpuset/user_space/media/tasks)\n"
                "fi\n\n"
            )
            txt = txt.replace(marker, guard + marker, 1)
            cras_sh.write_text(txt, encoding="utf-8")
            notes.append("guarded cras.sh media cpuset mount")

    return notes
