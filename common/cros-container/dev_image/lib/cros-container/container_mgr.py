import os
import socket
import subprocess
import time
import shutil
import glob
import configparser

ROOT_SRC = "/mnt/stateful_partition/debian13/rootfs"
ROOT_MNT = "/run/cros-debian13"
PID_FILE = "/run/cros-container-anchor.pid"
XWAYLAND_PID_FILE = "/run/cros-container-xwayland.pid"
DEFAULT_USER = "chronos"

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

    def ensure_mounts(self):
        os.makedirs(ROOT_SRC, exist_ok=True)
        os.makedirs(ROOT_MNT, exist_ok=True)
        if not self._is_mountpoint(ROOT_MNT):
            subprocess.run(["mount", "--bind", ROOT_SRC, ROOT_MNT], check=True)
            subprocess.run(["mount", "-o", "remount,exec,dev,suid", ROOT_MNT], check=True)

        # Ensure /dev, /sys, /dev/pts, /dev/shm, /run/cros-runtime, /run/cras, /mnt/chromeos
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

        # Share MyFiles by default under /mnt/chromeos/MyFiles
        for host_myfiles in ("/home/chronos/user/MyFiles",):
            if os.path.isdir(host_myfiles):
                dst = os.path.join(ROOT_MNT, "mnt/chromeos/MyFiles")
                os.makedirs(dst, exist_ok=True)
                if not self._is_mountpoint(dst):
                    subprocess.run(["mount", "--bind", host_myfiles, dst], check=False)

        # DNS
        resolv = os.path.join(ROOT_MNT, "etc/resolv.conf")
        with open(resolv, "w") as f:
            f.write("nameserver 223.5.5.5\nnameserver 114.114.114.114\n")

    def get_anchor_pid(self):
        if os.path.exists(PID_FILE):
            try:
                pid = int(open(PID_FILE).read().strip())
                if os.path.exists(f"/proc/{pid}/ns/pid"):
                    cmdline = open(f"/proc/{pid}/cmdline", "rb").read()
                    if b"cros_anchor" in cmdline or b"sleep" in cmdline:
                        # Must NOT be the outer `unshare` process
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

        # Launch PID+Mount+UTS+IPC namespace anchor with /proc mounted inside namespace
        # Mount /dev/shm and /tmp cleanly inside namespace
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
            ["unshare", "--pid", "--mount", "--uts", "--ipc", "--fork",
             "/bin/bash", "-c", init_cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Wait for the unshare child (`PID 1` inside child pidns)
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
        subprocess.run([
            "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
            "/usr/bin/setpriv", "--reuid=1000", "--regid=1000", "--groups=1000,601,600,27,18",
            "/usr/bin/dbus-daemon", "--session", "--address=unix:path=/tmp/runtime-1000/bus", "--fork"
        ], check=False)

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
        cmd = None
        if existing != username:
            # Stop Xwayland / user procs before usermod renames UID 1000
            anchor = self.get_anchor_pid()
            if anchor:
                subprocess.run(
                    ["nsenter", "-t", str(anchor), "-p", "-m", "pkill", "-9", "-u", "1000"],
                    check=False,
                )
        if existing is None:
            cmd = (
                f"groupadd -f -g 1000 {username} && "
                f"useradd -m -u 1000 -g 1000 -G sudo,wayland,cras,video,audio -s /bin/bash {username} && "
                f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/cros-user && "
                f"chmod 0440 /etc/sudoers.d/cros-user"
            )
        elif existing != username:
            cmd = (
                f"usermod -l {username} -d /home/{username} -m {existing} || true; "
                f"groupmod -n {username} {existing} || true; "
                f"usermod -aG sudo,wayland,cras,video,audio {username} || true; "
                f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/cros-user && "
                f"chmod 0440 /etc/sudoers.d/cros-user"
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
            "VK_ICD_FILENAMES": "/usr/local/share/vulkan/icd.d/freedreno_icd.aarch64.json",
            "LIBGL_DRIVERS_PATH": "/usr/local/lib/dri",
            "LD_LIBRARY_PATH": "/usr/local/lib:/usr/local/lib/aarch64-linux-gnu",
        }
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
        """Launch a GUI application inside an isolated rootful Xwayland + Openbox window."""
        xw_cmd = [
            "/usr/bin/env",
            f"XWL_GEOM={width}x{height}",
            "/usr/local/bin/xwayland-run",
            *argv,
        ]
        return self.exec_detached(xw_cmd, username=username)

    def exec_gamescope(self, argv, username=None, width=1600, height=1068, refresh=60):
        """Deprecated: route to rootful Xwayland + Openbox without gamescope."""
        return self.exec_xwayland(argv, username=username, width=width, height=height)

    def exec_detached(self, argv, username=None, anchor_pid=None):
        if not anchor_pid:
            anchor_pid = self.start()
        username = username or self.username
        env = self._user_env(username)
        env_args = [f"{k}={v}" for k, v in env.items()]
        cmd = [
            "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
            "/usr/bin/setpriv", "--reuid=1000", "--regid=1000", "--groups=1000,601,600,27,18,222,258,403,85",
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
                *argv
            ]
        else:
            env = self._user_env(self.username)
            env_args = [f"{k}={v}" for k, v in env.items()]
            cmd = [
                "nsenter", "-t", str(anchor_pid), "-p", "-m", "-u", "-i", "-r", "-w",
                "/usr/bin/setpriv", "--reuid=1000", "--regid=1000", "--groups=1000,601,600,27,18,222,258,403,85",
                "/usr/bin/env", "-i", *env_args,
                *argv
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
                return open(hits[0], "rb").read()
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