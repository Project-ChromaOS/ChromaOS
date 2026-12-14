#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
OUT="${1:-${OUT:-/tmp/chromebookos_out}}"
SYS_MOUNT="${SYS_MOUNT:-/tmp/cd_ext/system_a}"
INITRD_ROOT="${INITRD_ROOT:-/tmp/chromebookos_initramfs}"
CC_ANDROID="${CC_ANDROID:-clang}"
OVL_OUT="$OUT/linux/chromebookos/overlays"

if ! command -v "$CC_ANDROID" >/dev/null 2>&1; then
    echo "ERROR: Android target compiler '$CC_ANDROID' not found (set CC_ANDROID=...)" >&2
    exit 1
fi

echo "[1/3] Compiling keymint-soft and bootcontrol-soft..."
rm -f "$OVL_OUT/system_ext/upper/bin/hw/keymint-soft"
mkdir -p "$OVL_OUT/system_ext/upper/bin/hw" "$OVL_OUT/system_ext/upper/etc/init" \
         "$OVL_OUT/vendor/upper/bin/hw" "$OVL_OUT/vendor/upper/lib64" \
         "$OVL_OUT/system/upper/system/etc/init" \
         "$OVL_OUT/system/upper/system/bin"

aarch64-linux-gnu-gcc -static -O2 -Wall -Wextra \
    "$SCRIPT_DIR/netbpfload_piano.c" \
    -o "$OVL_OUT/system/upper/system/bin/netbpfload_piano"
chmod 0755 "$OVL_OUT/system/upper/system/bin/netbpfload_piano"

"$CC_ANDROID" --target=aarch64-linux-android35 -ffreestanding -O2 -Wall -Wextra \
    -fno-stack-protector -nostdlib -fuse-ld=lld \
    -Wl,-dynamic-linker,/system/bin/linker64 -Wl,-z,max-page-size=16384 -Wl,--export-dynamic \
    "$SCRIPT_DIR/keymint_soft.c" \
    "$SYS_MOUNT/system/lib64/bootstrap/libc.so" \
    "$SYS_MOUNT/system/lib64/bootstrap/libdl.so" \
    -o "$OVL_OUT/system_ext/upper/bin/hw/android.hardware.security.keymint-service.trusty_system_vm"
chmod 0755 "$OVL_OUT/system_ext/upper/bin/hw/android.hardware.security.keymint-service.trusty_system_vm"

"$CC_ANDROID" --target=aarch64-linux-android35 -ffreestanding -O2 -Wall -Wextra \
    -fno-stack-protector -nostdlib -fuse-ld=lld \
    -Wl,-dynamic-linker,/system/bin/linker64 -Wl,-z,max-page-size=16384 -Wl,--export-dynamic \
    "$SCRIPT_DIR/bootcontrol_soft.c" \
    "$SYS_MOUNT/system/lib64/bootstrap/libc.so" \
    "$SYS_MOUNT/system/lib64/bootstrap/libdl.so" \
    -o "$OVL_OUT/vendor/upper/bin/hw/android.hardware.boot-service.android-desktop"
chmod 0755 "$OVL_OUT/vendor/upper/bin/hw/android.hardware.boot-service.android-desktop"

"$CC_ANDROID" --target=aarch64-linux-android35 -shared -fPIC -O2 -Wall -Wextra -Werror \
    -nostdlib -fuse-ld=lld -Wl,-z,max-page-size=16384 \
    "$SCRIPT_DIR/stub_ipc.c" \
    -o "$OVL_OUT/vendor/upper/lib64/libagmipcservice.so"
cp "$OVL_OUT/vendor/upper/lib64/libagmipcservice.so" \
   "$OVL_OUT/vendor/upper/lib64/libpalipcservice.so"
cp "$OVL_OUT/vendor/upper/lib64/libagmipcservice.so" \
   "$OVL_OUT/vendor/upper/lib64/libpaleventnotifier.so"
chmod 0644 "$OVL_OUT/vendor/upper/lib64/libagmipcservice.so" \
           "$OVL_OUT/vendor/upper/lib64/libpalipcservice.so" \
           "$OVL_OUT/vendor/upper/lib64/libpaleventnotifier.so"

echo "[2/3] Updating RC files and overlays..."

cat > "$OVL_OUT/vendor/upper/bin/detect_resolution.sh" <<'EOF'
#!/vendor/bin/sh

for p in /sys/class/drm/card1-DSI-1/modes /sys/class/drm/card0-eDP-1/modes; do
    if [ -f "$p" ]; then
        read -r RES < "$p"
        setprop vendor.display.resolution "$RES"
        exit 0
    fi
done
EOF
chmod 0755 "$OVL_OUT/vendor/upper/bin/detect_resolution.sh"

python3 - <<'PY' "$OVL_OUT/vendor/upper/build.prop"
import sys
p = sys.argv[1]
with open(p, "r") as f:
    lines = f.read().splitlines()
overrides = {
    "debug.renderengine.backend": "skiaglthreaded",
    "debug.renderengine.vulkan": "false",
    "debug.renderengine.graphite_desktop_optin": "false",
    "vendor.hwc.drm.device": "/dev/dri/card1",
    "vendor.audio.dras.default_nothing": "1",
}
seen = set()
out = []
for line in lines:
    k = line.split("=", 1)[0] if "=" in line and not line.lstrip().startswith("#") else None
    if k in overrides:
        if k not in seen:
            out.append(f"{k}={overrides[k]}")
            seen.add(k)
    else:
        out.append(line)
for k, v in overrides.items():
    if k not in seen:
        out.append(f"{k}={v}")
with open(p, "w") as f:
    f.write("\n".join(out) + "\n")
PY
chmod 0644 "$OVL_OUT/vendor/upper/build.prop"
cat > "$OVL_OUT/system_ext/upper/etc/init/keymint-soft.rc" <<'EOF'
service keymint_soft /system_ext/bin/hw/android.hardware.security.keymint-service.trusty_system_vm
    class early_hal
    user root
    group root system drmrpc
    seclabel u:r:hal_keymint_system:s0
    stdio_to_kmsg
EOF
chmod 0644 "$OVL_OUT/system_ext/upper/etc/init/keymint-soft.rc"

cat > "$OVL_OUT/vendor/upper/etc/init/android.hardware.boot-service.android-desktop.rc" <<'EOF'
service vendor.boot-default /vendor/bin/hw/android.hardware.boot-service.android-desktop
    class early_hal
    user root
    group root ap_firmware system
    seclabel u:r:hal_bootctl_default:s0
    stdio_to_kmsg
EOF
chmod 0644 "$OVL_OUT/vendor/upper/etc/init/android.hardware.boot-service.android-desktop.rc"

for rc in gscd.rc gscutil.rc gscutil-executor.rc; do
    printf "# disabled for piano bring-up\n" > "$OVL_OUT/system/upper/system/etc/init/$rc"
    chmod 0644 "$OVL_OUT/system/upper/system/etc/init/$rc"
done

mkdir -p "$OVL_OUT/vendor/upper/etc/vintf/manifest"
printf '<manifest version="9.0" type="device"/>\n' > "$OVL_OUT/vendor/upper/etc/vintf/manifest/android.hardware.weaver-service.android-desktop.xml"
chmod 0644 "$OVL_OUT/vendor/upper/etc/vintf/manifest/android.hardware.weaver-service.android-desktop.xml"

cat > "$OVL_OUT/system/upper/system/etc/init/netbpfload.rc" <<'EOF'
# 2026 3 37 1 0 # 26q3 sdk/api level 37.1 - Android 17 QPR1
on load-bpf-programs
    write /proc/sys/kernel/kptr_restrict 1
    exec_start bpfloader_piano
    wait_for_prop bpf.progs_loaded 1
    write /proc/sys/kernel/kptr_restrict 2
    exec_start netd1shot
    start netd

service bpfloader_piano /system/bin/netbpfload_piano
    disabled
    capabilities CHOWN SYS_ADMIN NET_ADMIN SYSLOG SYS_PTRACE DAC_OVERRIDE DAC_READ_SEARCH
    group root graphics network_stack net_admin net_bw_acct net_bw_stats net_raw system
    user root
    seclabel u:r:bpfloader:s0
    file /dev/kmsg w
    rlimit memlock 1073741824 1073741824
    oneshot
    reboot_on_failure reboot,bpfloader-failed

service bpfloader /system/bin/false
    disabled
    user root
    oneshot
    updatable
EOF
chmod 0644 "$OVL_OUT/system/upper/system/etc/init/netbpfload.rc"

cat > "$OVL_OUT/vendor/upper/etc/init/init.piano.rc" <<'EOF'
on early-init
    export TU_DEBUG noubwc
    restorecon /system/bin/init
    restorecon /system/bin/netbpfload_piano
    restorecon /system/build.prop
    restorecon_recursive /system/etc/init
    restorecon /system_ext/bin/hw/android.hardware.security.keymint-service.trusty_system_vm
    restorecon_recursive /system_ext/etc/init
    restorecon /product/etc/security/adb_keys
    restorecon /vendor/build.prop
    restorecon /vendor/bin/piano_early.sh
    restorecon /vendor/bin/detect_resolution.sh
    restorecon /vendor/bin/hw/android.hardware.boot-service.android-desktop
    restorecon /vendor/lib64/libagmipcservice.so
    restorecon /vendor/lib64/libpalipcservice.so
    restorecon /vendor/lib64/libpaleventnotifier.so
    restorecon /vendor/lib64/hw/vulkan.adreno.so
    restorecon /vendor/etc/fstab.android-desktop
    restorecon_recursive /vendor/etc/init
    restorecon_recursive /vendor/etc/vintf
    restorecon_recursive /vendor/firmware
    restorecon_recursive /vendor/touchd
    symlink /dev/dma_heap/system /dev/dma_heap/qcom,system
    exec u:r:init:s0 -- /vendor/bin/piano_early.sh
    setprop vendor.all.modules.ready 1
    setprop ro.vendor.adbd.unsafe 1
    setprop debug.renderengine.backend skiaglthreaded
    setprop debug.renderengine.vulkan false
    setprop debug.renderengine.graphite_desktop_optin false
    setprop vendor.hwc.drm.device /dev/dri/card1
    setprop vendor.audio.dras.default_nothing 1

on init
    chmod 0666 /dev/nvt-thp-spi1.0
    chmod 0666 /dev/uinput
    symlink /dev/null /dev/wlan

on post-fs-data
    stop keystore2
    exec u:r:su:s0 root root -- /system/bin/sh -c "rm -rf /data/system_de/0/spblob/* /data/misc/keystore/* /data/system/locksettings.db*"
    start keystore2

on zygote-start
    mount tmpfs tmpfs /mnt/user nodev noexec nosuid mode=0755,uid=0,gid=0
    mkdir /mnt/user/0 0755 root root
    mkdir /mnt/user/0/self 0755 root root
    mkdir /mnt/user/0/emulated 0755 root root
    mkdir /mnt/user/0/emulated/0 0755 root root
    mount none /mnt/user/0 /storage bind rec
    mount tmpfs tmpfs /mnt/pass_through nodev noexec nosuid mode=0700,uid=0,gid=0
    mkdir /mnt/pass_through/0 0710 root media_rw
    mkdir /mnt/pass_through/0/emulated 0755 media_rw media_rw
    mkdir /mnt/pass_through/10 0710 root media_rw
    mkdir /mnt/pass_through/10/emulated 0755 media_rw media_rw
    mount tmpfs tmpfs /mnt/runtime nodev noexec nosuid mode=0700,uid=0,gid=0
    mkdir /mnt/runtime/default 0755 root root
    mkdir /mnt/runtime/default/self 0755 root root
    symlink /mnt/user/0/primary /mnt/runtime/default/self/primary
    mkdir /mnt/runtime/full 0755 root root
    mkdir /mnt/runtime/read 0755 root root
    mkdir /mnt/runtime/write 0755 root root

on boot
    setprop ro.vendor.adbd.unsafe 1
    setprop service.adb.listen_addrs ""
    setprop sys.usb.configfs 1
    setprop persist.sys.usb.config adb
    setprop sys.usb.config adb
    start adbd
    start piano_touchd

service piano_touchd /vendor/touchd/ld-linux-aarch64.so.1 --library-path /vendor/touchd /vendor/touchd/piano-touchd input --seconds 0
    class core
    user root
    group root input graphics
    seclabel u:r:su:s0
    stdio_to_kmsg
EOF
chmod 0644 "$OVL_OUT/vendor/upper/etc/init/init.piano.rc"

tar -cf "$OUT/overlays.tar" -C "$OUT/linux/chromebookos" overlays

echo "[3/3] Rebuilding initramfs.img + chromebookos.conf..."
ESP_OUT="$OUT/esp" INITRD_ROOT="$INITRD_ROOT" bash "$SCRIPT_DIR/rebuild_initrd.sh"
ls -lh "$OUT/overlays.tar" "$OUT/esp/initramfs.img"
