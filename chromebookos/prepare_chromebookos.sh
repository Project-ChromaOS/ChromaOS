#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CHROMA_ROOT="$(dirname "$SCRIPT_DIR")"
WS_ROOT="$(dirname "$CHROMA_ROOT")"

RECOVERY_BIN="${1:-${RECOVERY_BIN:-$WS_ROOT/chromebookos/recovery/android-desktop_signed_recovery_image.bin}}"
OUT="${2:-${OUT:-/tmp/chromebookos_out}}"
if [[ -z "${DEVICE_DIR:-}" ]]; then
    if [[ -d "$WS_ROOT/device_xiaomi/piano" ]]; then
        DEVICE_DIR="$WS_ROOT/device_xiaomi/piano"
    else
        DEVICE_DIR="$WS_ROOT/device-xiaomi-piano"
    fi
fi
FW_DIR="${FW_DIR:-$WS_ROOT/firmware}"
VULKAN_TURNIP="${VULKAN_TURNIP:-$CHROMA_ROOT/soc/qcom-adreno/state/unencrypted/android/vendor_up/lib64/hw/vulkan.APPLESILICON.so}"
ADB_PUB="${ADB_PUB:-$HOME/.android/adbkey.pub}"

IMG_OUT="$OUT/linux/chromebookos/images"
OVL_OUT="$OUT/linux/chromebookos/overlays"
ESP_OUT="$OUT/esp"
INITRD_ROOT="/tmp/chromebookos_initramfs"

echo "[1/6] Cleaning staging dirs in $OUT..."
rm -rf "$OUT" "$INITRD_ROOT"
mkdir -p "$IMG_OUT" "$ESP_OUT" "$INITRD_ROOT"
for part in system vendor product system_ext; do
    mkdir -p "$OVL_OUT/$part/upper" "$OVL_OUT/$part/work"
done

echo "[2/6] Slicing active partitions from recovery image..."
python3 - <<'PY' "$RECOVERY_BIN" "$IMG_OUT"
import os, struct, sys

rec_path, out_dir = sys.argv[1], sys.argv[2]

def read_gpt(f):
    f.seek(512)
    hdr = f.read(92)
    sig, rev, hsize, crc, rsv, cur_lba, bkup_lba, first_lba, last_lba, guid, part_lba, num_parts, part_sz, part_crc = struct.unpack("<8sIIIIQQQQ16sQIII", hdr)
    assert sig == b"EFI PART", f"bad GPT sig: {sig}"
    f.seek(part_lba * 512)
    parts = {}
    for _ in range(num_parts):
        ent = f.read(part_sz)
        ptype, pguid, first, last, attrs = struct.unpack("<16s16sQQQ", ent[:56])
        if ptype == b"\x00" * 16:
            continue
        name = ent[56:128].decode("utf-16le").rstrip("\x00")
        parts[name] = (first * 512, (last - first + 1) * 512)
    return parts

def read_lp(f, super_off):
    hdr_off = None
    for cand in (4096, 8192, 12288, 16384):
        f.seek(super_off + cand)
        magic = struct.unpack("<I", f.read(4))[0]
        if magic == 0x414C5030:
            hdr_off = super_off + cand
            break
    assert hdr_off is not None, "LpMetadataHeader not found"
    f.seek(hdr_off)
    hdr = f.read(256)
    magic, maj, minv, hdr_sz = struct.unpack("<IHHI", hdr[:12])
    tables_off = hdr_off + hdr_sz
    descs = []
    for i in range(4):
        off, num, esz = struct.unpack("<III", hdr[80 + i*12 : 92 + i*12])
        descs.append((off, num, esz))
    # Table 0: partitions (52 bytes each: 36 name, u32 attr, u32 first_ext, u32 num_ext, u32 group_idx)
    p_off, p_num, p_sz = descs[0]
    e_off, e_num, e_sz = descs[1]
    f.seek(tables_off + e_off)
    extents = []
    for _ in range(e_num):
        eb = f.read(e_sz)
        num_sec, tgt_type, tgt_data, tgt_src = struct.unpack("<QIQI", eb[:24])
        extents.append((num_sec, tgt_type, tgt_data))
    f.seek(tables_off + p_off)
    lp_parts = {}
    for _ in range(p_num):
        pb = f.read(p_sz)
        name = pb[:36].split(b"\x00", 1)[0].decode("ascii")
        attrs, first_ext, num_ext, gidx = struct.unpack("<IIII", pb[36:52])
        lp_parts[name] = extents[first_ext : first_ext + num_ext]
    return lp_parts

def copy_range(fin, out_file, slices):
    with open(out_file, "wb") as fout:
        for off, length in slices:
            fin.seek(off)
            rem = length
            while rem > 0:
                chunk = fin.read(min(rem, 4 * 1024 * 1024))
                if not chunk:
                    raise EOFError("unexpected EOF")
                fout.write(chunk)
                rem -= len(chunk)

with open(rec_path, "rb") as f:
    gpt = read_gpt(f)
    super_off, _ = gpt["super"]
    lp = read_lp(f, super_off)
    for lp_name, out_name in [
        ("system_a", "system.img"),
        ("vendor_a", "vendor.img"),
        ("product_a", "product.img"),
        ("system_ext_a", "system_ext.img"),
    ]:
        exts = lp[lp_name]
        slices = []
        for num_sec, tgt_type, tgt_data in exts:
            assert tgt_type == 0, f"unsupported extent type {tgt_type} on {lp_name}"
            slices.append((super_off + tgt_data * 512, num_sec * 512))
        dst = os.path.join(out_dir, out_name)
        print(f"  slicing {lp_name} -> {dst} ({sum(l for _, l in slices)//(1024*1024)} MiB)")
        copy_range(f, dst, slices)

    for gpt_name, out_name in [("metadata", "metadata.img"), ("persist", "persist.img")]:
        off, length = gpt[gpt_name]
        dst = os.path.join(out_dir, out_name)
        print(f"  slicing {gpt_name} -> {dst} ({length//(1024*1024)} MiB)")
        copy_range(f, dst, [(off, length)])
PY

echo "[3/6] Creating sparse userdata.img (16 GiB ext4) and misc.img (4 MiB)..."
truncate -s 16G "$IMG_OUT/userdata.img"
/usr/sbin/mkfs.ext4 -F -b 4096 -L userdata -O ^metadata_csum_seed "$IMG_OUT/userdata.img" >/dev/null
truncate -s 4M "$IMG_OUT/misc.img"

echo "[4/6] Compiling preinit and keymint-soft..."
aarch64-linux-gnu-gcc -static -O2 "$SCRIPT_DIR/preinit.c" -o "$INITRD_ROOT/init"
chmod 0755 "$INITRD_ROOT/init"

mkdir -p "$OVL_OUT/system_ext/upper/bin/hw" "$OVL_OUT/system_ext/upper/etc/init"
clang --target=aarch64-linux-android35 -ffreestanding -O2 -Wall -Wextra \
    -fno-stack-protector -nostdlib -fuse-ld=lld \
    -Wl,-dynamic-linker,/system/bin/linker64 -Wl,-z,max-page-size=16384 -Wl,--export-dynamic \
    "$SCRIPT_DIR/keymint_soft.c" \
    /tmp/cd_ext/system_a/system/lib64/bootstrap/libc.so \
    /tmp/cd_ext/system_a/system/lib64/bootstrap/libdl.so \
    -o "$OVL_OUT/system_ext/upper/bin/hw/keymint-soft"
chmod 0755 "$OVL_OUT/system_ext/upper/bin/hw/keymint-soft"

echo "[5/6] Staging kernel modules + firmware in initramfs and building overlays..."
mkdir -p "$INITRD_ROOT/dev" "$INITRD_ROOT/proc" "$INITRD_ROOT/sys" "$INITRD_ROOT/tmp" \
         "$INITRD_ROOT/mnt_linux" "$INITRD_ROOT/mnt_ro" "$INITRD_ROOT/newroot" \
         "$INITRD_ROOT/lib/modules/7.4.0-rc6-piano-fydeos" "$INITRD_ROOT/lib/firmware"

cp /tmp/piano_mods/7.4.0-rc6-piano-fydeos/modules.dep "$INITRD_ROOT/lib/modules/7.4.0-rc6-piano-fydeos/"
python3 - <<'PY' /tmp/piano_mods/7.4.0-rc6-piano-fydeos "$INITRD_ROOT/lib/modules/7.4.0-rc6-piano-fydeos"
import os, shutil, sys

src_root, dst_root = sys.argv[1], sys.argv[2]
dep_file = os.path.join(src_root, "modules.dep")
deps = {}
by_name = {}
with open(dep_file) as f:
    for line in f:
        if ":" not in line:
            continue
        mod, dl = line.strip().split(":", 1)
        deps[mod] = [d for d in dl.strip().split() if d]
        base = os.path.basename(mod)
        if base.endswith(".ko"):
            by_name[base[:-3].replace("-", "_")] = mod

wanted = [
    "erofs", "zram", "qrtr_smd", "phy_qcom_eusb2_repeater", "phy_qcom_m31_eusb2",
    "phy_qcom_qmp_combo", "fsa4480", "qcom_q6v5_pas",
    "ucsi_glink", "pmic_glink_altmode", "qcom_battmgr", "xiaomi_mca",
    "dwc3_qcom", "libcomposite", "usb_f_fs", "usb_f_mtp", "usb_f_ptp",
    "usb_f_rndis", "usb_f_acm", "usb_f_ncm", "msm", "spi_geni_qcom",
    "hid_nanosic_wn8030", "ipa", "ath12k_wifi7"
]
copied = set()
def copy_closure(rel):
    if rel in copied:
        return
    copied.add(rel)
    for d in deps.get(rel, []):
        copy_closure(d)
    src = os.path.join(src_root, rel)
    dst = os.path.join(dst_root, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)

for w in wanted:
    rel = by_name.get(w.replace("-", "_"))
    if rel:
        copy_closure(rel)
    else:
        print(f"  note: module {w} not in modules.dep (builtin)")
print(f"  copied {len(copied)} .ko modules into initramfs")
PY

for fwset in common/regulatory wlan/qcom-wcn7860 soc/qcom-sm8750 board/xiaomi-piano; do
    cp -aL "$FW_DIR/$fwset"/. "$INITRD_ROOT/lib/firmware/"
done

echo "  packing initramfs.img (zstd)..."
(cd "$INITRD_ROOT" && find . -print0 | cpio --null -o -H newc --quiet | zstd -12 -T0 -o "$ESP_OUT/initramfs.img")
cp -f "$DEVICE_DIR/kernel/Image" "$ESP_OUT/Image"
cp -f "$DEVICE_DIR/kernel/sm8750-xiaomi-piano-desktop.dtb" "$ESP_OUT/sm8750-xiaomi-piano-desktop.dtb"

cat > "$ESP_OUT/chromebookos.conf" <<'EOF'
title ChromebookOS
version 7.4.0-rc6-piano-fydeos
architecture aa64
linux /chromebookos/Image
initrd /chromebookos/initramfs.img
devicetree /chromebookos/sm8750-xiaomi-piano-desktop.dtb
options acpi=off audit=0 loop.max_part=15 console=tty0 loglevel=6 printk.devkmsg=on init=/init rootwait rw noresume enforcing=0 cpuidle.governor=teo androidboot.hardware=android-desktop androidboot.hardware.platform=android-desktop androidboot.selinux=permissive androidboot.baseband=apq androidboot.boot_source=internal androidboot.serialno=piano001 androidboot.slot_suffix=_a firmware_class.path=/vendor/firmware_mnt/image,/vendor/firmware,/lib/firmware
EOF

echo "[6/6] Writing Android overlays..."
# --- system overlay ---
mkdir -p "$OVL_OUT/system/upper/system/bin"
cp -a /tmp/cd_ext/system_a/system/bin/init "$OVL_OUT/system/upper/system/bin/init"
python3 - <<'PY' "$OVL_OUT/system/upper/system/bin/init"
import sys
p = sys.argv[1]
data = bytearray(open(p, "rb").read())
off = 0x101f48
expected = bytes.fromhex("20008052") # mov w0, #1
actual = bytes(data[off:off+4])
assert actual == expected, f"unexpected instruction at 0x{off:x}: {actual.hex()}"
data[off:off+4] = bytes.fromhex("00008052") # mov w0, #0
open(p, "wb").write(data)
print("  patched system/bin/init selinux_setup enforcing -> permissive (mov w0, #0)")
PY
chmod 0750 "$OVL_OUT/system/upper/system/bin/init"

cp -a /tmp/cd_ext/system_a/system/build.prop "$OVL_OUT/system/upper/system/build.prop"
python3 - <<'PY' "$OVL_OUT/system/upper/system/build.prop"
import sys
p = sys.argv[1]
txt = open(p).read()
overrides = {
    "ro.secure": "0",
    "ro.adb.secure": "0",
    "ro.debuggable": "1",
    "trusty.security_vm.enabled": "0",
}
lines = []
seen = set()
for line in txt.splitlines():
    k = line.split("=", 1)[0] if "=" in line else ""
    if k in overrides:
        lines.append(f"{k}={overrides[k]}")
        seen.add(k)
    else:
        lines.append(line)
for k, v in overrides.items():
    if k not in seen:
        lines.append(f"{k}={v}")
open(p, "w").write("\n".join(lines) + "\n")
PY
chmod 0644 "$OVL_OUT/system/upper/system/build.prop"

# --- system_ext overlay ---
cat > "$OVL_OUT/system_ext/upper/etc/init/keymint-soft.rc" <<'EOF'
service keymint_soft /system_ext/bin/hw/keymint-soft
    class early_hal
    user root
    group root system drmrpc
    stdio_to_kmsg
EOF
for rc in desktop-trusty_security_vm_launcher.rc \
          android.hardware.security.keymint-service.desktop_trusty_system_vm.rc \
          rpmb_dev.desktop.system.rc; do
    printf "# disabled for piano bring-up\n" > "$OVL_OUT/system_ext/upper/etc/init/$rc"
    chmod 0644 "$OVL_OUT/system_ext/upper/etc/init/$rc"
done
chmod 0644 "$OVL_OUT/system_ext/upper/etc/init/keymint-soft.rc"

# --- product overlay (adb_keys) ---
mkdir -p "$OVL_OUT/product/upper/etc/security"
if [ -f "$ADB_PUB" ]; then
    cp -f "$ADB_PUB" "$OVL_OUT/product/upper/etc/security/adb_keys"
    chmod 0644 "$OVL_OUT/product/upper/etc/security/adb_keys"
fi

# --- vendor overlay ---
mkdir -p "$OVL_OUT/vendor/upper/etc/init" \
         "$OVL_OUT/vendor/upper/etc/vintf/manifest" \
         "$OVL_OUT/vendor/upper/lib64/hw" \
         "$OVL_OUT/vendor/upper/bin" \
         "$OVL_OUT/vendor/upper/touchd" \
         "$OVL_OUT/vendor/upper/firmware"

cp -aL "$INITRD_ROOT/lib/firmware/." "$OVL_OUT/vendor/upper/firmware/"
cp -f "$VULKAN_TURNIP" "$OVL_OUT/vendor/upper/lib64/hw/vulkan.adreno.so"
chmod 0644 "$OVL_OUT/vendor/upper/lib64/hw/vulkan.adreno.so"

cp -f /usr/aarch64-linux-gnu/lib/ld-linux-aarch64.so.1 "$OVL_OUT/vendor/upper/touchd/ld-linux-aarch64.so.1"
cp -f /usr/aarch64-linux-gnu/lib/libc.so.6 "$OVL_OUT/vendor/upper/touchd/libc.so.6"
cp -f "$DEVICE_DIR/rootfs-overlay/usr/sbin/piano-touchd" "$OVL_OUT/vendor/upper/touchd/piano-touchd"
chmod 0755 "$OVL_OUT/vendor/upper/touchd/"*

cp -a /tmp/cd_ext/vendor_a/build.prop "$OVL_OUT/vendor/upper/build.prop"
python3 - <<'PY' "$OVL_OUT/vendor/upper/build.prop"
import sys
p = sys.argv[1]
txt = open(p).read()
overrides = {
    "ro.adb.secure": "0",
    "ro.hardware.keystore": "soft",
    "ro.hardware.gatekeeper": "none",
    "vendor.usb.use_gadget_hal": "0",
    "vendor.usb.controller": "a600000.usb",
    "vendor.hwc.backend_override": "generic",
    "vendor.gralloc.use_dma_buf_heaps": "1",
    "vendor.gralloc.disable_ubwc": "1",
    "ro.sf.lcd_density": "320",
    "ro.vendor.adbd.unsafe": "1",
}
lines = []
seen = set()
for line in txt.splitlines():
    k = line.split("=", 1)[0] if "=" in line else ""
    if k in overrides:
        lines.append(f"{k}={overrides[k]}")
        seen.add(k)
    else:
        lines.append(line)
for k, v in overrides.items():
    if k not in seen:
        lines.append(f"{k}={v}")
open(p, "w").write("\n".join(lines) + "\n")
PY
chmod 0644 "$OVL_OUT/vendor/upper/build.prop"

cat > "$OVL_OUT/vendor/upper/etc/fstab.android-desktop" <<'EOF'
/dev/block/loop4   /metadata             ext4  noatime,nosuid,nodev,discard,data=journal,commit=1  wait,first_stage_mount,check
/dev/block/loop5   /data                 ext4  rw,nodev,noatime,nosuid                             wait,check,quota,latemount,reservedsize=128M
/dev/block/loop6   /mnt/vendor/persist   ext4  noatime,nosuid,nodev,barrier=1                      wait
/dev/block/loop7   /misc                 emmc  defaults                                            defaults
/dev/block/zram0   none                  swap  defaults                                            zramsize=150%
EOF
chmod 0644 "$OVL_OUT/vendor/upper/etc/fstab.android-desktop"

cat > "$OVL_OUT/vendor/upper/bin/piano_early.sh" <<'EOF'
#!/vendor/bin/sh
UDC="a600000.usb"
if [ -r /vendor/etc/piano_udc ]; then
    read -r UDC < /vendor/etc/piano_udc
fi
setprop vendor.usb.controller "$UDC"
setprop sys.usb.controller "$UDC"
EOF
chmod 0755 "$OVL_OUT/vendor/upper/bin/piano_early.sh"

cat > "$OVL_OUT/vendor/upper/etc/init/init.piano.rc" <<'EOF'
on early-init
    symlink /dev/dma_heap/system /dev/dma_heap/qcom,system
    exec u:r:init:s0 -- /vendor/bin/piano_early.sh
    setprop vendor.all.modules.ready 1
    setprop ro.vendor.adbd.unsafe 1

on init
    chmod 0666 /dev/nvt-thp-spi1.0
    chmod 0666 /dev/uinput

on boot
    setprop ro.vendor.adbd.unsafe 1
    setprop service.adb.listen_addrs ""
    setprop sys.usb.configfs 1
    setprop persist.sys.usb.config adb
    setprop sys.usb.config adb
    start adbd
    start piano_touchd

service piano_touchd /vendor/touchd/ld-linux-aarch64.so.1 --library-path /vendor/touchd /vendor/touchd/piano-touchd input --seconds 0
    class main
    user root
    group root input graphics
    stdio_to_kmsg
EOF
chmod 0644 "$OVL_OUT/vendor/upper/etc/init/init.piano.rc"

for rc in android.hardware.gatekeeper-service.trusty.rc \
          android.hardware.security.secretkeeper.trusty.desktop.rc \
          trusty_vm_cid.rc \
          init.adbd-killer.rc \
          adb-usb-bridge-service.rc; do
    printf "# disabled for piano bring-up\n" > "$OVL_OUT/vendor/upper/etc/init/$rc"
    chmod 0644 "$OVL_OUT/vendor/upper/etc/init/$rc"
done

for xml in android.hardware.gatekeeper-service.trusty.xml \
           android.hardware.security.secretkeeper.trusty.xml; do
    printf '<manifest version="9.0" type="device"/>\n' > "$OVL_OUT/vendor/upper/etc/vintf/manifest/$xml"
    chmod 0644 "$OVL_OUT/vendor/upper/etc/vintf/manifest/$xml"
done

echo "DONE! Output summary:"
ls -lh "$ESP_OUT"
ls -lh "$IMG_OUT"
