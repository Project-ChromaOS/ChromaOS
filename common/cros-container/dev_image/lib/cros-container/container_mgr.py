import configparser
import glob
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request

ROOT_SRC = "/mnt/stateful_partition/debian13/rootfs"
ROOT_MNT = "/run/cros-debian13"
PID_FILE = "/run/cros-container-anchor.pid"
XWAYLAND_PID_FILE = "/run/cros-container-xwayland.pid"
DEFAULT_USER = "chronos"

DEFAULT_MIRRORS = [
    "https://images.linuxcontainers.org/images/debian/trixie/arm64/default/",
    "https://mirrors.tuna.tsinghua.edu.cn/lxc-images/images/debian/trixie/arm64/default/",
]


class ContainerManager:
    def __init__(self):
        self.username = self._detect_existing_user()

    def _detect_existing_user(self):
        passwd_path = os.path.join(ROOT_SRC, "etc/passwd")
        if os.path.exists(passwd_path):
            with open(passwd_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    parts = line.strip().split(":")
                    if len(parts) >= 4 and parts[2] == "1000":
                        return parts[0]
        return DEFAULT_USER

    def _is_mountpoint(self, path):
        return subprocess.run(["mountpoint", "-q", path]).returncode == 0

    def _detect_host_groups(self):
        """Discover relevant host supplementary GIDs dynamically for portability."""
        gids = {1000, 601, 600, 27, 18}
        wanted_names = {
            "audio",
            "video",
            "render",
            "input",
            "uinput",
            "hidraw",
            "wayland",
            "cras",
            "chronos",
        }
        if os.path.isfile("/etc/group"):
            try:
                with open("/etc/group", "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        parts = line.strip().split(":")
                        if len(parts) >= 3 and parts[0] in wanted_names:
                            if parts[2].isdigit():
                                gids.add(int(parts[2]))
            except OSError:
                pass
        for pat in ("/dev/dri/*", "/dev/input/event*", "/dev/uinput", "/dev/hidraw*"):
            for dev in glob.glob(pat):
                try:
                    gid = os.stat(dev).st_gid
                    if gid >= 0:
                        gids.add(gid)
                except OSError:
                    pass
        ordered = [1000] + sorted(g for g in gids if g != 1000)
        return ",".join(str(g) for g in ordered)

    def _detect_vulkan_icds(self, root_base):
        """Auto-detect available Vulkan ICD manifests inside the container."""
        icds = []
        for d in (
            os.path.join(root_base, "usr/local/share/vulkan/icd.d"),
            os.path.join(root_base, "usr/share/vulkan/icd.d"),
        ):
            if not os.path.isdir(d):
                continue
            found = sorted(glob.glob(os.path.join(d, "*.json")))
            arch64 = [
                p for p in found
                if not any(x in os.path.basename(p).lower() for x in ("i686", "x86.", "armv7", "armhf"))
            ]
            for p in arch64:
                guest_p = "/" + os.path.relpath(p, root_base).replace(os.sep, "/")
                if guest_p not in icds:
                    icds.append(guest_p)
        return icds

    def _get_mirrors(self):
        mirrors = []
        env_m = os.environ.get("CROS_CONTAINER_MIRROR", "").strip()
        if env_m:
            mirrors.append(env_m if env_m.endswith("/") else env_m + "/")
        conf = "/etc/cros-container.conf"
        if os.path.isfile(conf):
            try:
                with open(conf, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("MIRROR="):
                            val = line.split("=", 1)[1].strip().strip("\"'")
                            if val:
                                mirrors.append(val if val.endswith("/") else val + "/")
            except OSError:
                pass
        for m in DEFAULT_MIRRORS:
            if m not in mirrors:
                mirrors.append(m)
        return mirrors

    def _download_debian_rootfs(self, dst_tar, progress_cb=None):
        """Download official Debian 13 (trixie) ARM64 LXC rootfs.tar.xz."""
        last_err = None
        for base in self._get_mirrors():
            try:
                req = urllib.request.Request(base, headers={"User-Agent": "cros-container/1.0"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    html = r.read().decode("utf-8", "replace")
                dirs = re.findall(r'href="(\d{8}_[^"/]+/)"', html)
                if not dirs:
                    continue
                url = base + dirs[-1] + "rootfs.tar.xz"
                dl_req = urllib.request.Request(url, headers={"User-Agent": "cros-container/1.0"})
                part_path = dst_tar + ".part"
                with urllib.request.urlopen(dl_req, timeout=60) as resp, open(part_path, "wb") as out:
                    total = int(resp.headers.get("Content-Length") or 0)
                    done = 0
                    last_pct = -1
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        if progress_cb and total > 0:
                            pct = 10 + int(50 * done / total)
                            if pct != last_pct:
                                last_pct = pct
                                progress_cb(pct, f"Downloading Debian 13 ARM64 ({done // (1024*1024)}/{total // (1024*1024)} MiB)")
                os.replace(part_path, dst_tar)
                return dst_tar
            except Exception as e:
                last_err = e
        raise RuntimeError(f"Failed to download Debian 13 ARM64 rootfs from all mirrors: {last_err}")

    def bootstrap_rootfs(self, tarball_path=None, progress_cb=None):
        """Install Debian 13 ARM64 container rootfs if not already present."""
        if os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            if progress_cb:
                progress_cb(100, "Debian 13 rootfs already installed")
            return

        parent_dir = os.path.dirname(ROOT_SRC)
        os.makedirs(parent_dir, exist_ok=True)

        local_candidates = []
        if tarball_path:
            local_candidates.append(tarball_path)
        env_tar = os.environ.get("CROS_CONTAINER_ROOTFS", "").strip()
        if env_tar:
            local_candidates.append(env_tar)
        for ext in ("tar.zst", "tar.xz", "tar.gz", "tgz"):
            local_candidates.append(os.path.join(parent_dir, f"rootfs.{ext}"))

        chosen_tar = next((p for p in local_candidates if p and os.path.isfile(p)), None)
        cleanup_tar = False
        if not chosen_tar:
            if progress_cb:
                progress_cb(5, "Resolving Debian 13 ARM64 image mirror...")
            chosen_tar = os.path.join(parent_dir, "rootfs.tar.xz")
            self._download_debian_rootfs(chosen_tar, progress_cb=progress_cb)
            cleanup_tar = True

        if progress_cb:
            progress_cb(65, f"Extracting {os.path.basename(chosen_tar)}...")
        os.makedirs(ROOT_SRC, exist_ok=True)
        tar_cmd = ["tar", "--numeric-owner"]
        if chosen_tar.endswith(".zst") or chosen_tar.endswith(".tzst"):
            tar_cmd.append("--zstd")
        elif chosen_tar.endswith(".xz"):
            tar_cmd.append("-J")
        elif chosen_tar.endswith(".gz") or chosen_tar.endswith(".tgz"):
            tar_cmd.append("-z")
        tar_cmd += ["-xf", chosen_tar, "-C", ROOT_SRC]
        subprocess.run(tar_cmd, check=True)
        if cleanup_tar and os.path.isfile(chosen_tar):
            os.remove(chosen_tar)

        if not os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            raise RuntimeError("Extracted rootfs does not contain /bin/bash")

        if progress_cb:
            progress_cb(75, "Configuring user, Wayland, and desktop packages...")

        resolv = os.path.join(ROOT_SRC, "etc/resolv.conf")
        with open(resolv, "w", encoding="utf-8") as f:
            f.write("nameserver 223.5.5.5\nnameserver 114.114.114.114\nnameserver 1.1.1.1\n")

        profile_d = os.path.join(ROOT_SRC, "etc/profile.d")
        os.makedirs(profile_d, exist_ok=True)
        with open(os.path.join(profile_d, "cros-env.sh"), "w", encoding="utf-8") as f:
            f.write(
                'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/runtime-1000}"\n'
                'export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"\n'
                'export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/tmp/runtime-1000/bus}"\n'
                'export GDK_BACKEND="${GDK_BACKEND:-wayland,x11}"\n'
                'export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-wayland;xcb}"\n'
                'export MOZ_ENABLE_WAYLAND="${MOZ_ENABLE_WAYLAND:-1}"\n'
            )

        temp_mounts = []
        try:
            for src, rel, mtype in (
                ("/dev", "dev", "--rbind"),
                ("/sys", "sys", "--rbind"),
                ("proc", "proc", "-t"),
            ):
                dst = os.path.join(ROOT_SRC, rel)
                os.makedirs(dst, exist_ok=True)
                if mtype == "-t":
                    subprocess.run(["mount", "-t", "proc", "proc", dst], check=True)
                else:
                    subprocess.run(["mount", mtype, src, dst], check=True)
                temp_mounts.append(dst)

            setup_script = (
                "export DEBIAN_FRONTEND=noninteractive\n"
                "groupadd -f -g 601 wayland || true\n"
                "groupadd -f -g 600 cras || true\n"
                f"groupadd -f -g 1000 {DEFAULT_USER} || true\n"
                f"id -u {DEFAULT_USER} >/dev/null 2>&1 || useradd -m -u 1000 -g 1000 -G sudo,wayland,cras,video,audio -s /bin/bash {DEFAULT_USER}\n"
                "apt-get update && apt-get install -y --no-install-recommends "
                "sudo locales dbus ca-certificates curl "
                "mesa-vulkan-drivers libegl-mesa0 libgl1-mesa-dri "
                "xwayland openbox pulseaudio-utils xdg-utils && "
                "sed -i 's/^# *en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen || true && "
                "locale-gen en_US.UTF-8 || true && "
                f"echo '{DEFAULT_USER} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/cros-user && "
                "chmod 0440 /etc/sudoers.d/cros-user && "
                "rm -rf /var/lib/apt/lists/*"
            )
            subprocess.run(["chroot", ROOT_SRC, "/bin/bash", "-c", setup_script], check=True)
        finally:
            for dst in reversed(temp_mounts):
                subprocess.run(["umount", "-l", dst], check=False)

        self._install_guest_helpers(ROOT_SRC)
        self.username = self._detect_existing_user()
        if progress_cb:
            progress_cb(100, "Debian 13 container ready")

    @staticmethod
    def _install_guest_helpers(root_dir):
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = (
            os.path.join(here, "guest", "xwayland-run"),
            os.path.join(os.path.dirname(os.path.dirname(here)), "guest", "xwayland-run"),
            "/usr/local/lib/cros-container/guest/xwayland-run",
        )
        src = next((p for p in candidates if os.path.isfile(p)), None)
        if not src:
            return
        dst_dir = os.path.join(root_dir, "usr/local/bin")
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, "xwayland-run")
        if not os.path.exists(dst):
            shutil.copy2(src, dst)
            os.chmod(dst, 0o755)

    def ensure_mounts(self):
        os.makedirs(ROOT_SRC, exist_ok=True)
        os.makedirs(ROOT_MNT, exist_ok=True)
        self._install_guest_helpers(ROOT_SRC)
        if not self._is_mountpoint(ROOT_MNT):
            subprocess.run(["mount", "--bind", ROOT_SRC, ROOT_MNT], check=True)
            subprocess.run(["mount", "-o", "remount,exec,dev,suid", ROOT_MNT], check=True)

        dev_dir = os.path.join(ROOT_MNT, "dev")
        if not self._is_mountpoint(dev_dir):
            subprocess.run(["mount", "--rbind", "/dev", dev_dir], check=True)
        sys_dir = os.path.join(ROOT_MNT, "sys")
        if not self._is_mountpoint(sys_dir):
            subprocess.run(["mount", "--rbind", "/sys", sys_dir], check=True)

        cros_rt = os.path.join(ROOT_MNT, "run/cros-runtime")
        os.makedirs(cros_rt, exist_ok=True)
        if not self._is_mountpoint(cros_rt) and os.path.isdir("/run/chrome"):
            subprocess.run(["mount", "--bind", "/run/chrome", cros_rt], check=True)

        cras_dir = os.path.join(ROOT_MNT, "run/cras")
        os.makedirs(cras_dir, exist_ok=True)
        if not self._is_mountpoint(cras_dir) and os.path.isdir("/run/cras"):
            subprocess.run(["mount", "--bind", "/run/cras", cras_dir], check=True)

        for host_myfiles in ("/home/chronos/user/MyFiles",):
            if os.path.isdir(host_myfiles):
                dst = os.path.join(ROOT_MNT, "mnt/chromeos/MyFiles")
                os.makedirs(dst, exist_ok=True)
                if not self._is_mountpoint(dst):
                    subprocess.run(["mount", "--bind", host_myfiles, dst], check=False)

        resolv = os.path.join(ROOT_MNT, "etc/resolv.conf")
        with open(resolv, "w", encoding="utf-8") as f:
            f.write("nameserver 223.5.5.5\nnameserver 114.114.114.114\nnameserver 1.1.1.1\n")

    def get_anchor_pid(self):
        if os.path.exists(PID_FILE):
            try:
                with open(PID_FILE, encoding="utf-8") as f:
                    pid = int(f.read().strip())
                if os.path.exists(f"/proc/{pid}/ns/pid"):
                    with open(f"/proc/{pid}/cmdline", "rb") as f:
                        cmdline = f.read()
                    if b"cros_anchor" in cmdline or b"sleep" in cmdline:
                        if b"unshare" not in cmdline:
                            return pid
            except Exception:
                pass
        return 0

    def is_running(self):
        return self.get_anchor_pid() != 0

    def start(self):
        if not os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            raise RuntimeError("Debian 13 rootfs not installed at " + ROOT_SRC)
        self.ensure_mounts()
        pid = self.get_anchor_pid()
        if pid:
            self.ensure_user(self.username)
            self._ensure_session_dbus(pid)
            return pid

        try:
            with open("/proc/sys/vm/swappiness", "w") as f:
                f.write("20")
        except OSError:
            pass

        init_cmd = (
            "mount --make-rprivate /; "
            "umount -l /run/cros-debian13/proc 2>/dev/null || true; "
            "mount -t proc proc /run/cros-debian13/proc; "
            "umount -l /run/cros-debian13/dev/pts 2>/dev/null || true; "
            "mount -t devpts devpts /run/cros-debian13/dev/pts -o newinstance,ptmxmode=0666,mode=0620,gid=5; "
            "mount --bind /run/cros-debian13/dev/pts/ptmx /run/cros-debian13/dev/ptmx; "
            "mkdir -p /run/cros-debian13/tmp/.X11-unix /run/cros-debian13/tmp/runtime-1000 /run/cros-debian13/run/user /run/cros-debian13/run/udev /run/cros-debian13/run/dbus /run/cros-debian13/.old_root; "
            "chmod 1777 /run/cros-debian13/tmp /run/cros-debian13/tmp/.X11-unix; "
            "chmod 0700 /run/cros-debian13/tmp/runtime-1000; "
            "chown 1000:1000 /run/cros-debian13/tmp/runtime-1000; "
            "ln -sfn /tmp/runtime-1000 /run/cros-debian13/run/user/1000; "
            "[ -S /run/cros-debian13/tmp/runtime-1000/wayland-0 ] || ln -sf /run/cros-runtime/wayland-0 /run/cros-debian13/tmp/runtime-1000/wayland-0; "
            "mountpoint -q /run/cros-debian13/proc/sys/fs/binfmt_misc || mount -t binfmt_misc binfmt_misc /run/cros-debian13/proc/sys/fs/binfmt_misc 2>/dev/null || true; "
            "mountpoint -q /run/cros-debian13/run/udev || mount --bind /run/udev /run/cros-debian13/run/udev 2>/dev/null || true; "
            "cd /run/cros-debian13 && pivot_root . .old_root && cd /; "
            "(/bin/umount -l /.old_root 2>/dev/null || /usr/bin/umount -l /.old_root 2>/dev/null || true); "
            "[ -x /usr/lib/systemd/systemd-binfmt ] && /usr/lib/systemd/systemd-binfmt 2>/dev/null || true; "
            "rm -f /run/dbus/pid; /usr/bin/dbus-daemon --system --fork || true; "
            "exec -a cros_anchor /usr/bin/python3 -c '\n"
            "import os, signal, time\n"
            "signal.signal(signal.SIGCHLD, lambda s, f: None)\n"
            "while True:\n"
            "    try:\n"
            "        while os.waitpid(-1, os.WNOHANG)[0] > 0:\n"
            "            pass\n"
            "    except ChildProcessError:\n"
            "        pass\n"
            "    time.sleep(1)\n"
            "'"
        )
        p = subprocess.Popen(
            ["unshare", "--pid", "--mount", "--uts", "--ipc", "--fork", "/bin/bash", "-c", init_cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        anchor_pid = 0
        for _ in range(40):
            time.sleep(0.1)
            try:
                out = subprocess.check_output(["pgrep", "-P", str(p.pid)], text=True).strip()
                if out:
                    anchor_pid = int(out.splitlines()[0])
                    break
            except subprocess.CalledProcessError:
                pass
        if not anchor_pid:
            anchor_pid = p.pid
        with open(PID_FILE, "w") as f:
            f.write(str(anchor_pid))
        subprocess.run(["nsenter", "-t", str(anchor_pid), "-u", "hostname", "penguin"], check=False)
        self.ensure_user(self.username)
        self._ensure_session_dbus(anchor_pid)
        return anchor_pid

    def _ensure_session_dbus(self, anchor_pid):
        bus_sock = os.path.join(ROOT_MNT, "tmp/runtime-1000/bus")
        try:
            out = subprocess.check_output(["pgrep", "-f", "/tmp/runtime-1000/bus"], text=True).strip()
            if out and os.path.exists(bus_sock):
                return
        except subprocess.CalledProcessError:
            pass
        if os.path.exists(bus_sock):
            try:
                os.remove(bus_sock)
            except OSError:
                pass
        groups = self._detect_host_groups()
        subprocess.run(
            [
                "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
                "/usr/bin/setpriv", "--reuid=1000", "--regid=1000", f"--groups={groups}",
                "/usr/bin/dbus-daemon", "--session", "--address=unix:path=/tmp/runtime-1000/bus", "--fork",
            ],
            check=False,
        )

    def stop(self):
        pid = self.get_anchor_pid()
        if pid:
            subprocess.run(["kill", "-TERM", str(pid)], check=False)
            time.sleep(0.3)
            subprocess.run(["kill", "-KILL", str(pid)], check=False)
        for pf in (PID_FILE, XWAYLAND_PID_FILE):
            if os.path.exists(pf):
                os.remove(pf)

    def ensure_user(self, username):
        if not username:
            username = DEFAULT_USER
        self.username = username
        passwd_path = os.path.join(ROOT_MNT, "etc/passwd")
        existing = None
        if os.path.exists(passwd_path):
            with open(passwd_path, "r") as f:
                for line in f:
                    parts = line.strip().split(":")
                    if len(parts) >= 4 and parts[2] == "1000":
                        existing = parts[0]
                        break
        if existing != username:
            anchor = self.get_anchor_pid()
            if anchor:
                subprocess.run(
                    ["nsenter", "-t", str(anchor), "-p", "-m", "pkill", "-9", "-u", "1000"],
                    check=False,
                )
        if existing is None:
            cmd = (
                "groupadd -f -g 601 wayland && groupadd -f -g 600 cras && "
                f"groupadd -f -g 1000 {username} && "
                f"useradd -m -u 1000 -g 1000 -G sudo,wayland,cras,video,audio -s /bin/bash {username} && "
                f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/cros-user && "
                "chmod 0440 /etc/sudoers.d/cros-user"
            )
        elif existing != username:
            cmd = (
                f"usermod -l {username} -d /home/{username} -m {existing} || true; "
                f"groupmod -n {username} {existing} || true; "
                "groupadd -f -g 601 wayland || true; groupadd -f -g 600 cras || true; "
                f"usermod -aG sudo,wayland,cras,video,audio {username} || true; "
                f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/cros-user && "
                "chmod 0440 /etc/sudoers.d/cros-user"
            )
        else:
            cmd = f"usermod -aG sudo,wayland,cras,video,audio {username} || true"
        if cmd:
            subprocess.run(["chroot", ROOT_MNT, "/bin/bash", "-c", cmd], check=False)
        return username

    def _user_env(self, username):
        env = {
            "HOME": f"/home/{username}",
            "USER": username,
            "LOGNAME": username,
            "PWD": f"/home/{username}",
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "TERM": "xterm-256color",
            "LANG": "en_US.UTF-8",
            "XDG_RUNTIME_DIR": "/tmp/runtime-1000",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/runtime-1000/bus",
            "WAYLAND_DISPLAY": "wayland-0",
            "SDL_VIDEODRIVER": "wayland",
            "XDG_SESSION_TYPE": "wayland",
            "GDK_BACKEND": "wayland,x11",
            "QT_QPA_PLATFORM": "wayland;xcb",
            "MOZ_ENABLE_WAYLAND": "1",
            "ELECTRON_OZONE_PLATFORM_HINT": "auto",
        }
        icds = self._detect_vulkan_icds(ROOT_MNT)
        if icds:
            env["VK_ICD_FILENAMES"] = ":".join(icds)
        if os.path.isdir(os.path.join(ROOT_MNT, "usr/local/lib/dri")):
            env["LIBGL_DRIVERS_PATH"] = "/usr/local/lib/dri"
        if os.path.isdir(os.path.join(ROOT_MNT, "usr/local/lib")):
            env["LD_LIBRARY_PATH"] = "/usr/local/lib:/usr/local/lib/aarch64-linux-gnu"

        try:
            with socket.create_connection(("127.0.0.1", 7897), 0.15):
                proxy = "http://127.0.0.1:7897"
                env["http_proxy"] = proxy
                env["https_proxy"] = proxy
                env["HTTP_PROXY"] = proxy
                env["HTTPS_PROXY"] = proxy
        except OSError:
            pass
        return env

    def exec_xwayland(self, argv, username=None, width=1600, height=1068):
        """Launch a GUI application inside an isolated rootful Xwayland wrapper if available."""
        xwr = os.path.join(ROOT_MNT, "usr/local/bin/xwayland-run")
        if os.path.exists(xwr):
            xw_cmd = [
                "/usr/bin/env",
                f"XWL_GEOM={width}x{height}",
                "/usr/local/bin/xwayland-run",
                *argv,
            ]
            return self.exec_detached(xw_cmd, username=username)
        return self.exec_detached(argv, username=username)

    def exec_gamescope(self, argv, username=None, width=1600, height=1068, refresh=60):
        return self.exec_xwayland(argv, username=username, width=width, height=height)

    def exec_detached(self, argv, username=None, anchor_pid=None):
        if not anchor_pid:
            anchor_pid = self.start()
        username = username or self.username
        env = self._user_env(username)
        env_args = [f"{k}={v}" for k, v in env.items()]
        groups = self._detect_host_groups()
        cmd = [
            "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
            "/usr/bin/setpriv", "--reuid=1000", "--regid=1000", f"--groups={groups}",
            "/usr/bin/env", "-i", *env_args,
            *argv,
        ]
        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=open("/tmp/cros-container-apps.log", "a"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def exec_sync(self, argv, as_root=False):
        anchor_pid = self.start()
        if as_root:
            cmd = [
                "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
                *argv,
            ]
        else:
            env = self._user_env(self.username)
            env_args = [f"{k}={v}" for k, v in env.items()]
            groups = self._detect_host_groups()
            cmd = [
                "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
                "/usr/bin/setpriv", "--reuid=1000", "--regid=1000", f"--groups={groups}",
                "/usr/bin/env", "-i", *env_args,
                *argv,
            ]
        return subprocess.run(cmd, capture_output=True, text=True)

    def desktop_app_dirs(self):
        dirs = [
            os.path.join(ROOT_MNT, "usr/share/applications"),
            os.path.join(ROOT_MNT, "usr/local/share/applications"),
        ]
        dirs.extend(sorted(glob.glob(f"{ROOT_MNT}/opt/apps/*/entries/applications")))
        return [d for d in dirs if os.path.isdir(d)]

    def scan_desktop_apps(self):
        apps = []
        seen_ids = set()
        for app_dir in self.desktop_app_dirs():
            for fname in sorted(os.listdir(app_dir)):
                if not fname.endswith(".desktop"):
                    continue
                did = fname[:-8]
                if did in seen_ids:
                    continue
                fpath = os.path.join(app_dir, fname)
                cp = configparser.ConfigParser(interpolation=None)
                try:
                    cp.read(fpath, encoding="utf-8")
                except Exception:
                    continue
                if "Desktop Entry" not in cp:
                    continue
                de = cp["Desktop Entry"]
                if de.get("Type") != "Application":
                    continue
                if de.get("NoDisplay", "").lower() == "true" or de.get("Hidden", "").lower() == "true":
                    continue
                if de.get("Terminal", "").lower() == "true":
                    continue
                seen_ids.add(did)
                name = de.get("Name[zh_CN]") or de.get("Name", did)
                exec_cmd = de.get("Exec", "")
                icon = de.get("Icon", "")
                wm_class = de.get("StartupWMClass", "")
                mimes = [m for m in de.get("MimeType", "").split(";") if m]
                apps.append({
                    "desktop_file_id": did,
                    "name": name,
                    "exec": exec_cmd,
                    "icon": icon,
                    "wm_class": wm_class,
                    "categories": de.get("Categories", ""),
                    "mime_types": mimes,
                    "no_display": False,
                })
        return apps

    def find_icon_png(self, icon_name):
        if not icon_name:
            return b""
        if icon_name.startswith("/"):
            p = os.path.join(ROOT_MNT, icon_name.lstrip("/"))
            if os.path.isfile(p) and p.lower().endswith((".png", ".svg")):
                return open(p, "rb").read()
        stem = icon_name[:-4] if icon_name.lower().endswith((".png", ".svg", ".xpm")) else icon_name
        patterns = [
            f"{ROOT_MNT}/usr/share/icons/hicolor/256x256/apps/{stem}.png",
            f"{ROOT_MNT}/usr/share/icons/hicolor/128x128/apps/{stem}.png",
            f"{ROOT_MNT}/usr/share/icons/hicolor/96x96/apps/{stem}.png",
            f"{ROOT_MNT}/usr/share/icons/hicolor/64x64/apps/{stem}.png",
            f"{ROOT_MNT}/usr/share/icons/hicolor/48x48/apps/{stem}.png",
            f"{ROOT_MNT}/usr/share/icons/*/*/apps/{stem}.png",
            f"{ROOT_MNT}/usr/share/pixmaps/{stem}.png",
            f"{ROOT_MNT}/opt/apps/*/entries/icons/hicolor/*/apps/{stem}.png",
            f"{ROOT_MNT}/opt/apps/*/entries/icons/{stem}.png",
            f"{ROOT_MNT}/usr/share/icons/hicolor/scalable/apps/{stem}.svg",
            f"{ROOT_MNT}/opt/apps/*/entries/icons/hicolor/scalable/apps/{stem}.svg",
            f"{ROOT_MNT}/usr/share/pixmaps/{stem}.svg",
        ]
        for pat in patterns:
            hits = glob.glob(pat)
            if hits:
                with open(hits[0], "rb") as f:
                    return f.read()
        return b""

    def share_host_path(self, host_path, guest_subpath):
        dst = os.path.join(ROOT_MNT, "mnt/chromeos", guest_subpath.lstrip("/"))
        if os.path.isfile(host_path):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.exists(dst):
                open(dst, "a").close()
                subprocess.run(["mount", "--bind", host_path, dst], check=True)
            return "/mnt/chromeos/" + guest_subpath.lstrip("/")
        os.makedirs(dst, exist_ok=True)
        if not self._is_mountpoint(dst) and os.path.exists(host_path):
            subprocess.run(["mount", "--bind", host_path, dst], check=True)
        return "/mnt/chromeos/" + guest_subpath.lstrip("/")

    def unshare_guest_path(self, guest_path):
        dst = os.path.join(ROOT_MNT, guest_path.lstrip("/"))
        if self._is_mountpoint(dst):
            subprocess.run(["umount", dst], check=False)
