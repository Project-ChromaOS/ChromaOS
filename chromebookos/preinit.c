#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/loop.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifndef KMOD_BASE
#define KMOD_BASE "/lib/modules/7.4.0-rc6-ChromaOS"
#endif
#define HOST_ROOT "/mnt_linux"
#define CHROMEBOOK_DIR HOST_ROOT "/chromebookos"
#define NEWROOT "/newroot"

static int kmsg_fd = -1;

static void safe_write(int fd, const void *buf, size_t n) {
    if (write(fd, buf, n) < 0) {
        /* best-effort logging/sysfs write */
    }
}

static void safe_symlink(const char *target, const char *linkpath) {
    if (symlink(target, linkpath) != 0) {
        /* best-effort symlink */
    }
}

static void klog(const char *fmt, ...) {
    char buf[512];
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vsnprintf(buf, sizeof(buf) - 1, fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    if (n >= (int)sizeof(buf) - 1) n = sizeof(buf) - 2;
    if (buf[n - 1] != '\n') buf[n++] = '\n';

    if (kmsg_fd >= 0) {
        safe_write(kmsg_fd, buf, (size_t)n);
    }
    safe_write(STDOUT_FILENO, buf, (size_t)n);
}

static void mkdir_p(const char *path, mode_t mode) {
    char tmp[512];
    char *p;
    snprintf(tmp, sizeof(tmp), "%s", path);
    for (p = tmp + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            mkdir(tmp, mode);
            *p = '/';
        }
    }
    mkdir(tmp, mode);
}

static void die_wait(const char *reason) {
    klog("<3>chromebookos-preinit: FATAL: %s (errno=%d %s)", reason, errno, strerror(errno));
    for (;;) sleep(60);
}

struct mod_entry {
    char path[256];
    char deps[1024];
    int loaded;
    int visiting;
};

static struct mod_entry *mods = NULL;
static int num_mods = 0;

static void parse_modules_dep(void) {
    FILE *f = fopen(KMOD_BASE "/modules.dep", "r");
    char line[2048];
    int cap = 0;
    if (!f) {
        klog("<4>chromebookos-preinit: modules.dep not found");
        return;
    }
    while (fgets(line, sizeof(line), f)) {
        char *colon = strchr(line, ':');
        size_t len;
        if (!colon) continue;
        *colon = '\0';
        char *d = colon + 1;
        while (*d == ' ') d++;
        len = strlen(d);
        while (len > 0 && (d[len - 1] == '\n' || d[len - 1] == '\r' || d[len - 1] == ' ')) {
            d[--len] = '\0';
        }
        if (num_mods >= cap) {
            cap = cap ? cap * 2 : 512;
            mods = realloc(mods, (size_t)cap * sizeof(*mods));
        }
        memset(&mods[num_mods], 0, sizeof(mods[num_mods]));
        {
            size_t plen = strlen(line);
            if (plen >= sizeof(mods[num_mods].path)) plen = sizeof(mods[num_mods].path) - 1;
            memcpy(mods[num_mods].path, line, plen);
            mods[num_mods].path[plen] = '\0';
        }
        {
            size_t dlen = strlen(d);
            if (dlen >= sizeof(mods[num_mods].deps)) dlen = sizeof(mods[num_mods].deps) - 1;
            memcpy(mods[num_mods].deps, d, dlen);
            mods[num_mods].deps[dlen] = '\0';
        }
        num_mods++;
    }
    fclose(f);
    klog("<6>chromebookos-preinit: parsed %d entries from modules.dep", num_mods);
}

static int find_mod_by_path(const char *rel) {
    for (int i = 0; i < num_mods; i++) {
        if (strcmp(mods[i].path, rel) == 0) return i;
    }
    return -1;
}

static int find_mod_by_name(const char *name) {
    size_t nlen = strlen(name);
    for (int i = 0; i < num_mods; i++) {
        const char *base = strrchr(mods[i].path, '/');
        base = base ? base + 1 : mods[i].path;
        size_t blen = strlen(base);
        if (blen > 3 && strcmp(base + blen - 3, ".ko") == 0) {
            if (blen - 3 == nlen && strncmp(base, name, nlen) == 0) return i;
            /* Also match '-' vs '_' equivalence in Linux module names */
            if (blen - 3 == nlen) {
                int eq = 1;
                for (size_t j = 0; j < nlen; j++) {
                    char a = base[j] == '-' ? '_' : base[j];
                    char b = name[j] == '-' ? '_' : name[j];
                    if (a != b) { eq = 0; break; }
                }
                if (eq) return i;
            }
        }
    }
    return -1;
}

static void load_mod_idx(int idx, const char *params) {
    if (idx < 0 || idx >= num_mods) return;
    if (mods[idx].loaded || mods[idx].visiting) return;
    mods[idx].visiting = 1;

    if (mods[idx].deps[0]) {
        char deps_copy[1024];
        snprintf(deps_copy, sizeof(deps_copy), "%s", mods[idx].deps);
        char *saveptr = NULL;
        for (char *tok = strtok_r(deps_copy, " ", &saveptr); tok; tok = strtok_r(NULL, " ", &saveptr)) {
            int dep_idx = find_mod_by_path(tok);
            if (dep_idx >= 0) load_mod_idx(dep_idx, "");
        }
    }

    char full[512];
    snprintf(full, sizeof(full), "%s/%s", KMOD_BASE, mods[idx].path);
    int fd = open(full, O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        if (syscall(__NR_finit_module, fd, params ? params : "", 0) != 0) {
            if (errno != EEXIST && errno != EBUSY) {
                klog("<4>chromebookos-preinit: finit_module %s failed: %d (%s)",
                     mods[idx].path, errno, strerror(errno));
            }
        } else {
            klog("<6>chromebookos-preinit: loaded %s", mods[idx].path);
        }
        close(fd);
    }
    mods[idx].visiting = 0;
    mods[idx].loaded = 1;
}

static void load_module_params(const char *name, const char *params) {
    int idx = find_mod_by_name(name);
    if (idx < 0) {
        klog("<6>chromebookos-preinit: module %s not in modules.dep (builtin or absent)", name);
        return;
    }
    load_mod_idx(idx, params);
}

static void load_module(const char *name) {
    load_module_params(name, "");
}

static void create_dev_block_links(void) {
    DIR *d;
    struct dirent *de;
    mkdir_p("/dev/block", 0755);
    mkdir_p("/dev/block/by-name", 0755);

    d = opendir("/dev");
    if (!d) return;
    while ((de = readdir(d)) != NULL) {
        if (strncmp(de->d_name, "sd", 2) == 0 ||
            strncmp(de->d_name, "loop", 4) == 0 ||
            strncmp(de->d_name, "zram", 4) == 0) {
            char target[300], linkpath[300];
            snprintf(target, sizeof(target), "/dev/%s", de->d_name);
            snprintf(linkpath, sizeof(linkpath), "/dev/block/%s", de->d_name);
            unlink(linkpath);
            safe_symlink(target, linkpath);
        }
    }
    closedir(d);
}

static int setup_loop(int idx, const char *img_path, int ro) {
    char loop_dev[64];
    snprintf(loop_dev, sizeof(loop_dev), "/dev/loop%d", idx);
    int lfd = -1;
    for (int i = 0; i < 20; i++) {
        lfd = open(loop_dev, O_RDWR | O_CLOEXEC);
        if (lfd >= 0) break;
        usleep(50000);
    }
    if (lfd < 0) {
        klog("<3>chromebookos-preinit: open %s failed: %d", loop_dev, errno);
        return -1;
    }
    int ffd = open(img_path, (ro ? O_RDONLY : O_RDWR) | O_CLOEXEC);
    if (ffd < 0) {
        klog("<3>chromebookos-preinit: open %s failed: %d (%s)", img_path, errno, strerror(errno));
        close(lfd);
        return -1;
    }
    (void)ioctl(lfd, LOOP_CLR_FD, 0);
    if (ioctl(lfd, LOOP_SET_FD, ffd) < 0) {
        klog("<3>chromebookos-preinit: LOOP_SET_FD %s -> %s failed: %d (%s)",
             loop_dev, img_path, errno, strerror(errno));
        close(ffd);
        close(lfd);
        return -1;
    }
    struct loop_info64 info;
    memset(&info, 0, sizeof(info));
    snprintf((char *)info.lo_file_name, LO_NAME_SIZE, "%s", img_path);
    info.lo_flags = ro ? LO_FLAGS_READ_ONLY : 0;
    (void)ioctl(lfd, LOOP_SET_STATUS64, &info);
    close(ffd);
    close(lfd);

    char blk_link[64];
    snprintf(blk_link, sizeof(blk_link), "/dev/block/loop%d", idx);
    unlink(blk_link);
    safe_symlink(loop_dev, blk_link);
    return 0;
}

static void mount_overlay(const char *lower, const char *upper, const char *work, const char *target) {
    char opts[1024];
    mkdir_p(upper, 0755);
    mkdir_p(work, 0755);
    mkdir_p(target, 0755);
    snprintf(opts, sizeof(opts), "lowerdir=%s,upperdir=%s,workdir=%s", lower, upper, work);
    if (mount("overlay", target, "overlay", 0, opts) != 0) {
        die_wait(target);
    }
}

static void start_kmsg_logger(void) {
    int log_fd = open(CHROMEBOOK_DIR "/boot_kmsg.log",
                      O_WRONLY | O_CREAT | O_TRUNC | O_SYNC | O_CLOEXEC, 0644);
    if (log_fd < 0) return;

    pid_t pid = fork();
    if (pid != 0) {
        close(log_fd);
        return;
    }

    /* Child: stay alive reading /dev/kmsg and flushing every line to sda38 */
    int rfd = open("/dev/kmsg", O_RDONLY | O_CLOEXEC);
    if (rfd < 0) {
        rfd = open("/proc/kmsg", O_RDONLY | O_CLOEXEC);
    }
    if (rfd < 0) _exit(0);

    char buf[4096];
    for (;;) {
        ssize_t n = read(rfd, buf, sizeof(buf));
        if (n > 0) {
            safe_write(log_fd, buf, (size_t)n);
        } else if (n < 0 && (errno == EAGAIN || errno == EINTR || errno == EPIPE)) {
            usleep(10000);
        } else {
            usleep(50000);
        }
    }
}

static void detect_and_save_udc(void) {
    DIR *d = opendir("/sys/class/udc");
    if (!d) return;
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (de->d_name[0] == '.') continue;
        klog("<6>chromebookos-preinit: detected UDC controller: %s", de->d_name);
        int fd = open(CHROMEBOOK_DIR "/overlays/vendor/upper/etc/piano_udc",
                      O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
        if (fd >= 0) {
            safe_write(fd, de->d_name, strlen(de->d_name));
            fsync(fd);
            close(fd);
        }
        break;
    }
    closedir(d);
}

int main(int argc, char **argv) {
    (void)argc;
    (void)argv;

    mkdir_p("/dev", 0755);
    mkdir_p("/proc", 0555);
    mkdir_p("/sys", 0555);
    mkdir_p("/tmp", 01777);
    mkdir_p("/vendor", 0755);
    unlink("/vendor/firmware");
    if (symlink("/lib/firmware", "/vendor/firmware") != 0) { /* ignore */ }

    mount("devtmpfs", "/dev", "devtmpfs", MS_NOSUID, "mode=0755");
    chmod("/dev/ptmx", 0666);
    mkdir_p("/dev/pts", 0755);
    mount("devpts", "/dev/pts", "devpts", 0, "gid=5,mode=620");
    mount("proc", "/proc", "proc", MS_NODEV | MS_NOEXEC | MS_NOSUID, NULL);
    mount("sysfs", "/sys", "sysfs", MS_NODEV | MS_NOEXEC | MS_NOSUID, NULL);
    mount("tmpfs", "/tmp", "tmpfs", 0, NULL);

    kmsg_fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    klog("<6>chromebookos-preinit: starting Xiaomi Pad 8 Pro ChromebookOS init");

    parse_modules_dep();

    static const char *const early_mods[] = {
        "erofs",
        "zram",
        "qrtr_smd",
        "qrtr_mhi",
        "phy-qcom-eusb2-repeater",
        "phy-qcom-m31-eusb2",
        "phy-qcom-qmp-combo",
        "fsa4480",
        "qcom_q6v5_pas",
        "ucsi_glink",
        "qcom_pd_mapper",
        "qcom_pon",
        "qcom_vadc_common",
        "qcom_spmi_adc5",
        "qcom_spmi_adc5_gen3",
        "qcom_usb_vbus_regulator",
        "pmic_glink_altmode",
        "qcom_battmgr",
        "xiaomi_mca",
        "dwc3-qcom",
        "libcomposite",
        "usb_f_fs",
        "usb_f_mtp",
        "usb_f_ptp",
        "usb_f_rndis",
        "usb_f_acm",
        "usb_f_ncm",
        "msm",
        "spi-geni-qcom",
        "hid-nanosic-wn8030",
        "ipa",
        "pci-pwrctrl-pwrseq",
        "dummy",
        "xfrm_algo",
        "xfrm_interface",
        "xfrm_user",
        "esp4",
        "esp6",
        "nf_defrag_ipv4",
        "nf_defrag_ipv6",
        "nf_conntrack",
        "nf_conntrack_netlink",
        "nf_nat",
        "nf_tables",
        "nft_compat",
        "nf_log_syslog",
        "nfnetlink_log",
        "nfnetlink_queue",
        "nf_reject_ipv4",
        "nf_reject_ipv6",
        "nf_socket_ipv4",
        "nf_socket_ipv6",
        "nf_tproxy_ipv4",
        "nf_tproxy_ipv6",
        "ipt_REJECT",
        "ip6t_REJECT",
        "ipt_rpfilter",
        "ip6t_rpfilter",
        "iptable_nat",
        "ip6table_nat",
        "ipt_ah",
        "ip6t_ah",
        "xt_CLASSIFY",
        "xt_CT",
        "xt_DSCP",
        "xt_HL",
        "xt_IDLETIMER",
        "xt_LOG",
        "xt_MASQUERADE",
        "xt_NETMAP",
        "xt_NFLOG",
        "xt_NFQUEUE",
        "xt_RATEEST",
        "xt_REDIRECT",
        "xt_TCPMSS",
        "xt_TPROXY",
        "xt_addrtype",
        "xt_bpf",
        "xt_comment",
        "xt_connbytes",
        "xt_connlimit",
        "xt_connmark",
        "xt_conntrack",
        "xt_dscp",
        "xt_ecn",
        "xt_esp",
        "xt_hashlimit",
        "xt_helper",
        "xt_hl",
        "xt_iprange",
        "xt_length",
        "xt_limit",
        "xt_mac",
        "xt_mark",
        "xt_multiport",
        "xt_nat",
        "xt_owner",
        "xt_pkttype",
        "xt_policy",
        "xt_quota",
        "xt_rateest",
        "xt_recent",
        "xt_socket",
        "xt_state",
        "xt_statistic",
        "xt_string",
        "xt_tcpmss",
        "xt_time",
        "xt_u32",
        "soundcore",
        "snd",
        "snd_timer",
        "snd_pcm",
    };
    for (size_t i = 0; i < sizeof(early_mods) / sizeof(early_mods[0]); i++) {
        load_module(early_mods[i]);
    }
    load_module_params("snd_aloop", "id=hamoax1e80100cr");

    klog("<6>chromebookos-preinit: waiting for /dev/sda38 (linux partition)");
    int found = 0;
    for (int i = 0; i < 400; i++) {
        if (access("/dev/sda38", F_OK) == 0) {
            found = 1;
            break;
        }
        usleep(50000);
    }
    if (!found) die_wait("timeout waiting for /dev/sda38");

    create_dev_block_links();

    mkdir_p(HOST_ROOT, 0755);
    if (mount("/dev/sda38", HOST_ROOT, "ext4", MS_NOATIME, NULL) != 0) {
        die_wait("mount /dev/sda38");
    }
    start_kmsg_logger();
    klog("<6>chromebookos-preinit: mounted /dev/sda38 on %s (kmsg logger started)", HOST_ROOT);

    /* Wait briefly for UDC probe after dwc3-qcom load */
    for (int i = 0; i < 30; i++) {
        DIR *udc = opendir("/sys/class/udc");
        int has_udc = 0;
        if (udc) {
            struct dirent *de;
            while ((de = readdir(udc)) != NULL) {
                if (de->d_name[0] != '.') { has_udc = 1; break; }
            }
            closedir(udc);
        }
        if (has_udc) break;
        usleep(100000);
    }
    detect_and_save_udc();

    /* Attach loop0..loop7 */
    if (setup_loop(0, CHROMEBOOK_DIR "/images/system.img", 1) != 0) die_wait("loop0 system.img");
    if (setup_loop(1, CHROMEBOOK_DIR "/images/vendor.img", 1) != 0) die_wait("loop1 vendor.img");
    if (setup_loop(2, CHROMEBOOK_DIR "/images/product.img", 1) != 0) die_wait("loop2 product.img");
    if (setup_loop(3, CHROMEBOOK_DIR "/images/system_ext.img", 1) != 0) die_wait("loop3 system_ext.img");
    if (setup_loop(4, CHROMEBOOK_DIR "/images/metadata.img", 0) != 0) die_wait("loop4 metadata.img");
    if (setup_loop(5, CHROMEBOOK_DIR "/images/userdata.img", 0) != 0) die_wait("loop5 userdata.img");
    if (setup_loop(6, CHROMEBOOK_DIR "/images/persist.img", 0) != 0) die_wait("loop6 persist.img");
    if (setup_loop(7, CHROMEBOOK_DIR "/images/misc.img", 0) != 0) die_wait("loop7 misc.img");

    unlink("/dev/block/by-name/metadata"); safe_symlink("/dev/block/loop4", "/dev/block/by-name/metadata");
    unlink("/dev/block/by-name/userdata"); safe_symlink("/dev/block/loop5", "/dev/block/by-name/userdata");
    unlink("/dev/block/by-name/persist");  safe_symlink("/dev/block/loop6", "/dev/block/by-name/persist");
    unlink("/dev/block/by-name/misc");     safe_symlink("/dev/block/loop7", "/dev/block/by-name/misc");

    /* Ensure qcom,system dma_heap alias and /dev/device-mapper exist */
    if (access("/dev/dma_heap/system", F_OK) == 0 && access("/dev/dma_heap/qcom,system", F_OK) != 0) {
        safe_symlink("/dev/dma_heap/system", "/dev/dma_heap/qcom,system");
    }
    if (access("/dev/mapper/control", F_OK) == 0 && access("/dev/device-mapper", F_OK) != 0) {
        safe_symlink("/dev/mapper/control", "/dev/device-mapper");
    }

    mkdir_p("/dev/socket", 0755);
    mkdir_p("/dev/__properties__", 0755);
    mkdir_p("/dev/pts", 0755);
    mkdir_p("/mnt_ro/system", 0755);
    mkdir_p("/mnt_ro/vendor", 0755);
    mkdir_p("/mnt_ro/product", 0755);
    mkdir_p("/mnt_ro/system_ext", 0755);

    if (mount("/dev/loop0", "/mnt_ro/system", "erofs", MS_RDONLY, NULL) != 0) die_wait("mount erofs system");
    if (mount("/dev/loop1", "/mnt_ro/vendor", "erofs", MS_RDONLY, NULL) != 0) die_wait("mount erofs vendor");
    if (mount("/dev/loop2", "/mnt_ro/product", "erofs", MS_RDONLY, NULL) != 0) die_wait("mount erofs product");
    if (mount("/dev/loop3", "/mnt_ro/system_ext", "erofs", MS_RDONLY, NULL) != 0) die_wait("mount erofs system_ext");

    mkdir_p(NEWROOT, 0755);
    mount_overlay("/mnt_ro/system",
                  CHROMEBOOK_DIR "/overlays/system/upper",
                  CHROMEBOOK_DIR "/overlays/system/work",
                  NEWROOT);
    mount_overlay("/mnt_ro/vendor",
                  CHROMEBOOK_DIR "/overlays/vendor/upper",
                  CHROMEBOOK_DIR "/overlays/vendor/work",
                  NEWROOT "/vendor");
    mount_overlay("/mnt_ro/product",
                  CHROMEBOOK_DIR "/overlays/product/upper",
                  CHROMEBOOK_DIR "/overlays/product/work",
                  NEWROOT "/product");
    mount_overlay("/mnt_ro/system_ext",
                  CHROMEBOOK_DIR "/overlays/system_ext/upper",
                  CHROMEBOOK_DIR "/overlays/system_ext/work",
                  NEWROOT "/system_ext");

    /* Load ath12k_wifi7 once /vendor/firmware is mounted */
    unlink("/vendor/firmware");
    if (symlink(NEWROOT "/vendor/firmware", "/vendor/firmware") == 0) {
        load_module("ath12k_wifi7");
    }

    if (mount("/dev/loop4", NEWROOT "/metadata", "ext4", MS_NOATIME | MS_NOSUID | MS_NODEV, NULL) != 0) {
        die_wait("mount metadata");
    }
    mkdir_p(NEWROOT "/mnt/vendor/persist", 0771);
    if (mount("/dev/loop6", NEWROOT "/mnt/vendor/persist", "ext4", MS_NOATIME | MS_NOSUID | MS_NODEV, NULL) != 0) {
        die_wait("mount persist");
    }

    mkdir_p(NEWROOT "/dev", 0755);
    mkdir_p(NEWROOT "/proc", 0555);
    mkdir_p(NEWROOT "/sys", 0555);
    if (mount("/dev", NEWROOT "/dev", NULL, MS_MOVE, NULL) != 0) die_wait("move /dev");
    if (mount("/proc", NEWROOT "/proc", NULL, MS_MOVE, NULL) != 0) die_wait("move /proc");
    if (mount("/sys", NEWROOT "/sys", NULL, MS_MOVE, NULL) != 0) die_wait("move /sys");

    mkdir_p(NEWROOT "/sys/fs/selinux", 0755);
    if (mount("selinuxfs", NEWROOT "/sys/fs/selinux", "selinuxfs", 0, NULL) != 0) {
        klog("<3>chromebookos-preinit: mount selinuxfs failed: %d (%s)", errno, strerror(errno));
    } else {
        klog("<6>chromebookos-preinit: mounted selinuxfs on /newroot/sys/fs/selinux");
    }

    mkdir_p(NEWROOT "/dev/.host_linux", 0755);
    (void)mount(HOST_ROOT, NEWROOT "/dev/.host_linux", NULL, MS_MOVE, NULL);

    struct timespec ts;
    if (clock_gettime(CLOCK_BOOTTIME, &ts) == 0) {
        char buf[64];
        long long ns = (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
        snprintf(buf, sizeof(buf), "%lld", ns);
        setenv("FIRST_STAGE_STARTED_AT", buf, 1);
    } else {
        setenv("FIRST_STAGE_STARTED_AT", "1000000000", 1);
    }

    klog("<6>chromebookos-preinit: switching root to /system/bin/init selinux_setup");
    if (kmsg_fd >= 0) {
        close(kmsg_fd);
        kmsg_fd = -1;
    }

    if (chdir(NEWROOT) != 0) die_wait("chdir newroot");
    if (mount(".", "/", NULL, MS_MOVE, NULL) != 0) {
        klog("<4>chromebookos-preinit: mount(. -> /) MS_MOVE errno=%d (%s), continuing with chroot",
             errno, strerror(errno));
    }
    if (chroot(".") != 0) die_wait("chroot");
    if (chdir("/") != 0) die_wait("chdir /");

    char *const init_argv[] = { "/system/bin/init", "selinux_setup", NULL };
    execv("/system/bin/init", init_argv);
    die_wait("execv /system/bin/init selinux_setup");
    return 1;
}
