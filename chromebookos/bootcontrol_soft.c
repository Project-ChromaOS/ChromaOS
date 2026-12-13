#include <stdint.h>
#include <stddef.h>

extern void __libc_init(void *raw_args, void (*onexit)(void),
                        int (*slingshot)(int, char **, char **),
                        const void *structors);
extern void *dlopen(const char *filename, int flags);
extern void *dlsym(void *handle, const char *symbol);
extern int open(const char *pathname, int flags, ...);
extern long write(int fd, const void *buf, size_t count);
extern int close(int fd);

#define RTLD_NOW 2
#define RTLD_GLOBAL 0x00100
#define O_WRONLY 1
#define FIRST_CALL_TRANSACTION 1
#define INTERFACE_VERSION_TX 16777215U
#define INTERFACE_HASH_TX 16777214U

struct b_structors {
    void *preinit[2];
    void *init[2];
    void *fini[2];
};
static const struct b_structors g_structors = {{0, 0}, {0, 0}, {0, 0}};

typedef void *(*on_create_t)(void *);
typedef void (*on_destroy_t)(void *);
typedef int32_t (*on_transact_t)(void *, uint32_t, const void *, void *);

static int32_t (*p_read_int32)(const void *, int32_t *);
static int32_t (*p_write_int32)(void *, int32_t);
static int32_t (*p_write_bool)(void *, uint8_t);
static int32_t (*p_write_str)(void *, const char *, int32_t);
static int32_t (*p_write_status)(void *, const void *);
static void *(*p_status_ok)(void);
static void (*p_status_del)(void *);

static void klog_msg(const char *s) {
    int fd = open("/dev/kmsg", O_WRONLY);
    if (fd >= 0) {
        size_t len = 0;
        while (s[len]) len++;
        write(fd, s, len);
        close(fd);
    }
}

static void *boot_on_create(void *args) { return args; }
static void boot_on_destroy(void *userData) { (void)userData; }

static void write_ok(void *out) {
    void *st = p_status_ok();
    p_write_status(out, st);
    p_status_del(st);
}

static int32_t boot_on_transact(void *binder, uint32_t code, const void *in, void *out) {
    (void)binder;
    int32_t slot = 0;

    switch (code) {
    case FIRST_CALL_TRANSACTION + 0: /* getActiveBootSlot */
    case FIRST_CALL_TRANSACTION + 1: /* getCurrentSlot */
        write_ok(out);
        p_write_int32(out, 0);
        return 0;
    case FIRST_CALL_TRANSACTION + 2: /* getNumberSlots */
        write_ok(out);
        p_write_int32(out, 2);
        return 0;
    case FIRST_CALL_TRANSACTION + 3: /* getSnapshotMergeStatus */
        write_ok(out);
        p_write_int32(out, 0); /* NONE */
        return 0;
    case FIRST_CALL_TRANSACTION + 4: /* getSuffix */
        p_read_int32(in, &slot);
        write_ok(out);
        p_write_str(out, slot == 0 ? "_a" : "_b", 2);
        return 0;
    case FIRST_CALL_TRANSACTION + 5: /* isSlotBootable */
    case FIRST_CALL_TRANSACTION + 6: /* isSlotMarkedSuccessful */
        p_read_int32(in, &slot);
        write_ok(out);
        p_write_bool(out, (slot == 0 || slot == 1) ? 1 : 0);
        return 0;
    case FIRST_CALL_TRANSACTION + 7: /* markBootSuccessful */
    case FIRST_CALL_TRANSACTION + 8: /* setActiveBootSlot */
    case FIRST_CALL_TRANSACTION + 9: /* setSlotAsUnbootable */
    case FIRST_CALL_TRANSACTION + 10: /* setSnapshotMergeStatus */
        write_ok(out);
        return 0;
    case INTERFACE_VERSION_TX:
        write_ok(out);
        p_write_int32(out, 1);
        return 0;
    case INTERFACE_HASH_TX:
        write_ok(out);
        p_write_str(out, "2400346954240a5de495a1debc81429dd012d7b7", 40);
        return 0;
    default:
        return -38; /* UNKNOWN_TRANSACTION */
    }
}

int boot_main(int argc, char **argv, char **envp) {
    (void)argc; (void)argv; (void)envp;
    void *h = dlopen("libbinder_ndk.so", RTLD_NOW | RTLD_GLOBAL);
    if (!h) {
        klog_msg("<3>bootcontrol-soft: dlopen libbinder_ndk.so failed\n");
        return 1;
    }

    typedef void *(*class_def_fn)(const char *, on_create_t, on_destroy_t, on_transact_t);
    typedef void *(*binder_new_fn)(const void *, void *);
    typedef void (*mark_vintf_fn)(void *);
    typedef int (*add_svc_fn)(void *, const char *);
    typedef int (*set_max_fn)(uint32_t);
    typedef void (*join_fn)(void);

    class_def_fn class_def = (class_def_fn)dlsym(h, "AIBinder_Class_define");
    binder_new_fn binder_new = (binder_new_fn)dlsym(h, "AIBinder_new");
    mark_vintf_fn mark_vintf = (mark_vintf_fn)dlsym(h, "AIBinder_markVintfStability");
    add_svc_fn add_service = (add_svc_fn)dlsym(h, "AServiceManager_addService");
    set_max_fn set_max_threads = (set_max_fn)dlsym(h, "ABinderProcess_setThreadPoolMaxThreadCount");
    join_fn join_pool = (join_fn)dlsym(h, "ABinderProcess_joinThreadPool");

    p_read_int32 = (int32_t (*)(const void *, int32_t *))dlsym(h, "AParcel_readInt32");
    p_write_int32 = (int32_t (*)(void *, int32_t))dlsym(h, "AParcel_writeInt32");
    p_write_bool = (int32_t (*)(void *, uint8_t))dlsym(h, "AParcel_writeBool");
    p_write_str = (int32_t (*)(void *, const char *, int32_t))dlsym(h, "AParcel_writeString");
    p_write_status = (int32_t (*)(void *, const void *))dlsym(h, "AParcel_writeStatusHeader");
    p_status_ok = (void *(*)(void))dlsym(h, "AStatus_newOk");
    p_status_del = (void (*)(void *))dlsym(h, "AStatus_delete");

    void *cls = class_def("android.hardware.boot.IBootControl",
                          boot_on_create, boot_on_destroy, boot_on_transact);
    void *binder = binder_new(cls, (void *)1);
    if (mark_vintf) mark_vintf(binder);
    set_max_threads(2);
    int st = add_service(binder, "android.hardware.boot.IBootControl/default");
    klog_msg(st == 0 ? "<6>bootcontrol-soft: registered IBootControl/default\n"
                     : "<3>bootcontrol-soft: failed to register IBootControl/default\n");
    join_pool();
    return 0;
}

__attribute__((naked)) void _start(void) {
    __asm__ volatile(
        "mov x29, #0\n"
        "mov x30, #0\n"
        "mov x0, sp\n"
        "b _c_start\n"
    );
}

void _c_start(void *raw_sp) {
    __libc_init(raw_sp, NULL, boot_main, &g_structors);
}
