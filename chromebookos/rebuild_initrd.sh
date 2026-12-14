#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
INITRD_ROOT="${INITRD_ROOT:-/tmp/chromebookos_initramfs}"
ESP_OUT="${ESP_OUT:-/tmp/chromebookos_out/esp}"

KVER="${KVER:-7.4.0-rc6-ChromaOS}"
MODS_DIR="${MODS_DIR:-/tmp/piano_mods/$KVER}"
rm -rf "$INITRD_ROOT/lib/modules"
mkdir -p "$INITRD_ROOT/lib/modules/$KVER"

aarch64-linux-gnu-gcc -static -O2 -Wall -Wextra -Werror \
    -DKMOD_BASE="\"/lib/modules/$KVER\"" \
    "$SCRIPT_DIR/preinit.c" -o "$INITRD_ROOT/init"
chmod 0755 "$INITRD_ROOT/init"

python3 - <<'PY' "$MODS_DIR" "$INITRD_ROOT/lib/modules/$KVER"
import os, shutil, sys
src_root, dst_root = sys.argv[1], sys.argv[2]
shutil.copy2(os.path.join(src_root, "modules.dep"), os.path.join(dst_root, "modules.dep"))
deps, by_name = {}, {}
with open(os.path.join(src_root, "modules.dep")) as f:
    for line in f:
        if ":" not in line:
            continue
        m, dl = line.strip().split(":", 1)
        deps[m] = [d for d in dl.strip().split() if d]
        b = os.path.basename(m)
        if b.endswith(".ko"):
            by_name[b[:-3].replace("-", "_")] = m
wanted = [
    "erofs", "zram", "qrtr_smd", "qrtr_mhi", "phy_qcom_eusb2_repeater", "phy_qcom_m31_eusb2",
    "phy_qcom_qmp_combo", "fsa4480", "qcom_q6v5_pas",
    "ucsi_glink", "qcom_pd_mapper", "qcom_pon", "qcom_vadc_common", "qcom_spmi_adc5", "qcom_spmi_adc5_gen3", "qcom_usb_vbus_regulator", "pmic_glink_altmode", "qcom_battmgr", "xiaomi_mca",
    "dwc3_qcom", "libcomposite", "usb_f_fs", "usb_f_mtp", "usb_f_ptp",
    "usb_f_rndis", "usb_f_acm", "usb_f_ncm", "msm", "spi_geni_qcom",
    "hid_nanosic_wn8030", "ipa", "pci_pwrctrl_pwrseq", "ath12k_wifi7",
    "dummy", "xfrm_algo", "xfrm_interface", "xfrm_user", "esp4", "esp6",
    "nf_defrag_ipv4", "nf_defrag_ipv6", "nf_conntrack", "nf_conntrack_netlink",
    "nf_nat", "nf_tables", "nft_compat", "nf_log_syslog", "nfnetlink_log", "nfnetlink_queue",
    "nf_reject_ipv4", "nf_reject_ipv6", "nf_socket_ipv4", "nf_socket_ipv6",
    "nf_tproxy_ipv4", "nf_tproxy_ipv6",
    "ipt_REJECT", "ip6t_REJECT", "ipt_rpfilter", "ip6t_rpfilter",
    "iptable_nat", "ip6table_nat", "ipt_ah", "ip6t_ah",
    "xt_CLASSIFY", "xt_CT", "xt_DSCP", "xt_HL", "xt_IDLETIMER", "xt_LOG",
    "xt_MASQUERADE", "xt_NETMAP", "xt_NFLOG", "xt_NFQUEUE", "xt_RATEEST",
    "xt_REDIRECT", "xt_TCPMSS", "xt_TPROXY", "xt_addrtype", "xt_bpf",
    "xt_comment", "xt_connbytes", "xt_connlimit", "xt_connmark",
    "xt_conntrack", "xt_dscp", "xt_ecn", "xt_esp", "xt_hashlimit",
    "xt_helper", "xt_hl", "xt_iprange", "xt_length", "xt_limit", "xt_mac",
    "xt_mark", "xt_multiport", "xt_nat", "xt_owner", "xt_pkttype",
    "xt_policy", "xt_quota", "xt_rateest", "xt_recent", "xt_socket",
    "xt_state", "xt_statistic", "xt_string", "xt_tcpmss", "xt_time", "xt_u32",
    "soundcore", "snd", "snd_timer", "snd_pcm", "snd_aloop",
]
copied = set()
def copy_c(rel):
    if rel in copied:
        return
    copied.add(rel)
    for d in deps.get(rel, []):
        copy_c(d)
    os.makedirs(os.path.dirname(os.path.join(dst_root, rel)), exist_ok=True)
    shutil.copy2(os.path.join(src_root, rel), os.path.join(dst_root, rel))
for w in wanted:
    if w in by_name:
        copy_c(by_name[w])
    else:
        print("WARN: missing module:", w)
print("total modules:", len(copied))
PY

mkdir -p "$ESP_OUT"
(cd "$INITRD_ROOT" && find . -print0 | cpio --null -o -H newc --quiet | zstd -f -12 -T0 -o "$ESP_OUT/initramfs.img")

cat > "$ESP_OUT/chromebookos.conf" <<EOF
title ChromebookOS
version $KVER
architecture aa64
linux /chromebookos/Image
initrd /chromebookos/initramfs.img
devicetree /chromebookos/sm8750-xiaomi-piano-desktop.dtb
options acpi=off audit=0 loop.max_part=15 console=tty0 loglevel=6 printk.devkmsg=on init=/init rootwait rw noresume enforcing=0 cpuidle.governor=teo androidboot.hardware=android-desktop androidboot.hardware.platform=android-desktop androidboot.selinux=permissive androidboot.baseband=apq androidboot.boot_source=internal androidboot.serialno=piano001 androidboot.slot_suffix=_a firmware_class.path=/vendor/firmware
EOF

ls -lh "$ESP_OUT/initramfs.img" "$ESP_OUT/chromebookos.conf"
