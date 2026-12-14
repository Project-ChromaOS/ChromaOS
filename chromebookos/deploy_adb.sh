#!/usr/bin/env bash
set -euo pipefail

SERIAL="${SERIAL:-}"
OUT_DIR="${OUT_DIR:-/tmp/chromebookos_out}"
LINUX_PART="${LINUX_PART:-/dev/block/sda38}"
ESP_PART="${ESP_PART:-/dev/block/sda35}"
USERDATA_SIZE="${USERDATA_SIZE:-16G}"
SET_DEFAULT="${SET_DEFAULT:-0}"

usage() {
    cat <<'EOF'
Usage: deploy_adb.sh [options]

Options:
  --serial SERIAL         ADB device serial or ip:port (optional if 1 device)
  --out DIR               Staging output directory (default: /tmp/chromebookos_out)
  --linux-part DEV        Target ext4 partition for images/overlays (default: /dev/block/sda38)
  --esp-part DEV          Target FAT32 ESP partition (default: /dev/block/sda35)
  --userdata-size SIZE    Sparse userdata.img size (default: 16G)
  --set-default           Set chromebookos as default in loader/loader.conf
  -h, --help              Show this help
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --serial) SERIAL="${2:?missing serial}"; shift 2 ;;
        --out) OUT_DIR="${2:?missing out}"; shift 2 ;;
        --linux-part) LINUX_PART="${2:?missing linux-part}"; shift 2 ;;
        --esp-part) ESP_PART="${2:?missing esp-part}"; shift 2 ;;
        --userdata-size) USERDATA_SIZE="${2:?missing userdata-size}"; shift 2 ;;
        --set-default) SET_DEFAULT=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

run_adb() {
    if [[ -n "$SERIAL" ]]; then
        adb -s "$SERIAL" "$@"
    else
        adb "$@"
    fi
}

echo "[1/4] Mounting $LINUX_PART and pushing partition images..."
run_adb shell "mkdir -p /tmp/lnx /tmp/esp_cur; (mount | grep -q '$LINUX_PART' || mount -t ext4 $LINUX_PART /tmp/lnx); mkdir -p /tmp/lnx/chromebookos/images"

for img in system.img vendor.img product.img system_ext.img metadata.img persist.img; do
    src="$OUT_DIR/linux/chromebookos/images/$img"
    [[ -f "$src" ]] || { echo "ERROR: Missing image: $src" >&2; exit 1; }
    echo "  pushing $img..."
    run_adb push "$src" "/tmp/lnx/chromebookos/images/$img"
done

echo "[2/4] Creating sparse userdata.img ($USERDATA_SIZE ext4) and misc.img (4M) on device..."
run_adb shell "rm -f /tmp/lnx/chromebookos/images/userdata.img /tmp/lnx/chromebookos/images/misc.img && truncate -s $USERDATA_SIZE /tmp/lnx/chromebookos/images/userdata.img && mkfs.ext4 -F -b 4096 -L userdata /tmp/lnx/chromebookos/images/userdata.img && truncate -s 4M /tmp/lnx/chromebookos/images/misc.img"

echo "[3/4] Pushing and extracting overlays.tar..."
[[ -f "$OUT_DIR/overlays.tar" ]] || { echo "ERROR: Missing $OUT_DIR/overlays.tar" >&2; exit 1; }
run_adb push "$OUT_DIR/overlays.tar" "/tmp/lnx/chromebookos/overlays.tar"
run_adb shell "rm -rf /tmp/lnx/chromebookos/overlays && tar -xf /tmp/lnx/chromebookos/overlays.tar -C /tmp/lnx/chromebookos && rm -f /tmp/lnx/chromebookos/overlays.tar && ls -lh /tmp/lnx/chromebookos/images"

echo "[4/4] Installing /chromebookos + BLS entry onto ESP ($ESP_PART)..."
run_adb shell "(mount | grep -q '$ESP_PART' || mount -t vfat $ESP_PART /tmp/esp_cur); mkdir -p /tmp/esp_cur/chromebookos /tmp/esp_cur/loader/entries"
run_adb push "$OUT_DIR/esp/Image" "/tmp/esp_cur/chromebookos/Image"
run_adb push "$OUT_DIR/esp/sm8750-xiaomi-piano-desktop.dtb" "/tmp/esp_cur/chromebookos/sm8750-xiaomi-piano-desktop.dtb"
run_adb push "$OUT_DIR/esp/initramfs.img" "/tmp/esp_cur/chromebookos/initramfs.img"
run_adb push "$OUT_DIR/esp/chromebookos.conf" "/tmp/esp_cur/loader/entries/chromebookos.conf"

if [[ "$SET_DEFAULT" -eq 1 ]]; then
    run_adb shell "printf 'default chromebookos\ntimeout 10\n' > /tmp/esp_cur/loader/loader.conf"
fi
run_adb shell "df -h /tmp/esp_cur /tmp/lnx && ls -la /tmp/esp_cur/chromebookos /tmp/esp_cur/loader/entries"
run_adb shell "sync && umount /tmp/esp_cur && umount /tmp/lnx"
echo "DEPLOY COMPLETE!"
