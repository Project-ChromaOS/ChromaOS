#!/usr/bin/env python3
import json
import os
import shlex
import socket
import struct
import subprocess
import sys
import threading

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pb
from container_mgr import ContainerManager, ROOT_MNT, ROOT_SRC

STATE_FILE = "/mnt/stateful_partition/debian13/state.json"
TERMINA_DLC_ROOT = "/run/imageloader/termina-dlc/package/root"


def log(msg):
    line = f"[{os.getpid()}] {msg}\n"
    sys.stdout.write(line)
    sys.stdout.flush()


def load_state():
    has_rootfs = os.path.exists(os.path.join(ROOT_SRC, "bin/bash"))
    default = {
        "dlc_installed": False,
        "disk_created": True,
        "container_created": has_rootfs,
        "owner_id": "",
        "username": "chronos",
        "disk_size": 10 * 1024 * 1024 * 1024,
    }
    if os.path.exists(STATE_FILE):
        try:
            d = json.load(open(STATE_FILE))
            default.update(d)
        except Exception:
            pass
    return default


def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(st, f, indent=2)


def encode_dlc_state(dlc_id, installed=True):
    if installed:
        return (
            pb.f_varint(1, 2)
            + pb.f_bytes(2, dlc_id)
            + pb.f_bytes(3, TERMINA_DLC_ROOT)
            + pb.f_double(4, 1.0)
            + pb.f_bytes(5, "org.chromium.DlcServiceInterface.NONE")
            + pb.f_bool(6, True)
            + pb.f_bytes(7, ROOT_SRC)
        )
    return (
        pb.f_varint(1, 0)
        + pb.f_bytes(2, dlc_id)
        + pb.f_double(4, 0.0)
        + pb.f_bytes(5, "org.chromium.DlcServiceInterface.NONE")
    )


def encode_os_release():
    return (
        pb.f_bytes(1, "Debian GNU/Linux 13 (trixie)")
        + pb.f_bytes(2, "Debian GNU/Linux")
        + pb.f_bytes(3, "13 (trixie)")
        + pb.f_bytes(4, "13")
        + pb.f_bytes(5, "debian")
    )


def encode_vm_info(pid, handle=1):
    ip_int = struct.unpack("!I", socket.inet_aton("100.115.92.2"))[0]
    return (
        pb.f_fixed32(1, ip_int)
        + pb.f_varint(2, 3)
        + pb.f_varint(3, pid)
        + pb.f_varint(4, handle)
        + pb.f_bytes(5, "cros-container-token")
        + pb.f_varint(6, 0)
    )


def dir_disk_usage():
    os.makedirs(os.path.dirname(ROOT_SRC), exist_ok=True)
    target = ROOT_SRC if os.path.exists(ROOT_SRC) else os.path.dirname(ROOT_SRC)
    st = os.statvfs(target)
    avail = st.f_bavail * st.f_frsize
    used = 700 * 1024 * 1024
    return used, avail


class DlcServiceProxy(dbus.service.Object):
    def __init__(self, bus, state):
        super().__init__(bus, "/org/chromium/DlcService")
        self.bus = bus
        self.state = state

    def _real_iface(self):
        obj = self.bus.get_object("org.chromium.DlcRealSvc", "/org/chromium/DlcService")
        return dbus.Interface(obj, "org.chromium.DlcServiceInterface")

    @dbus.service.signal("org.chromium.DlcServiceInterface", signature="ay")
    def DlcStateChanged(self, dlc_state_bytes):
        pass

    @dbus.service.method("org.chromium.DlcServiceInterface", in_signature="ay", out_signature="")
    def Install(self, req_bytes):
        f = pb.decode_fields(bytes(req_bytes))
        dlc_id = pb.get_str(f, 1)
        log(f"DlcService.Install id={dlc_id}")
        if dlc_id == "termina-dlc":
            os.makedirs(TERMINA_DLC_ROOT, exist_ok=True)
            self.state["dlc_installed"] = True
            save_state(self.state)
            st_bytes = encode_dlc_state("termina-dlc", True)
            GLib.idle_add(lambda: (self.DlcStateChanged(dbus.ByteArray(st_bytes)), False)[1])
            return
        self._real_iface().Install(req_bytes)

    @dbus.service.method("org.chromium.DlcServiceInterface", in_signature="s", out_signature="")
    def Uninstall(self, dlc_id):
        log(f"DlcService.Uninstall id={dlc_id}")
        if dlc_id == "termina-dlc":
            self.state["dlc_installed"] = False
            save_state(self.state)
            st_bytes = encode_dlc_state("termina-dlc", False)
            GLib.idle_add(lambda: (self.DlcStateChanged(dbus.ByteArray(st_bytes)), False)[1])
            return
        self._real_iface().Uninstall(dlc_id)

    @dbus.service.method("org.chromium.DlcServiceInterface", in_signature="s", out_signature="")
    def Purge(self, dlc_id):
        log(f"DlcService.Purge id={dlc_id}")
        if dlc_id == "termina-dlc":
            self.state["dlc_installed"] = False
            save_state(self.state)
            st_bytes = encode_dlc_state("termina-dlc", False)
            GLib.idle_add(lambda: (self.DlcStateChanged(dbus.ByteArray(st_bytes)), False)[1])
            return
        self._real_iface().Purge(dlc_id)

    @dbus.service.method("org.chromium.DlcServiceInterface", in_signature="s", out_signature="ay")
    def GetDlcState(self, dlc_id):
        log(f"DlcService.GetDlcState id={dlc_id}")
        if dlc_id == "termina-dlc":
            os.makedirs(TERMINA_DLC_ROOT, exist_ok=True)
            return dbus.ByteArray(encode_dlc_state("termina-dlc", self.state.get("dlc_installed", False)))
        return self._real_iface().GetDlcState(dlc_id)

    @dbus.service.method("org.chromium.DlcServiceInterface", in_signature="", out_signature="ay")
    def GetExistingDlcs(self):
        log("DlcService.GetExistingDlcs")
        raw = bytes(self._real_iface().GetExistingDlcs())
        if self.state.get("dlc_installed"):
            info = (
                pb.f_bytes(1, "termina-dlc")
                + pb.f_bytes(2, "Termina Container (Debian 13)")
                + pb.f_bytes(3, "Native ARM64 Debian 13 trixie Linux container")
                + pb.f_varint(4, 700 * 1024 * 1024)
                + pb.f_bool(5, True)
            )
            raw = raw + pb.f_bytes(1, info)
        return dbus.ByteArray(raw)

    @dbus.service.method("org.chromium.DlcServiceInterface", in_signature="ay", out_signature="ay")
    def GetInstalled2(self, req_bytes):
        log("DlcService.GetInstalled2")
        raw = bytes(self._real_iface().GetInstalled2(req_bytes))
        if self.state.get("dlc_installed"):
            raw = raw + pb.f_bytes(1, encode_dlc_state("termina-dlc", True))
        return dbus.ByteArray(raw)


class VmConciergeService(dbus.service.Object):
    def __init__(self, bus, mgr, state, cicerone):
        super().__init__(bus, "/org/chromium/VmConcierge")
        self.bus = bus
        self.mgr = mgr
        self.state = state
        self.cicerone = cicerone

    @dbus.service.signal("org.chromium.VmConcierge", signature="ay")
    def VmStartedSignal(self, data):
        pass

    @dbus.service.signal("org.chromium.VmConcierge", signature="ay")
    def VmStoppedSignal(self, data):
        pass

    @dbus.service.signal("org.chromium.VmConcierge", signature="ay")
    def VmStoppingSignal(self, data):
        pass

    @dbus.service.signal("org.chromium.VmConcierge", signature="ay")
    def DiskImageProgress(self, data):
        pass

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def GetVmLaunchAllowed(self, req):
        log("VmConcierge.GetVmLaunchAllowed")
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def ListVms(self, req):
        f = pb.decode_fields(bytes(req))
        owner = pb.get_str(f, 1)
        log(f"VmConcierge.ListVms owner={owner}")
        out = pb.f_bool_always(1, True)
        if self.mgr.is_running():
            ext = (
                pb.f_bytes(1, "termina")
                + pb.f_bytes(2, owner or self.state.get("owner_id", ""))
                + pb.f_bytes(3, encode_vm_info(self.mgr.get_anchor_pid()))
                + pb.f_varint(4, 2)
            )
            out += pb.f_bytes(3, ext)
        return dbus.ByteArray(out)

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def GetVmInfo(self, req):
        f = pb.decode_fields(bytes(req))
        name = pb.get_str(f, 1)
        if name == "termina" and self.mgr.is_running():
            pid = self.mgr.get_anchor_pid()
            log(f"VmConcierge.GetVmInfo name={name} -> RUNNING pid={pid}")
            return dbus.ByteArray(pb.f_bool_always(1, True) + pb.f_bytes(2, encode_vm_info(pid)))
        return dbus.ByteArray(pb.f_bool_always(1, False))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ayah", out_signature="ay")
    def CreateDiskImage(self, req, fds):
        for fd in fds:
            try:
                os.close(fd.take())
            except Exception:
                pass
        f = pb.decode_fields(bytes(req))
        owner = pb.get_str(f, 1)
        name = pb.get_str(f, 2) or "termina"
        sz = pb.get_int(f, 3) or self.state["disk_size"]
        log(f"VmConcierge.CreateDiskImage owner={owner} name={name} size={sz}")
        self.state["disk_created"] = True
        self.state["owner_id"] = owner
        self.state["disk_size"] = sz
        save_state(self.state)
        return dbus.ByteArray(pb.f_varint(1, 1) + pb.f_bytes(2, ROOT_SRC))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def DestroyDiskImage(self, req):
        f = pb.decode_fields(bytes(req))
        name = pb.get_str(f, 2)
        log(f"VmConcierge.DestroyDiskImage name={name}")
        self.mgr.stop()
        self.state["disk_created"] = False
        self.state["container_created"] = False
        save_state(self.state)
        return dbus.ByteArray(pb.f_varint(1, 1))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def ListVmDisks(self, req):
        f = pb.decode_fields(bytes(req))
        owner = pb.get_str(f, 1)
        log(f"VmConcierge.ListVmDisks owner={owner}")
        used, avail = dir_disk_usage()
        out = pb.f_bool_always(1, True)
        if self.state.get("disk_created", True):
            dinfo = (
                pb.f_bytes(1, "termina")
                + pb.f_varint(2, 0)
                + pb.f_varint(3, used)
                + pb.f_varint(4, used)
                + pb.f_varint(5, avail)
                + pb.f_varint(6, 0)
                + pb.f_bytes(7, ROOT_SRC)
                + pb.f_bool_always(8, False)
            )
            out += pb.f_bytes(2, dinfo) + pb.f_varint(4, used)
        return dbus.ByteArray(out)

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def DiskImageStatus(self, req):
        return dbus.ByteArray(pb.f_varint(2, 1))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def ResizeDiskImage(self, req):
        return dbus.ByteArray(pb.f_varint(1, 1))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ayah", out_signature="ay")
    def StartVm(self, req, fds):
        for fd in fds:
            try:
                os.close(fd.take())
            except Exception:
                pass
        f = pb.decode_fields(bytes(req))
        name = pb.get_str(f, 4) or "termina"
        owner = pb.get_str(f, 7) or self.state.get("owner_id", "")
        vm_user = pb.get_str(f, 56) or self.state.get("username", "chronos")
        log(f"VmConcierge.StartVm name={name} owner={owner} user={vm_user}")
        os.makedirs(TERMINA_DLC_ROOT, exist_ok=True)
        self.state["owner_id"] = owner
        save_state(self.state)

        if os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            pid = self.mgr.start()
        else:
            # First-time setup: CreateLxdContainer will bootstrap Debian 13 rootfs;
            # expose lightweight VM anchor status so Tremplin phase proceeds cleanly.
            pid = os.getpid()
        vminfo = encode_vm_info(pid)

        def _emit():
            sig = pb.f_bytes(1, name) + pb.f_bytes(2, owner) + pb.f_bytes(3, vminfo) + pb.f_varint(4, 2)
            self.VmStartedSignal(dbus.ByteArray(sig))
            self.cicerone.emit_tremplin_started(name, owner)
            return False

        GLib.timeout_add(150, _emit)
        return dbus.ByteArray(pb.f_bool_always(1, True) + pb.f_bytes(3, vminfo) + pb.f_varint(4, 2))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def StopVm(self, req):
        f = pb.decode_fields(bytes(req))
        name = pb.get_str(f, 1) or "termina"
        owner = pb.get_str(f, 2) or self.state.get("owner_id", "")
        log(f"VmConcierge.StopVm name={name} owner={owner}")
        self.mgr.stop()
        sig_c = pb.f_bytes(1, name) + pb.f_bytes(2, "penguin") + pb.f_bytes(3, owner)
        self.cicerone.ContainerShutdown(dbus.ByteArray(sig_c))
        sig_v = pb.f_bytes(1, name) + pb.f_bytes(2, owner) + pb.f_varint(4, 3)
        self.VmStoppedSignal(dbus.ByteArray(sig_v))
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def SetUpVmUser(self, req):
        f = pb.decode_fields(bytes(req))
        username = pb.get_str(f, 3) or self.state.get("username", "chronos")
        log(f"VmConcierge.SetUpVmUser username={username}")
        if os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            self.mgr.ensure_user(username)
        self.state["username"] = username
        save_state(self.state)
        return dbus.ByteArray(pb.f_bool_always(1, True) + pb.f_bytes(3, username))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def ModifyFakePowerConfig(self, req):
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def SetVmCpuRestriction(self, req):
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def ReclaimVmMemory(self, req):
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmConcierge", in_signature="ay", out_signature="ay")
    def GetVmEnterpriseReportingInfo(self, req):
        return dbus.ByteArray(pb.f_bool_always(1, True) + pb.f_bytes(3, os.uname().release))


class VmCiceroneService(dbus.service.Object):
    def __init__(self, bus, mgr, state):
        super().__init__(bus, "/org/chromium/VmCicerone")
        self.bus = bus
        self.mgr = mgr
        self.state = state
        self._bootstrap_lock = threading.Lock()
        self._last_apps_sig = (
            self._compute_apps_sig() if (state.get("container_created") and mgr.is_running()) else None
        )
        GLib.timeout_add_seconds(3, self._watch_apps)
        if state.get("container_created") and mgr.is_running():
            GLib.timeout_add_seconds(
                1, lambda: (self.push_app_list("termina", "penguin", self.state.get("owner_id", "")), False)[1]
            )

    def _compute_apps_sig(self):
        sig = []
        for d in self.mgr.desktop_app_dirs():
            try:
                for fn in sorted(os.listdir(d)):
                    if fn.endswith(".desktop"):
                        p = os.path.join(d, fn)
                        try:
                            sig.append((p, os.stat(p).st_mtime_ns))
                        except OSError:
                            pass
            except OSError:
                pass
        return tuple(sig)

    def _watch_apps(self):
        try:
            if self.state.get("container_created") and self.mgr.is_running():
                sig = self._compute_apps_sig()
                if self._last_apps_sig is None:
                    self._last_apps_sig = sig
                elif sig != self._last_apps_sig:
                    self._last_apps_sig = sig
                    owner = self.state.get("owner_id", "")
                    log("Detected .desktop app change inside container, refreshing ChromeOS app list")
                    self.push_app_list("termina", "penguin", owner)
        except Exception as e:
            log(f"app watch error: {e}")
        return True

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def TremplinStarted(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def StartLxdProgress(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def LxdContainerCreated(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def LxdContainerDownloading(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def LxdContainerDeleted(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def LxdContainerStarting(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def ContainerStarted(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def ContainerShutdown(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def InstallLinuxPackageProgress(self, data):
        pass

    @dbus.service.signal("org.chromium.VmCicerone", signature="ay")
    def PendingAppListUpdates(self, data):
        pass

    def emit_tremplin_started(self, vm_name, owner_id):
        log(f"Emit TremplinStarted vm={vm_name} owner={owner_id}")
        self.TremplinStarted(dbus.ByteArray(pb.f_bytes(1, vm_name) + pb.f_bytes(2, owner_id)))

    def push_app_list(self, vm_name, container_name, owner_id):
        apps = self.mgr.scan_desktop_apps()
        app_msgs = b""
        for a in apps:
            entry = pb.f_bytes(1, "") + pb.f_bytes(2, a["name"])
            loc_str = pb.f_bytes(1, entry)
            app_pb = pb.f_bytes(1, a["desktop_file_id"]) + pb.f_bytes(2, loc_str)
            for m in a["mime_types"]:
                app_pb += pb.f_bytes(4, m)
            app_pb += pb.f_bool_always(5, a["no_display"])
            if a["wm_class"]:
                app_pb += pb.f_bytes(6, a["wm_class"])
            if a["exec"]:
                app_pb += pb.f_bytes(12, a["exec"])
            app_pb += pb.f_bool_always(13, False)
            app_msgs += pb.f_bytes(1, app_pb)
        alist = (
            app_msgs
            + pb.f_bytes(2, vm_name)
            + pb.f_bytes(3, container_name)
            + pb.f_bytes(4, owner_id)
            + pb.f_varint(5, 0)
        )
        try:
            obj = self.bus.get_object("org.chromium.VmApplicationsService", "/org/chromium/VmApplicationsService")
            iface = dbus.Interface(obj, "org.chromium.VmApplicationsService")
            iface.UpdateApplicationList(dbus.ByteArray(alist))
            log(f"Pushed {len(apps)} apps to VmApplicationsService")
        except Exception as e:
            log(f"UpdateApplicationList error: {e}")

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def StartLxd(self, req):
        f = pb.decode_fields(bytes(req))
        vm_name = pb.get_str(f, 1) or "termina"
        owner = pb.get_str(f, 2) or self.state.get("owner_id", "")
        log(f"VmCicerone.StartLxd vm={vm_name} owner={owner}")

        def _emit():
            sig = pb.f_bytes(1, vm_name) + pb.f_bytes(2, owner) + pb.f_varint(3, 3)
            self.StartLxdProgress(dbus.ByteArray(sig))
            return False

        GLib.timeout_add(100, _emit)
        return dbus.ByteArray(pb.f_varint(1, 2))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def CreateLxdContainer(self, req):
        f = pb.decode_fields(bytes(req))
        vm_name = pb.get_str(f, 1) or "termina"
        cname = pb.get_str(f, 2) or "penguin"
        owner = pb.get_str(f, 3) or self.state.get("owner_id", "")
        log(f"VmCicerone.CreateLxdContainer vm={vm_name} cname={cname} owner={owner}")
        self.state["owner_id"] = owner

        if os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            self.state["container_created"] = True
            save_state(self.state)
            return dbus.ByteArray(pb.f_varint(1, 2))  # EXISTS

        def _bootstrap_worker():
            with self._bootstrap_lock:
                try:
                    def _prog(pct, msg):
                        log(f"Bootstrap progress {pct}%: {msg}")
                        def _emit_dl():
                            sig = (
                                pb.f_bytes(1, vm_name)
                                + pb.f_bytes(2, cname)
                                + pb.f_bytes(3, owner)
                                + pb.f_varint(4, max(0, min(100, int(pct))))
                            )
                            self.LxdContainerDownloading(dbus.ByteArray(sig))
                            return False
                        GLib.idle_add(_emit_dl)

                    self.mgr.bootstrap_rootfs(progress_cb=_prog)
                    self.state["container_created"] = True
                    save_state(self.state)

                    def _emit_done():
                        sig = (
                            pb.f_bytes(1, vm_name)
                            + pb.f_bytes(2, cname)
                            + pb.f_bytes(3, owner)
                            + pb.f_varint(4, 1)
                        )
                        self.LxdContainerCreated(dbus.ByteArray(sig))
                        return False

                    GLib.idle_add(_emit_done)
                except Exception as exc:
                    log(f"CreateLxdContainer bootstrap FAILED: {exc}")

                    def _emit_fail():
                        sig = (
                            pb.f_bytes(1, vm_name)
                            + pb.f_bytes(2, cname)
                            + pb.f_bytes(3, owner)
                            + pb.f_varint(4, 3)  # FAILED
                            + pb.f_bytes(5, str(exc)[:300])
                        )
                        self.LxdContainerCreated(dbus.ByteArray(sig))
                        return False

                    GLib.idle_add(_emit_fail)

        threading.Thread(target=_bootstrap_worker, daemon=True).start()
        return dbus.ByteArray(pb.f_varint(1, 1))  # CREATING

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def DeleteLxdContainer(self, req):
        f = pb.decode_fields(bytes(req))
        vm_name = pb.get_str(f, 1) or "termina"
        cname = pb.get_str(f, 2) or "penguin"
        owner = pb.get_str(f, 3) or self.state.get("owner_id", "")
        log(f"VmCicerone.DeleteLxdContainer vm={vm_name} cname={cname}")
        self.mgr.stop()
        self.state["container_created"] = False
        save_state(self.state)

        def _emit():
            sig = pb.f_bytes(1, vm_name) + pb.f_bytes(2, cname) + pb.f_bytes(3, owner) + pb.f_varint(4, 1)
            self.LxdContainerDeleted(dbus.ByteArray(sig))
            return False

        GLib.timeout_add(100, _emit)
        return dbus.ByteArray(pb.f_varint(1, 1))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def StartLxdContainer(self, req):
        f = pb.decode_fields(bytes(req))
        vm_name = pb.get_str(f, 1) or "termina"
        cname = pb.get_str(f, 2) or "penguin"
        owner = pb.get_str(f, 3) or self.state.get("owner_id", "")
        log(f"VmCicerone.StartLxdContainer vm={vm_name} cname={cname} owner={owner}")

        if not os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            with self._bootstrap_lock:
                if not os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
                    self.mgr.bootstrap_rootfs()

        self.state["container_created"] = True
        self.state["owner_id"] = owner
        save_state(self.state)
        self.mgr.start()
        username = self.mgr.username
        os_rel = encode_os_release()

        def _emit():
            sig = (
                pb.f_bytes(1, vm_name)
                + pb.f_bytes(2, cname)
                + pb.f_bytes(3, owner)
                + pb.f_bytes(4, username)
                + pb.f_bytes(5, f"/home/{username}")
                + pb.f_bytes(6, "100.115.92.2")
                + pb.f_bytes(8, "cros-container-token")
            )
            self.ContainerStarted(dbus.ByteArray(sig))
            self.push_app_list(vm_name, cname, owner)
            return False

        GLib.timeout_add(150, _emit)
        return dbus.ByteArray(pb.f_varint(1, 2) + pb.f_bytes(3, os_rel))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def StopLxdContainer(self, req):
        f = pb.decode_fields(bytes(req))
        vm_name = pb.get_str(f, 1) or "termina"
        cname = pb.get_str(f, 2) or "penguin"
        owner = pb.get_str(f, 3) or self.state.get("owner_id", "")
        log(f"VmCicerone.StopLxdContainer vm={vm_name} cname={cname}")
        self.mgr.stop()
        sig = pb.f_bytes(1, vm_name) + pb.f_bytes(2, cname) + pb.f_bytes(3, owner)
        self.ContainerShutdown(dbus.ByteArray(sig))
        return dbus.ByteArray(pb.f_varint(1, 1))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def GetLxdContainerUsername(self, req):
        log("VmCicerone.GetLxdContainerUsername")
        u = self.mgr.username
        return dbus.ByteArray(pb.f_varint(1, 1) + pb.f_bytes(2, u) + pb.f_bytes(4, f"/home/{u}"))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def SetUpLxdContainerUser(self, req):
        f = pb.decode_fields(bytes(req))
        u = pb.get_str(f, 4) or self.state.get("username", "chronos")
        log(f"VmCicerone.SetUpLxdContainerUser username={u}")
        if os.path.exists(os.path.join(ROOT_SRC, "bin/bash")):
            self.mgr.ensure_user(u)
        self.state["username"] = u
        save_state(self.state)
        return dbus.ByteArray(pb.f_varint(1, 1) + pb.f_bytes(3, u))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def LaunchContainerApplication(self, req):
        f = pb.decode_fields(bytes(req))
        desktop_id = pb.get_str(f, 3)
        files = pb.get_strs(f, 5)
        log(f"VmCicerone.LaunchContainerApplication desktop_id={desktop_id} files={files}")
        apps = {a["desktop_file_id"]: a for a in self.mgr.scan_desktop_apps()}
        app = apps.get(desktop_id)
        if not app:
            return dbus.ByteArray(pb.f_bool_always(1, False) + pb.f_bytes(2, f"Unknown app {desktop_id}"))
        parts = [p for p in shlex.split(app["exec"]) if p not in ("%u", "%U", "%f", "%F", "%i", "%c", "%k")]
        parts.extend(files)
        cats = app.get("categories", "").lower()
        exec_l = app.get("exec", "").lower()
        did_l = desktop_id.lower()
        use_xwayland = "winrun" not in exec_l and (
            "game" in cats.split(";")
            or any(k in exec_l for k in ("wine", "proton", "lutris", "gamescope", "steam"))
            or any(k in did_l for k in ("steam", "lutris", "heroic"))
        )
        if use_xwayland:
            self.mgr.exec_xwayland(parts)
        else:
            self.mgr.exec_detached(parts)
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def GetContainerAppIcon(self, req):
        f = pb.decode_fields(bytes(req))
        ids = pb.get_strs(f, 3)
        log(f"VmCicerone.GetContainerAppIcon ids={ids}")
        apps = {a["desktop_file_id"]: a for a in self.mgr.scan_desktop_apps()}
        out = b""
        for did in ids:
            app = apps.get(did)
            if not app:
                continue
            icon_bytes = self.mgr.find_icon_png(app["icon"])
            if icon_bytes:
                fmt = 1 if icon_bytes.lstrip().startswith(b"<") else 0
                di = pb.f_bytes(1, did) + pb.f_bytes(2, icon_bytes) + pb.f_varint(3, fmt)
                out += pb.f_bytes(1, di)
        return dbus.ByteArray(out)

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def GetVshSession(self, req):
        log("VmCicerone.GetVshSession")
        self.mgr.start()
        return dbus.ByteArray(pb.f_bool_always(1, True) + pb.f_varint(3, 3))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def ConfigureForArcSideload(self, req):
        return dbus.ByteArray(pb.f_varint(1, 2))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def ListRunningContainers(self, req):
        log("VmCicerone.ListRunningContainers")
        out = b""
        if self.mgr.is_running():
            c = pb.f_bytes(1, "termina") + pb.f_bytes(2, "penguin") + pb.f_bytes(3, "cros-container-token")
            out += pb.f_bytes(1, c)
        return dbus.ByteArray(out)

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def GetLinuxPackageInfo(self, req):
        f = pb.decode_fields(bytes(req))
        fpath = pb.get_str(f, 4)
        log(f"VmCicerone.GetLinuxPackageInfo file={fpath}")
        if not fpath:
            return dbus.ByteArray(pb.f_bool_always(1, False) + pb.f_bytes(2, "Empty path"))
        r = self.mgr.exec_sync(["dpkg-deb", "-f", fpath], as_root=True)
        if r.returncode != 0:
            return dbus.ByteArray(pb.f_bool_always(1, False) + pb.f_bytes(2, r.stderr))
        meta = {}
        for line in r.stdout.splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        pkg_id = f"{meta.get('Package', 'pkg')};{meta.get('Version', '0')};{meta.get('Architecture', 'arm64')};installed"
        desc = meta.get("Description", "")
        return dbus.ByteArray(
            pb.f_bool_always(1, True)
            + pb.f_bytes(3, pkg_id)
            + pb.f_bytes(5, desc)
            + pb.f_bytes(6, meta.get("Homepage", ""))
            + pb.f_bytes(7, desc.splitlines()[0] if desc else "")
        )

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def InstallLinuxPackage(self, req):
        f = pb.decode_fields(bytes(req))
        vm_name = pb.get_str(f, 1) or "termina"
        cname = pb.get_str(f, 2) or "penguin"
        owner = pb.get_str(f, 3) or self.state.get("owner_id", "")
        fpath = pb.get_str(f, 4)
        cmd_uuid = pb.get_str(f, 6)
        log(f"VmCicerone.InstallLinuxPackage file={fpath}")

        def _worker():
            r = self.mgr.exec_sync(
                ["/bin/bash", "-c", f"DEBIAN_FRONTEND=noninteractive apt-get install -y {shlex.quote(fpath)}"],
                as_root=True,
            )
            status = 0 if r.returncode == 0 else 1
            err_msg = "" if status == 0 else (r.stderr or r.stdout or "apt-get install failed")[:500]

            def _emit():
                sig = (
                    pb.f_bytes(1, vm_name)
                    + pb.f_bytes(2, cname)
                    + pb.f_bytes(3, owner)
                    + pb.f_varint(4, status)
                    + pb.f_varint(5, 100)
                    + pb.f_bytes(6, err_msg)
                    + pb.f_bytes(7, cmd_uuid)
                )
                self.InstallLinuxPackageProgress(dbus.ByteArray(sig))
                self.push_app_list(vm_name, cname, owner)
                log(f"InstallLinuxPackage finished rc={r.returncode} status={status} file={fpath}")
                return False

            GLib.idle_add(_emit)

        threading.Thread(target=_worker, daemon=True).start()
        return dbus.ByteArray(pb.f_varint(1, 0))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def AddFileWatch(self, req):
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def RemoveFileWatch(self, req):
        return dbus.ByteArray(pb.f_bool_always(1, True))

    @dbus.service.method("org.chromium.VmCicerone", in_signature="ay", out_signature="ay")
    def UpdateContainerDevices(self, req):
        return dbus.ByteArray(pb.f_varint(1, 2))


class SeneschalService(dbus.service.Object):
    def __init__(self, bus, mgr):
        super().__init__(bus, "/org/chromium/Seneschal")
        self.mgr = mgr

    @dbus.service.method("org.chromium.Seneschal", in_signature="ay", out_signature="ay")
    def SharePath(self, req):
        f = pb.decode_fields(bytes(req))
        sp_raw = f.get(2, [b""])[-1]
        spf = pb.decode_fields(sp_raw)
        rel_path = pb.get_str(spf, 1)
        loc = pb.get_int(f, 3)
        owner = pb.get_str(f, 4)
        log(f"Seneschal.SharePath loc={loc} owner={owner} path={rel_path}")
        host_base = (
            f"/home/chronos/u-{owner}/MyFiles"
            if owner and os.path.isdir(f"/home/chronos/u-{owner}/MyFiles")
            else "/home/chronos/user/MyFiles"
        )
        host_path = os.path.join(host_base, rel_path.lstrip("/")) if rel_path else host_base
        guest_sub = "MyFiles/" + rel_path.lstrip("/") if rel_path else "MyFiles"
        try:
            gpath = self.mgr.share_host_path(host_path, guest_sub)
            return dbus.ByteArray(pb.f_bool_always(1, True) + pb.f_bytes(2, gpath))
        except Exception as e:
            return dbus.ByteArray(pb.f_bool_always(1, False) + pb.f_bytes(3, str(e)))

    @dbus.service.method("org.chromium.Seneschal", in_signature="ay", out_signature="ay")
    def UnsharePath(self, req):
        f = pb.decode_fields(bytes(req))
        gpath = pb.get_str(f, 2)
        log(f"Seneschal.UnsharePath path={gpath}")
        self.mgr.unshare_guest_path(gpath)
        return dbus.ByteArray(pb.f_bool_always(1, True))


def main():
    if not os.path.exists("/dev/kvm"):
        subprocess.run(["mknod", "-m", "0666", "/dev/kvm", "c", "10", "232"], check=False)
    os.makedirs(TERMINA_DLC_ROOT, exist_ok=True)

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    state = load_state()
    mgr = ContainerManager()

    n_dlc = dbus.service.BusName("org.chromium.DlcService", bus)
    n_con = dbus.service.BusName("org.chromium.VmConcierge", bus)
    n_cic = dbus.service.BusName("org.chromium.VmCicerone", bus)
    n_sen = dbus.service.BusName("org.chromium.Seneschal", bus)

    dlc = DlcServiceProxy(bus, state)
    cic = VmCiceroneService(bus, mgr, state)
    con = VmConciergeService(bus, mgr, state, cic)
    sen = SeneschalService(bus, mgr)

    log("cros_containerd started on system D-Bus (DlcService, VmConcierge, VmCicerone, Seneschal)")
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
