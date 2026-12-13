$ErrorActionPreference = "Stop"
$Dev = "e0a5f9a2"
$WslOut = "\\wsl.localhost\piano-unixnu\tmp\chromebookos_out"

function Invoke-Adb {
    param([Parameter(ValueFromRemainingArguments=$true)][string[]]$ArgsList)
    & adb -s $Dev @ArgsList
    if ($LASTEXITCODE -ne 0) {
        throw "adb $($ArgsList -join ' ') failed with exit code $LASTEXITCODE"
    }
}

Write-Host "[1/4] Mounting sda38 (linux) and pushing partition images..."
Invoke-Adb shell "mkdir -p /tmp/lnx /tmp/esp_cur; (mount | grep -q '/dev/block/sda38' || mount -t ext4 /dev/block/sda38 /tmp/lnx); mkdir -p /tmp/lnx/chromebookos/images"

foreach ($img in @("system.img", "vendor.img", "product.img", "system_ext.img", "metadata.img", "persist.img")) {
    Write-Host "  pushing $img..."
    Invoke-Adb push "$WslOut\linux\chromebookos\images\$img" "/tmp/lnx/chromebookos/images/$img"
}

Write-Host "[2/4] Creating sparse userdata.img (16G ext4) and misc.img (4M) on tablet..."
Invoke-Adb shell "rm -f /tmp/lnx/chromebookos/images/userdata.img /tmp/lnx/chromebookos/images/misc.img && truncate -s 16G /tmp/lnx/chromebookos/images/userdata.img && mkfs.ext4 -F -b 4096 -L userdata /tmp/lnx/chromebookos/images/userdata.img && truncate -s 4M /tmp/lnx/chromebookos/images/misc.img"

Write-Host "[3/4] Pushing and extracting overlays.tar..."
Invoke-Adb push "$WslOut\overlays.tar" "/tmp/lnx/chromebookos/overlays.tar"
Invoke-Adb shell "rm -rf /tmp/lnx/chromebookos/overlays && tar -xf /tmp/lnx/chromebookos/overlays.tar -C /tmp/lnx/chromebookos && rm -f /tmp/lnx/chromebookos/overlays.tar && ls -lh /tmp/lnx/chromebookos/images"

Write-Host "[4/4] Installing /chromebookos + BLS entry onto ESP (sda35)..."
Invoke-Adb shell "(mount | grep -q '/dev/block/sda35' || mount -t vfat /dev/block/sda35 /tmp/esp_cur); mkdir -p /tmp/esp_cur/chromebookos /tmp/esp_cur/loader/entries"
Invoke-Adb push "$WslOut\esp\Image" "/tmp/esp_cur/chromebookos/Image"
Invoke-Adb push "$WslOut\esp\sm8750-xiaomi-piano-desktop.dtb" "/tmp/esp_cur/chromebookos/sm8750-xiaomi-piano-desktop.dtb"
Invoke-Adb push "$WslOut\esp\initramfs.img" "/tmp/esp_cur/chromebookos/initramfs.img"
Invoke-Adb push "$WslOut\esp\chromebookos.conf" "/tmp/esp_cur/loader/entries/chromebookos.conf"

# Keep existing loader.conf entries intact, set default chromebookos for testing
Invoke-Adb shell "printf 'default chromebookos\ntimeout 10\n' > /tmp/esp_cur/loader/loader.conf && df -h /tmp/esp_cur /tmp/lnx && ls -la /tmp/esp_cur/chromebookos /tmp/esp_cur/loader/entries"
Invoke-Adb shell "sync && umount /tmp/esp_cur && umount /tmp/lnx"
Write-Host "DEPLOY COMPLETE!"
