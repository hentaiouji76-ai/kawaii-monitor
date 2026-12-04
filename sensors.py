"""Hardware sampling for Kawaii Monitor (no GUI code in here).

Reads CPU, GPU (NVIDIA / AMD / Intel), two drives and network activity on
Linux using psutil, sysfs and nvidia-smi. Every reader fails soft: if a value
can't be read it comes back as None and the GUI shows "--".
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field

import psutil

# Filesystems / mount points that are never a "real" secondary drive.
_SKIP_FS = {"tmpfs", "devtmpfs", "squashfs", "overlay", "proc", "sysfs",
            "efivarfs", "vfat", "iso9660", "ramfs", "fuse.portal", "autofs"}
_SKIP_MOUNT_PREFIX = ("/boot", "/efi", "/snap", "/var/lib/docker", "/run/user",
                      "/proc", "/sys", "/dev")


def _read(path: str) -> str | None:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return None


def _read_int(path: str) -> int | None:
    v = _read(path)
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- CPU
@dataclass
class CpuInfo:
    name: str
    usage: float
    per_core: list[float]
    freq_mhz: float | None
    temp_c: float | None
    load_avg: tuple[float, float, float]


def _cpu_name() -> str:
    txt = _read("/proc/cpuinfo") or ""
    for line in txt.splitlines():
        if line.startswith("model name"):
            name = line.split(":", 1)[1].strip()
            for junk in ("(R)", "(TM)", "CPU ", "Processor", "with Radeon Graphics"):
                name = name.replace(junk, "")
            return " ".join(name.split())
    return "CPU"


def _cpu_temp() -> float | None:
    try:
        temps = psutil.sensors_temperatures()
    except (AttributeError, OSError):
        return None
    # AMD: k10temp/zenpower (Tctl/Tdie). Intel: coretemp (Package id 0).
    for chip in ("k10temp", "zenpower", "coretemp", "cpu_thermal", "acpitz"):
        entries = temps.get(chip)
        if not entries:
            continue
        for want in ("Tctl", "Tdie", "Package id 0"):
            for e in entries:
                if e.label == want:
                    return e.current
        return max(e.current for e in entries)
    return None


class CpuReader:
    def __init__(self):
        self.name = _cpu_name()
        psutil.cpu_percent(percpu=True)  # prime the counters

    def read(self) -> CpuInfo:
        cores = psutil.cpu_percent(percpu=True)
        usage = sum(cores) / len(cores) if cores else 0.0
        try:
            f = psutil.cpu_freq()
            freq = f.current if f else None
        except (OSError, NotImplementedError):
            freq = None
        try:
            la = os.getloadavg()
        except OSError:
            la = (0.0, 0.0, 0.0)
        return CpuInfo(self.name, usage, cores, freq, _cpu_temp(), la)


# --------------------------------------------------------------------------- GPU
@dataclass
class GpuInfo:
    name: str
    vendor: str
    usage: float | None
    temp_c: float | None
    vram_used_mb: float | None
    vram_total_mb: float | None
    power_w: float | None = None


class _NvidiaPoller:
    """Keeps one `nvidia-smi -lms` process alive instead of spawning one per tick."""

    FIELDS = "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw"

    def __init__(self, interval_ms: int = 1000):
        self.latest: GpuInfo | None = None
        self._proc = subprocess.Popen(
            ["nvidia-smi", f"--query-gpu={self.FIELDS}",
             "--format=csv,noheader,nounits", f"-lms={interval_ms}"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def _num(s: str) -> float | None:
        try:
            return float(s)
        except ValueError:
            return None

    def _loop(self):
        assert self._proc.stdout
        for line in self._proc.stdout:
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 6:
                continue
            n = self._num
            self.latest = GpuInfo(parts[0].replace("NVIDIA ", ""), "NVIDIA",
                                  n(parts[1]), n(parts[2]), n(parts[3]), n(parts[4]), n(parts[5]))

    def close(self):
        if self._proc.poll() is None:
            self._proc.terminate()


_VENDORS = {"0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel"}


def _drm_cards() -> list[str]:
    """Return /sys/class/drm/cardN/device paths, discrete GPUs first."""
    cards = sorted(p for p in glob.glob("/sys/class/drm/card[0-9]*") if "-" not in os.path.basename(p))
    devs = [os.path.join(c, "device") for c in cards]
    # Prefer the card with the most VRAM (a dGPU beats an iGPU).
    return sorted(devs, key=lambda d: -(_read_int(os.path.join(d, "mem_info_vram_total")) or 0))


def _lspci_name(dev: str) -> str | None:
    slot = os.path.basename(os.path.realpath(dev))
    if not shutil.which("lspci"):
        return None
    try:
        out = subprocess.run(["lspci", "-s", slot], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    # "03:00.0 VGA compatible controller: AMD/ATI Navi 31 [Radeon RX 7900 XTX] (rev c8)"
    if ": " not in out:
        return None
    name = out.split(": ", 1)[1].split(" (rev")[0].strip()
    if "[" in name and "]" in name:  # keep the marketing name in brackets
        name = name[name.rfind("[") + 1:name.rfind("]")]
    return name


class GpuReader:
    def __init__(self, interval_ms: int = 1000):
        self._nv: _NvidiaPoller | None = None
        self._dev: str | None = None
        self.vendor = "none"
        self.name = "No GPU found"

        devs = _drm_cards()
        vendor_ids = [_read(os.path.join(d, "vendor")) for d in devs]
        if "0x10de" in vendor_ids and shutil.which("nvidia-smi"):
            self._nv = _NvidiaPoller(interval_ms)
            self.vendor, self.name = "NVIDIA", "NVIDIA GPU"
            return
        for d, vid in zip(devs, vendor_ids):
            if vid in ("0x1002", "0x8086"):
                self._dev = d
                self.vendor = _VENDORS[vid]
                self.name = _lspci_name(d) or f"{self.vendor} GPU"
                break

    def _hwmon(self, fname: str) -> int | None:
        if not self._dev:
            return None
        for h in glob.glob(os.path.join(self._dev, "hwmon", "hwmon*")):
            v = _read_int(os.path.join(h, fname))
            if v is not None:
                return v
        return None

    def read(self) -> GpuInfo:
        if self._nv:
            return self._nv.latest or GpuInfo(self.name, "NVIDIA", None, None, None, None)
        if not self._dev:
            return GpuInfo(self.name, self.vendor, None, None, None, None)

        d = self._dev
        usage = _read_int(os.path.join(d, "gpu_busy_percent"))  # amdgpu, newer i915/xe
        if usage is None and self.vendor == "Intel":
            # No busy counter: approximate load from current vs max clock.
            card = os.path.dirname(d)  # /sys/class/drm/cardN (string parent, not the symlink target)
            cur = _read_int(os.path.join(card, "gt_act_freq_mhz")) or _read_int(os.path.join(card, "gt_cur_freq_mhz"))
            mx = _read_int(os.path.join(card, "gt_max_freq_mhz"))
            if cur is not None and mx:
                usage = min(100.0, 100.0 * cur / mx)
        t = self._hwmon("temp1_input")
        vu = _read_int(os.path.join(d, "mem_info_vram_used"))
        vt = _read_int(os.path.join(d, "mem_info_vram_total"))
        pw = self._hwmon("power1_average") or self._hwmon("power1_input")
        return GpuInfo(
            self.name, self.vendor,
            float(usage) if usage is not None else None,
            t / 1000 if t is not None else None,
            vu / 2**20 if vu is not None else None,
            vt / 2**20 if vt is not None else None,
            pw / 1e6 if pw is not None else None,
        )

    def close(self):
        if self._nv:
            self._nv.close()


# --------------------------------------------------------------------------- Drives
@dataclass
class DriveInfo:
    label: str
    mount: str
    device: str
    fstype: str
    total_gb: float
    used_gb: float
    percent: float
    read_bps: float
    write_bps: float
    present: bool = True


def _block_name(device: str) -> str:
    """/dev/mapper/luks-xyz -> dm-0, /dev/nvme0n1p2 -> nvme0n1p2."""
    return os.path.basename(os.path.realpath(device))


def _partition_for(mount: str):
    best = None
    for p in psutil.disk_partitions(all=False):
        if mount == p.mountpoint or (mount.startswith(p.mountpoint.rstrip("/") + "/") and
                                     (best is None or len(p.mountpoint) > len(best.mountpoint))):
            if mount == p.mountpoint:
                return p
            best = p
    return best


def _parent_disk(blk: str) -> str:
    """nvme0n1p2 -> nvme0n1, sda3 -> sda, dm-0 -> its first slave's disk."""
    sysp = f"/sys/class/block/{blk}"
    slaves = glob.glob(os.path.join(sysp, "slaves", "*"))
    if slaves:
        return _parent_disk(os.path.basename(slaves[0]))
    if os.path.exists(os.path.join(sysp, "partition")):
        return os.path.basename(os.path.dirname(os.path.realpath(sysp)))
    return blk


def guess_secondary_mount(main_mount: str = "/") -> str | None:
    """Pick the biggest mounted filesystem that lives on a different physical disk than `/`."""
    main = _partition_for(main_mount)
    main_disk = _parent_disk(_block_name(main.device)) if main else None
    best, best_size = None, 0
    for p in psutil.disk_partitions(all=False):
        if p.fstype in _SKIP_FS or p.mountpoint.startswith(_SKIP_MOUNT_PREFIX) or p.mountpoint == "/":
            continue
        if not p.device.startswith("/dev/"):
            continue
        if _parent_disk(_block_name(p.device)) == main_disk:
            continue
        try:
            size = psutil.disk_usage(p.mountpoint).total
        except OSError:
            continue
        if size > best_size:
            best, best_size = p.mountpoint, size
    return best


class DriveReader:
    def __init__(self, label: str, mount: str | None):
        self.label = label
        self.mount = mount
        self._last: tuple[float, int, int] | None = None

    def _io(self, blk: str):
        counters = psutil.disk_io_counters(perdisk=True) or {}
        c = counters.get(blk) or counters.get(_parent_disk(blk))
        return (c.read_bytes, c.write_bytes) if c else None

    def read(self) -> DriveInfo:
        part = _partition_for(self.mount) if self.mount else None
        if not part or not os.path.ismount(part.mountpoint):
            return DriveInfo(self.label, self.mount or "not set", "-", "-", 0, 0, 0, 0, 0, present=False)
        u = psutil.disk_usage(part.mountpoint)
        blk = _block_name(part.device)
        rb = wb = 0.0
        io = self._io(blk)
        now = time.monotonic()
        if io:
            if self._last:
                dt = max(now - self._last[0], 1e-3)
                rb = max(0.0, (io[0] - self._last[1]) / dt)
                wb = max(0.0, (io[1] - self._last[2]) / dt)
            self._last = (now, io[0], io[1])
        return DriveInfo(self.label, part.mountpoint, blk, part.fstype,
                         u.total / 1e9, u.used / 1e9, u.percent, rb, wb)


# --------------------------------------------------------------------------- Network
@dataclass
class NetInfo:
    iface: str
    down_bps: float
    up_bps: float
    total_down: int
    total_up: int
    ip: str | None


def default_interface() -> str | None:
    """Interface that carries the default route, from /proc/net/route."""
    txt = _read("/proc/net/route") or ""
    for line in txt.splitlines()[1:]:
        cols = line.split()
        if len(cols) > 2 and cols[1] == "00000000":
            return cols[0]
    return None


class NetReader:
    def __init__(self, iface: str | None = None):
        self.fixed = iface
        self._last: tuple[float, int, int] | None = None

    def read(self) -> NetInfo:
        iface = self.fixed or default_interface()
        counters = psutil.net_io_counters(pernic=True)
        if iface and iface in counters:
            c = counters[iface]
            rx, tx = c.bytes_recv, c.bytes_sent
        else:  # sum everything except loopback / virtual bridges
            iface = "all"
            rx = tx = 0
            for name, c in counters.items():
                if name == "lo" or name.startswith(("veth", "docker", "virbr", "br-")):
                    continue
                rx += c.bytes_recv
                tx += c.bytes_sent
        now = time.monotonic()
        down = up = 0.0
        if self._last:
            dt = max(now - self._last[0], 1e-3)
            down = max(0.0, (rx - self._last[1]) / dt)
            up = max(0.0, (tx - self._last[2]) / dt)
        self._last = (now, rx, tx)
        ip = None
        for a in psutil.net_if_addrs().get(iface, []):
            if a.family.name == "AF_INET":
                ip = a.address
                break
        return NetInfo(iface, down, up, rx, tx, ip)


# --------------------------------------------------------------------------- Memory
@dataclass
class MemInfo:
    total: int
    used: int             # total - available (what's really in use)
    available: int
    cached: int           # page cache + buffers (freed automatically when apps need it)
    percent: float
    swap_total: int
    swap_used: int
    swap_percent: float
    swap_kind: str        # "zram", "disk", "zram+disk" or "none"
    top_name: str | None  # app using the most memory (all its processes added up)
    top_bytes: int


# Firefox and Chromium split themselves into many helper processes; fold them back into the app.
_PROC_ALIASES = {
    "Isolated Web Co": "firefox", "Web Content": "firefox", "WebExtensions": "firefox",
    "Privileged Cont": "firefox", "RDD Process": "firefox", "Socket Process": "firefox",
    "Utility Process": "firefox", "firefox-bin": "firefox", "GeckoMain": "firefox",
    "chromium-browse": "chromium", "chrome_crashpad": "chrome", "steamwebhelper": "steam",
}


def _swap_kind() -> str:
    lines = (_read("/proc/swaps") or "").splitlines()[1:]
    kinds = {"zram" if "zram" in ln.split()[0] else "disk" for ln in lines if ln.strip()}
    if not kinds:
        return "none"
    return "zram+disk" if len(kinds) > 1 else kinds.pop()


class MemReader:
    def __init__(self, top_every: int = 5):
        self.top_every = top_every   # scanning processes costs a little CPU, so not every tick
        self._n = 0
        self._top: tuple[str | None, int] = (None, 0)

    @staticmethod
    def _top_process() -> tuple[str | None, int]:
        totals: dict[str, int] = {}
        for proc in psutil.process_iter(["name", "memory_info"]):
            mi, name = proc.info.get("memory_info"), proc.info.get("name")
            if mi and name:
                name = _PROC_ALIASES.get(name, name)
                totals[name] = totals.get(name, 0) + mi.rss
        if not totals:
            return None, 0
        name = max(totals, key=totals.get)
        return name, totals[name]

    def read(self) -> MemInfo:
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        if self._n % self.top_every == 0:
            try:
                self._top = self._top_process()
            except (psutil.Error, OSError):
                pass
        self._n += 1
        cached = getattr(vm, "cached", 0) + getattr(vm, "buffers", 0)
        return MemInfo(vm.total, vm.total - vm.available, vm.available, cached, vm.percent,
                       sw.total, sw.used, sw.percent if sw.total else 0.0, _swap_kind(),
                       self._top[0], self._top[1])


# --------------------------------------------------------------------------- formatting
def fmt_rate(bps: float) -> str:
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if bps < 1024 or unit == "GB/s":
            return f"{bps:.0f} {unit}" if unit == "B/s" else f"{bps:.1f} {unit}"
        bps /= 1024
    return ""


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return ""


if __name__ == "__main__":  # quick text dump: `python sensors.py`
    cpu, gpu, net, mem = CpuReader(), GpuReader(), NetReader(), MemReader()
    sec = guess_secondary_mount()
    d1, d2 = DriveReader("Main", "/"), DriveReader("Secondary", sec)
    for _ in range(3):
        time.sleep(1)
        print(cpu.read(), gpu.read(), mem.read(), d1.read(), d2.read(), net.read(), sep="\n", end="\n\n")
    gpu.close()
