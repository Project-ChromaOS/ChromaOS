param(
    [string]$Serial = "",
    [string]$OutDir = "\\wsl.localhost\piano-unixnu\tmp\chromebookos_out",
    [string]$LinuxPart = "/dev/block/sda38",
    [string]$EspPart = "/dev/block/sda35",
    [string]$UserdataSize = "16G",
    [switch]$SetDefault
)

$ErrorActionPreference = "Stop"

function Invoke-Adb {
    param([Parameter(ValueFromRemainingArguments=$true)][string[]]$ArgsList)
    if ($Serial) {
        & adb -s $Serial @ArgsList
    } else {
        & adb @ArgsList
    }
    if ($LASTEXITCODE -ne 0) {
        throw "adb $($ArgsList -join ' ') failed with exit code $LASTEXITCODE"
    }
}

Write-Host "[1/4] Mounting $LinuxPart and pushing partition images..."
Invoke-Adb shell "mkdir -p /tmp/lnx /tmp/esp_cur; (mount | grep -q '$LinuxPart' || mount -t ext4 $LinuxPart /tmp/lnx); mkdir -p /tmp/lnx/chromebookos/images"

foreach ($img in @("system.img", "vendor.img", "product.img", "system_ext.img", "metadata.img", "persist.img")) {
    $src = Join-Path $OutDir "linux\chromebookos\images\$img"
    if (-not (Test-Path $src)) {
        throw "Missing image: $src"
    }
    Write-Host "  pushing $img..."
    Invoke-Adb push $src "/tmp/lnx/chromebookos/images/$img"
}

Write-Host "[2/4] Creating sparse userdata.img ($UserdataSize ext4) and misc.img (4M) on device..."
Invoke-Adb shell "rm -f /tmp/lnx/chromebookos/images/userdata.img /tmp/lnx/chromebookos/images/misc.img && truncate -s $UserdataSize /tmp/lnx/chromebookos/images/userdata.img && mkfs.ext4 -F -b 4096 -L userdata /tmp/lnx/chromebookos/images/userdata.img && truncate -s 4M /tmp/lnx/chromebookos/images/misc.img"

Write-Host "[3/4] Pushing and extracting overlays.tar..."
$ovlTar = Join-Path $OutDir "overlays.tar"
if (-not (Test-Path $ovlTar)) {
    throw "Missing overlays archive: $ovlTar"
}
Invoke-Adb push $ovlTar "/tmp/lnx/chromebookos/overlays.tar"
Invoke-Adb shell "rm -rf /tmp/lnx/chromebookos/overlays && tar -xf /tmp/lnx/chromebookos/overlays.tar -C /tmp/lnx/chromebookos && rm -f /tmp/lnx/chromebookos/overlays.tar && ls -lh /tmp/lnx/chromebookos/images"

Write-Host "[4/4] Installing /chromebookos + BLS entry onto ESP ($EspPart)..."
Invoke-Adb shell "(mount | grep -q '$EspPart' || mount -t vfat $EspPart /tmp/esp_cur); mkdir -p /tmp/esp_cur/chromebookos /tmp/esp_cur/loader/entries"
Invoke-Adb push (Join-Path $OutDir "esp\Image") "/tmp/esp_cur/chromebookos/Image"
Invoke-Adb push (Join-Path $OutDir "esp\sm8750-xiaomi-piano-desktop.dtb") "/tmp/esp_cur/chromebookos/sm8750-xiaomi-piano-desktop.dtb"
Invoke-Adb push (Join-Path $OutDir "esp\initramfs.img") "/tmp/esp_cur/chromebookos/initramfs.img"
Invoke-Adb push (Join-Path $OutDir "esp\chromebookos.conf") "/tmp/esp_cur/loader/entries/chromebookos.conf"

if ($SetDefault) {
    Invoke-Adb shell "printf 'default chromebookos\ntimeout 10\n' > /tmp/esp_cur/loader/loader.conf"
}
Invoke-Adb shell "df -h /tmp/esp_cur /tmp/lnx && ls -la /tmp/esp_cur/chromebookos /tmp/esp_cur/loader/entries"
Invoke-Adb shell "sync && umount /tmp/esp_cur && umount /tmp/lnx"
Write-Host "DEPLOY COMPLETE!"
