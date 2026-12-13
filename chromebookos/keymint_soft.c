#include <stdint.h>
#include <stddef.h>

extern void __libc_init(void *raw_args, void (*onexit)(void),
                        int (*slingshot)(int, char **, char **),
                        const void *structors);

extern void *dlopen(const char *filename, int flags);
extern void *dlsym(void *handle, const char *symbol);
extern const char *dlerror(void);
extern void *calloc(size_t nmemb, size_t size);
extern int open(const char *pathname, int flags, ...);
extern long write(int fd, const void *buf, size_t count);
extern int close(int fd);

#define RTLD_LAZY 1
#define RTLD_NOW 2
#define RTLD_GLOBAL 0x00100
#define RTLD_DEFAULT ((void *)0)
#define O_WRONLY 1

struct b_structors {
    void *preinit[2];
    void *init[2];
    void *fini[2];
};

static const struct b_structors g_structors = {{0, 0}, {0, 0}, {0, 0}};

static void klog_msg(const char *s) {
    int fd = open("/dev/kmsg", O_WRONLY);
    if (fd >= 0) {
        size_t len = 0;
        while (s[len]) len++;
        write(fd, s, len);
        close(fd);
    }
}

/* Call fn(arg0) returning 16-byte struct in x8 */
__attribute__((noinline))
static void call_ret16_u32(void *fn, uint32_t arg0, void *out16) {
    register uint32_t x0 __asm__("w0") = arg0;
    register void *x8 __asm__("x8") = out16;
    register void *x16 __asm__("x16") = fn;
    __asm__ volatile(
        "blr x16"
        : "+r"(x0), "+r"(x8), "+r"(x16)
        :
        : "x1", "x2", "x3", "x4", "x5", "x6", "x7",
          "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x17", "x30", "memory");
}

/* Call fn(this_ptr) returning 8-byte SpAIBinder (AIBinder*) in x8 */
__attribute__((noinline))
static void *call_create_binder(void *fn, void *this_ptr) {
    void *binder_out[2] = {0, 0};
    register void *x0 __asm__("x0") = this_ptr;
    register void *x8 __asm__("x8") = binder_out;
    register void *x16 __asm__("x16") = fn;
    __asm__ volatile(
        "blr x16"
        : "+r"(x0), "+r"(x8), "+r"(x16)
        :
        : "x1", "x2", "x3", "x4", "x5", "x6", "x7",
          "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x17", "x30", "memory");
    return binder_out[0];
}

int keymint_main(int argc, char **argv, char **envp) {
    (void)argc;
    (void)argv;
    (void)envp;

    void *h_binder = dlopen("/system/lib64/libbinder_ndk.so", RTLD_NOW | RTLD_GLOBAL);
    void *h_km_ndk = dlopen("/system/lib64/android.hardware.security.keymint-V5-ndk.so", RTLD_NOW | RTLD_GLOBAL);
    void *h_rkp_ndk = dlopen("/system/lib64/android.hardware.security.rkp-V3-ndk.so", RTLD_NOW | RTLD_GLOBAL);
    void *h_sc_ndk = dlopen("/system/lib64/android.hardware.security.secureclock-V1-ndk.so", RTLD_NOW | RTLD_GLOBAL);
    void *h_fake = dlopen("/system/lib64/libkeymint_fake_latest.so", RTLD_NOW | RTLD_GLOBAL);

    if (!h_binder || !h_km_ndk || !h_rkp_ndk || !h_sc_ndk || !h_fake) {
        klog_msg("<3>keymint-soft: dlopen failed\n");
        return 1;
    }

    typedef int (*add_svc_fn)(void *, const char *);
    typedef int (*set_max_fn)(uint32_t);
    typedef void (*start_fn)(void);
    typedef void (*join_fn)(void);
    typedef void (*ctor2_fn)(void *, const void *);

    add_svc_fn add_service = (add_svc_fn)dlsym(h_binder, "AServiceManager_addService");
    set_max_fn set_max_threads = (set_max_fn)dlsym(h_binder, "ABinderProcess_setThreadPoolMaxThreadCount");
    start_fn start_pool = (start_fn)dlsym(h_binder, "ABinderProcess_startThreadPool");
    join_fn join_pool = (join_fn)dlsym(h_binder, "ABinderProcess_joinThreadPool");

    void *create_km = dlsym(h_fake, "_ZN4aidl7android8hardware8security7keymint19CreateKeyMintDeviceENS3_13SecurityLevelE");
    void *bn_km_cb = dlsym(h_km_ndk, "_ZN4aidl7android8hardware8security7keymint15BnKeyMintDevice12createBinderEv");
    void *bn_rkp_cb = dlsym(h_rkp_ndk, "_ZN4aidl7android8hardware8security7keymint30BnRemotelyProvisionedComponent12createBinderEv");
    void *bn_sc_cb = dlsym(h_sc_ndk, "_ZN4aidl7android8hardware8security11secureclock13BnSecureClock12createBinderEv");

    ctor2_fn sc_ctor = (ctor2_fn)dlsym(h_fake, "_ZN4aidl7android8hardware8security11secureclock18AndroidSecureClockC1ERKNSt3__110shared_ptrINS2_7keymint20AndroidKeyMintDeviceEEE");
    ctor2_fn rkp_ctor = (ctor2_fn)dlsym(h_fake, "_ZN4aidl7android8hardware8security7keymint41AndroidRemotelyProvisionedComponentDeviceC1ERKNSt3__110shared_ptrINS3_20AndroidKeyMintDeviceEEE");

    if (!add_service || !set_max_threads || !join_pool || !create_km || !bn_km_cb) {
        klog_msg("<3>keymint-soft: required symbols missing\n");
        return 2;
    }

    set_max_threads(4);
    if (start_pool) {
        start_pool();
    }

    static void *km_sp[2] = {0, 0};
    call_ret16_u32(create_km, 1 /* TRUSTED_ENVIRONMENT */, km_sp);
    if (!km_sp[0]) {
        klog_msg("<3>keymint-soft: CreateKeyMintDevice returned null\n");
        return 3;
    }

    void *km_binder = call_create_binder(bn_km_cb, km_sp[0]);
    if (km_binder) {
        int st = add_service(km_binder, "android.hardware.security.keymint.IKeyMintDevice/default");
        klog_msg(st == 0 ? "<6>keymint-soft: registered IKeyMintDevice/default\n"
                         : "<3>keymint-soft: failed to register IKeyMintDevice/default\n");
    }

    if (sc_ctor && bn_sc_cb) {
        void *sc_obj = calloc(1, 256);
        sc_ctor(sc_obj, km_sp);
        void *sc_binder = call_create_binder(bn_sc_cb, sc_obj);
        if (sc_binder) {
            add_service(sc_binder, "android.hardware.security.secureclock.ISecureClock/default");
            klog_msg("<6>keymint-soft: registered ISecureClock/default\n");
        }
    }

    if (rkp_ctor && bn_rkp_cb) {
        void *rkp_obj = calloc(1, 256);
        rkp_ctor(rkp_obj, km_sp);
        void *rkp_binder = call_create_binder(bn_rkp_cb, rkp_obj);
        if (rkp_binder) {
            add_service(rkp_binder, "android.hardware.security.keymint.IRemotelyProvisionedComponent/default");
            klog_msg("<6>keymint-soft: registered IRemotelyProvisionedComponent/default\n");
        }
    }

    static void *sb_sp[2] = {0, 0};
    call_ret16_u32(create_km, 2 /* STRONGBOX */, sb_sp);
    if (sb_sp[0]) {
        void *sb_binder = call_create_binder(bn_km_cb, sb_sp[0]);
        if (sb_binder) {
            int st = add_service(sb_binder, "android.hardware.security.keymint.IKeyMintDevice/strongbox");
            klog_msg(st == 0 ? "<6>keymint-soft: registered IKeyMintDevice/strongbox\n"
                             : "<3>keymint-soft: failed to register IKeyMintDevice/strongbox\n");
        }
        if (rkp_ctor && bn_rkp_cb) {
            void *sb_rkp_obj = calloc(1, 256);
            rkp_ctor(sb_rkp_obj, sb_sp);
            void *sb_rkp_binder = call_create_binder(bn_rkp_cb, sb_rkp_obj);
            if (sb_rkp_binder) {
                int st = add_service(sb_rkp_binder, "android.hardware.security.keymint.IRemotelyProvisionedComponent/strongbox");
                klog_msg(st == 0 ? "<6>keymint-soft: registered IRemotelyProvisionedComponent/strongbox\n"
                                 : "<3>keymint-soft: failed to register IRemotelyProvisionedComponent/strongbox\n");
            }
        }
    }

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
    __libc_init(raw_sp, NULL, keymint_main, &g_structors);
}
