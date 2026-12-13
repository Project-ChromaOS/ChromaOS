#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ptrace.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef __NR_uname
#define __NR_uname 160
#endif

#ifndef PTRACE_GET_SYSCALL_INFO
#define PTRACE_GET_SYSCALL_INFO 0x420e
#endif

static const char SPOOF_RELEASE[] = "6.12.80-android16-piano";
#define UTS_RELEASE_OFFSET 130 /* offsetof(struct utsname, release) */

static void write_remote(pid_t pid, uint64_t addr, const void *buf, size_t len) {
    struct iovec local = { .iov_base = (void *)buf, .iov_len = len };
    struct iovec remote = { .iov_base = (void *)(uintptr_t)addr, .iov_len = len };
    if (process_vm_writev(pid, &local, 1, &remote, 1, 0) == (ssize_t)len) {
        return;
    }
    /* Fallback via PTRACE_POKEDATA on 8-byte aligned words */
    uint8_t tmp[40];
    uint64_t aligned = addr & ~7ULL;
    size_t lead = (size_t)(addr - aligned);
    size_t total = (lead + len + 7) & ~7ULL;
    if (total > sizeof(tmp)) return;
    for (size_t off = 0; off < total; off += 8) {
        errno = 0;
        long w = ptrace(PTRACE_PEEKDATA, pid, (void *)(uintptr_t)(aligned + off), 0);
        if (w == -1 && errno) return;
        memcpy(tmp + off, &w, 8);
    }
    memcpy(tmp + lead, buf, len);
    for (size_t off = 0; off < total; off += 8) {
        long w = 0;
        memcpy(&w, tmp + off, 8);
        ptrace(PTRACE_POKEDATA, pid, (void *)(uintptr_t)(aligned + off), (void *)w);
    }
}

int main(int argc, char **argv, char **envp) {
    pid_t pid = fork();
    if (pid < 0) {
        return 121;
    }
    if (pid == 0) {
        if (ptrace(PTRACE_TRACEME, 0, 0, 0) < 0) {
            _exit(120);
        }
        raise(SIGSTOP);
        char *child_argv[64];
        int i;
        child_argv[0] = "/apex/com.android.tethering/bin/netbpfload";
        for (i = 1; i < argc && i < 63; i++) {
            child_argv[i] = argv[i];
        }
        child_argv[i] = NULL;
        execve("/apex/com.android.tethering/bin/netbpfload", child_argv, envp);
        _exit(127);
    }

    int st = 0;
    if (waitpid(pid, &st, 0) < 0 || !WIFSTOPPED(st)) {
        return 122;
    }

    ptrace(PTRACE_SETOPTIONS, pid, 0,
           (void *)(uintptr_t)(PTRACE_O_TRACESYSGOOD | PTRACE_O_TRACEEXEC));
    ptrace(PTRACE_SYSCALL, pid, 0, 0);

    uint64_t pending_uts = 0;
    for (;;) {
        pid_t w = waitpid(pid, &st, 0);
        if (w < 0) {
            if (errno == EINTR) continue;
            return 123;
        }
        if (WIFEXITED(st)) {
            return WEXITSTATUS(st);
        }
        if (WIFSIGNALED(st)) {
            return 128 + WTERMSIG(st);
        }
        if (!WIFSTOPPED(st)) {
            continue;
        }

        int sig = WSTOPSIG(st);
        unsigned int ev = ((unsigned int)st >> 16) & 0xff;
        if (ev != 0) {
            /* e.g., PTRACE_EVENT_EXEC */
            pending_uts = 0;
            ptrace(PTRACE_SYSCALL, pid, 0, 0);
            continue;
        }
        if (sig == (SIGTRAP | 0x80)) {
            struct __ptrace_syscall_info info;
            memset(&info, 0, sizeof(info));
            if (ptrace(PTRACE_GET_SYSCALL_INFO, pid, (void *)sizeof(info), &info) >= 0) {
                if (info.op == PTRACE_SYSCALL_INFO_ENTRY) {
                    pending_uts = (info.entry.nr == __NR_uname) ? info.entry.args[0] : 0;
                } else if (info.op == PTRACE_SYSCALL_INFO_EXIT) {
                    if (pending_uts && info.exit.rval == 0) {
                        write_remote(pid, pending_uts + UTS_RELEASE_OFFSET,
                                     SPOOF_RELEASE, sizeof(SPOOF_RELEASE));
                    }
                    pending_uts = 0;
                }
            }
            ptrace(PTRACE_SYSCALL, pid, 0, 0);
            continue;
        }

        ptrace(PTRACE_SYSCALL, pid, 0, (void *)(uintptr_t)sig);
    }
}
