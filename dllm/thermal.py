# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Thermal sensors, fans and cooling controllers of this computer (Linux). Phase 0 of «Fan control»: it only READS (see docs/COOLING.md).

What it finds, using only what the kernel and the drivers already publish:
- **Temperatures** (`/sys/class/hwmon/*/temp*_input`) with the limits of that very component: `temp*_max` (the maximum recommended), `temp*_crit` and
  `temp*_emergency` (where it throttles or shuts down). NVIDIA cards give theirs through `nvidia-smi`. Nothing is hard-coded per model; when a component
  publishes no limit, a conservative default by class is used and marked «assumed».
- **Fans** (`fan*_input`) and the **control channels** (`pwm*` and `pwm*_enable`: 0 = full speed, 1 = manual, 2 or more = automatic by the chip or firmware).
- **Other cooling controllers** already running (CoolerControl, fancontrol, thermald…), so DLLM never fights with one.

From the limit a **target** is derived (the temperature a curve should aim at to keep a margin): the limit minus 7 °C for a CPU, 8 °C for GPUs, memory and
storage, 10 °C for the rest. Standard library only; every path can be redirected (`root=`) so the tests build a fake sysfs."""
import functools
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HWMON = "/sys/class/hwmon"
CHIP_CLASS = {
    "cpu": ("coretemp", "k10temp", "zenpower", "x86_pkg_temp", "cpu_thermal", "fam15h_power", "cputemp"),
    "gpu": ("amdgpu", "radeon", "nouveau", "nvidia", "i915", "xe"),
    "storage": ("nvme", "drivetemp"),
    "memory": ("jc42", "spd5118", "ee1004", "dimm"),
}
BOARD_PREFIX = ("nct", "it8", "w83", "f718", "asus", "dell", "thinkpad", "applesmc", "acpitz", "pch_", "asus_wmi", "hp_", "msi", "gigabyte", "sch5", "lm7", "adt7", "emc")
MIN_LIMIT = 40.0
# Maximum operating temperature published by the maker for CPUs whose driver declares none (AMD's k10temp publishes no threshold). (model regex, limit): first match wins.
KNOWN_CPU = ((re.compile(r"Ryzen \d+ (7[6-9]|9[5-9])\d{2}X3D"), 89.0), (re.compile(r"Ryzen \d+ 9\d{3}"), 95.0), (re.compile(r"Ryzen \d+ 7\d{3}"), 95.0),
             (re.compile(r"Ryzen \d+ 5(8|9)\d{2}X?3?D?\b|Ryzen 7 5700X\b"), 90.0), (re.compile(r"Ryzen \d+ 5\d{3}"), 95.0),
             (re.compile(r"Ryzen \d+ 3\d{3}"), 95.0), (re.compile(r"Ryzen \d+ 2\d{3}"), 85.0), (re.compile(r"Ryzen \d+ 1\d{3}"), 95.0))
MARGIN = {"cpu": 7.0, "gpu": 8.0, "memory": 8.0, "storage": 8.0}   # target = limit - margin (10 for the rest)
ASSUMED = {"cpu": (85.0, 100.0), "gpu": (90.0, 100.0), "memory": (85.0, 95.0), "ssd": (65.0, 75.0), "hdd": (55.0, 60.0), "storage": (65.0, 75.0),
           "board": (70.0, 90.0), "other": (70.0, 90.0)}   # (limit, hard): only when the component publishes nothing
CONTROLLERS = {   # process name -> what it is
    "coolercontrold": "CoolerControl", "coolercontrol-liqctld": "CoolerControl (liquidctl)", "fancontrol": "fancontrol (lm-sensors)",
    "thermald": "thermald (Intel)", "nbfc_service": "NoteBook FanControl", "thinkfan": "thinkfan", "i8kmon": "i8kmon (Dell)", "fan2go": "fan2go",
    "asusd": "asusd (ASUS)", "system76-power": "System76 power", "liquidctl": "liquidctl", "lact": "LACT (AMD GPUs)", "corectrl": "CoreCtrl",
}
PWM_MODE = {0: "full", 1: "manual"}   # >= 2: automatic (the chip or the firmware decides)
_CACHE = {"t": 0.0, "v": None}
_LOCK = threading.Lock()


def _read(path):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def _num(path, scale=1.0):
    s = _read(path)
    if s is None:
        return None
    try:
        return float(s.split()[0]) / scale
    except (ValueError, IndexError):
        return None


def _temp(path):
    """°C of a `temp*_*` file (millidegrees), None if it is missing or absurd (some chips publish 65261 °C for «no limit»)."""
    v = _num(path, 1000.0)
    return round(v, 1) if v is not None and -40.0 <= v <= 150.0 else None


LABEL_CLASS = (("gpu", re.compile(r"\b(gpu|edge|junction|hotspot|vram)\b", re.I)), ("memory", re.compile(r"\b(dimm|ddr|memory|sodimm)\b", re.I)),
               ("storage", re.compile(r"\b(ssd|nvme|hdd|disk|drive|composite)\b", re.I)), ("cpu", re.compile(r"\b(cpu|package|core|tctl|tdie|ccd|soc)\b", re.I)))


def cpu_model(root_fs="/"):
    for line in (_read(os.path.join(root_fs, "proc/cpuinfo")) or "").splitlines():
        if line.lower().startswith("model name"):
            return line.split(":", 1)[1].strip()
    return ""


def known_cpu_limit(model):
    for rx, lim in KNOWN_CPU:
        if rx.search(model or ""):
            return lim
    return None


def classify(chip, label=""):
    """What a sensor belongs to: by the chip name when it is a known one, else by its label (an unknown chip is still judged by what it says it measures)."""
    c = (chip or "").lower()
    for cls, names in CHIP_CLASS.items():
        if any(c == n or c.startswith(n) for n in names):
            return cls
    if c.startswith(BOARD_PREFIX):
        return "board"
    for cls, rx in LABEL_CLASS:
        if label and rx.search(label):
            return cls
    return "other"


def _is_primary(chip, label):
    """The sensor that stands for the component (the package of a CPU, the edge of a GPU, the composite of an NVMe), not its cores or secondary sensors."""
    c, l = (chip or "").lower(), (label or "").lower()
    if c == "coretemp":
        return l.startswith("package")
    if c in ("k10temp", "zenpower"):
        return l in ("tctl", "tdie") or not l
    if c in ("amdgpu", "radeon"):
        return l in ("edge", "")
    if c == "nvme":
        return l == "composite"
    if c.startswith(BOARD_PREFIX) and l and c not in ("acpitz",):
        # a board chip has many inputs, most of them wired to nothing (AUXTIN, PCH_*, calibration agents): only the well-known ones stand for a place of the computer
        return bool(re.match(r"(systin|cputin|cpu|system|motherboard|mb|ambient|vrm|chipset|pch)\b(?!_)", l))
    return not l.startswith(("core", "tccd", "sensor", "temp"))


def _block_kind(dev):
    """«hdd» or «ssd» of the disk behind a drivetemp sensor (rotational flag), else «storage»."""
    try:
        for b in os.listdir(os.path.join(dev, "block")):
            r = _read(os.path.join(dev, "block", b, "queue", "rotational"))
            return "hdd" if r == "1" else "ssd" if r == "0" else "storage"
    except OSError:
        pass
    return "storage"


def derive_limits(cls, max_c, crit_c, emerg_c, kind=None):
    """(limit, hard, target, source) of one component. `limit` = the maximum it is recommended to run at; `hard` = where it throttles or shuts down."""
    hard = emerg_c if emerg_c is not None else crit_c
    # a running component never has a limit below 40 °C: a firmware table that says so (an ACPI zone with a critical point at 20 °C) is wrong
    if max_c is not None and max_c < MIN_LIMIT:
        max_c = None
    if hard is not None and hard < MIN_LIMIT + 5:
        hard = None
    if crit_c is not None and crit_c < MIN_LIMIT + 5:
        crit_c = None
    if max_c is not None and (hard is None or max_c < hard):
        limit, src = max_c, "sensor"
    elif crit_c is not None:
        limit, src = crit_c - 10.0, "sensor"      # only the critical value is published: stay 10 °C away from it
    else:
        limit, assumed_hard = ASSUMED.get(kind or cls, ASSUMED["other"])
        hard, src = (hard if hard is not None else assumed_hard), "assumed"
    return round(limit, 1), (round(hard, 1) if hard is not None else None), round(limit - MARGIN.get(cls, 10.0), 1), src


def level(t, limit, hard, target):
    if t is None:
        return "unknown"
    if hard is not None and t >= hard:
        return "critical"
    if t >= limit:
        return "hot"
    return "warm" if t >= target else "ok"


def scan_zones(root="/sys/class/thermal"):
    """Kernel thermal zones: {zone: {type, temp, passive, hot, critical}} with the trip points the firmware or the device tree publishes. They are the only source of
    limits on many boards (ARM, SBCs, laptops) whose hwmon chip publishes none."""
    zones = {}
    try:
        names = sorted(d for d in os.listdir(root) if d.startswith("thermal_zone"))
    except OSError:
        return zones
    for z in names:
        zp = os.path.join(root, z)
        trips = {}
        for f in os.listdir(zp):
            m = re.fullmatch(r"trip_point_(\d+)_type", f)
            if m:
                t, v = _read(os.path.join(zp, f)), _temp(os.path.join(zp, f"trip_point_{m.group(1)}_temp"))
                if t in ("critical", "hot", "passive") and v is not None:
                    trips[t] = min(v, trips[t]) if t in trips else v
        temp = _temp(os.path.join(zp, "temp"))
        if temp is not None:
            zones[z] = {"type": _read(os.path.join(zp, "type")) or z, "temp": temp, **trips}
    return zones


def _zone_of(dev):
    m = re.search(r"(thermal_zone\d+)", dev or "")
    return m.group(1) if m else None


# Chips whose fan has a few fixed speeds, not a range (Dell's BIOS: off, low, high), and whose value cannot be read back (the driver answers «no data» until it was written once).
# A percentage below the floor would pick state 0, which is OFF: DLLM never asks for it.
DISCRETE_CHIPS = ("dell_smm",)
DISCRETE_FLOOR = 40


def _can_be_written(p, readable):
    """May this channel be written by root (the helper does it for the DLLM user)? The file must be readable, writable by its owner and not on a read-only sysfs (a container's)."""
    try:
        if os.access(p, os.W_OK):
            return True
        st = os.stat(p)
        return bool(readable and st.st_mode & 0o200 and not os.statvfs(p).f_flag & os.ST_RDONLY)
    except OSError:
        return False


def _hwmon_dirs(root):
    try:
        return sorted((os.path.join(root, d) for d in os.listdir(root) if d.startswith("hwmon")), key=lambda p: int(re.sub(r"\D", "", p) or 0))
    except OSError:
        return []


def scan_hwmon(root=HWMON, zones=None, cpu=""):
    zones = zones or {}
    sensors, fans, channels, chips = [], [], [], []
    for h in _hwmon_dirs(root):
        chip = _read(os.path.join(h, "name")) or os.path.basename(h)
        dev = os.path.realpath(os.path.join(h, "device")) if os.path.exists(os.path.join(h, "device")) else ""
        cls = classify(chip)
        zone = zones.get(_zone_of(dev) or "")
        kind = _block_kind(dev) if chip == "drivetemp" else (chip if chip == "nvme" else None)
        chips.append({"id": os.path.basename(h), "chip": chip, "class": cls, "device": dev.replace("/sys/devices/", "") if dev else ""})
        for f in sorted(os.listdir(h)):
            m = re.fullmatch(r"temp(\d+)_input", f)
            if not m:
                continue
            n, base = m.group(1), os.path.join(h, f"temp{m.group(1)}")
            val = _temp(base + "_input")
            if val is None or val == 0.0:        # 0.0 °C is a sensor with nothing connected, not a reading
                continue
            label = _read(base + "_label") or ""
            model = _read(os.path.join(dev, "model")) if dev and cls == "storage" else None      # which of several identical «Composite» sensors is this
            if model and chip == "nvme":
                label = f"{label or 'Composite'} · {model}"
            scls = cls if cls != "other" else classify(chip, label)
            mx, crit, emerg = _temp(base + "_max"), _temp(base + "_crit"), _temp(base + "_emergency")
            if zone and mx is None and crit is None and emerg is None:    # the chip publishes nothing: the thermal zone it reports may
                mx, crit = zone.get("passive", zone.get("hot")), zone.get("critical")
            limit, hard, target, src = derive_limits(scls, mx, crit, emerg, "ssd" if kind == "nvme" else kind)
            if src == "assumed" and scls == "cpu" and known_cpu_limit(cpu):      # the driver declares none: the maker's published maximum for this model
                k = known_cpu_limit(cpu)
                limit, hard, target, src = k, k + 10.0, k - MARGIN["cpu"], "known"
            sensors.append({"id": f"{os.path.basename(h)}/temp{n}", "chip": chip, "label": label or f"temp{n}", "class": scls, "primary": _is_primary(chip, label),
                            "temp": val, "limit": limit, "hard": hard, "target": target, "limit_source": src, "margin": round(limit - val, 1),
                            "level": level(val, limit, hard, target)})
        for f in sorted(os.listdir(h)):
            m = re.fullmatch(r"fan(\d+)_input", f)
            if not m:
                continue
            n = m.group(1)
            rpm = _num(os.path.join(h, f))
            fans.append({"id": f"{os.path.basename(h)}/fan{n}", "chip": chip, "label": _read(os.path.join(h, f"fan{n}_label")) or f"fan{n}", "rpm": int(rpm) if rpm is not None else None,
                         "min": _num(os.path.join(h, f"fan{n}_min")), "max": _num(os.path.join(h, f"fan{n}_max")), "channel": f"{os.path.basename(h)}/pwm{n}"
                         if os.path.exists(os.path.join(h, f"pwm{n}")) else None})
        for f in sorted(os.listdir(h)):
            m = re.fullmatch(r"pwm(\d+)", f)
            if not m:
                continue
            n, p = m.group(1), os.path.join(h, f)
            raw, en = _num(p), _num(p + "_enable")
            en = int(en) if en is not None else None
            top = _num(p + "_max") or 255.0                       # some drivers publish another range than 0-255
            has_en = os.path.exists(p + "_enable")
            mode_f = _num(p + "_mode")
            curve = any(x.startswith(f"pwm{n}_auto_point") for x in os.listdir(h))
            channels.append({"id": f"{os.path.basename(h)}/pwm{n}", "chip": chip, "path": p, "range": int(top),
                             "value": round(raw / top * 100) if raw is not None and top else None, "readable": raw is not None, "enable": en,
                             "mode": (PWM_MODE.get(en, "auto") if en is not None else ("manual" if not has_en else "unknown")), "has_enable": has_en,
                             # how it could be driven: «pwm» (the chip has an enable switch), «pwm_direct» (a fan that is always manual, such as pwm-fan), and what else the chip offers
                             "method": "pwm" if has_en else "pwm_direct", "signal": ("dc" if mode_f == 0 else "pwm" if mode_f == 1 else None), "chip_curve": curve,
                             "rpm_target": os.path.exists(os.path.join(h, f"fan{n}_target")),
                             "has_tach": os.path.exists(os.path.join(h, f"fan{n}_input")),            # without a tachometer there is no RPM feedback (a 2-pin fan)
                             "signal_switchable": os.path.exists(p + "_mode") and os.access(p + "_mode", os.W_OK),     # DC (voltage) or PWM can be chosen by software
                             "discrete": chip in DISCRETE_CHIPS, "floor": DISCRETE_FLOOR if chip in DISCRETE_CHIPS else None,
                             "writable": _can_be_written(p, raw is not None or (chip in DISCRETE_CHIPS and en is not None))})
    return sensors, fans, channels, chips


_NVML = {}


def nvml_available():
    """Does the NVIDIA driver library load here (so the helper can drive the fans)?"""
    if "v" not in _NVML:
        try:
            import ctypes
            ok = False
            for n in ("libnvidia-ml.so.1", "libnvidia-ml.so"):
                try:
                    ctypes.CDLL(n)
                    ok = True
                    break
                except OSError:
                    continue
            _NVML["v"] = ok
        except ImportError:
            _NVML["v"] = False
    return _NVML["v"]


def scan_nvidia(run=None, which=shutil.which):
    """NVIDIA cards: temperature, fan and the limits that the driver publishes (max operating, slowdown, shutdown). Empty if there is no nvidia-smi."""
    if not which("nvidia-smi"):
        return [], []
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout)
    out, fans = [], []
    try:
        text = run(["nvidia-smi", "-q", "-d", "TEMPERATURE"])
        cards = re.split(r"^GPU ", text, flags=re.M)[1:]
        names = [l.strip() for l in run(["nvidia-smi", "--query-gpu=name,fan.speed", "--format=csv,noheader"]).splitlines()]
    except (OSError, subprocess.SubprocessError):
        return [], []
    for i, blk in enumerate(cards):
        def g(key):
            m = re.search(rf"{key}\s*:\s*(\d+(?:\.\d+)?)\s*C", blk)      # recent drivers print decimals: «32.16 C»
            return float(m.group(1)) if m else None
        cur, mx, slow, shut = g("GPU Current Temp"), g("GPU Max Operating Temp"), g("GPU Slowdown Temp"), g("GPU Shutdown Temp")
        if cur is None:
            continue
        limit_src = mx if mx is not None else slow
        limit, hard, target, src = derive_limits("gpu", limit_src, shut, None)
        name = (names[i].split(",")[0] if i < len(names) else "NVIDIA GPU")
        out.append({"id": f"nvidia{i}/temp", "chip": "nvidia-smi", "label": name, "class": "gpu", "primary": True, "temp": cur, "limit": limit, "hard": hard,
                    "target": target, "limit_source": "driver" if src == "sensor" else src, "margin": round(limit - cur, 1), "level": level(cur, limit, hard, target)})
        if i < len(names) and "," in names[i]:
            pct = re.search(r"(\d+)", names[i].split(",", 1)[1])
            fans.append({"id": f"nvidia{i}/fan", "chip": "nvidia-smi", "label": name, "rpm": None, "percent": int(pct.group(1)) if pct else None, "min": None, "max": None, "channel": None})
    return out, fans


def scan_ipmi(run=None, which=shutil.which, device="/dev/ipmi0"):
    """Servers with a BMC: temperatures (with the thresholds the BMC declares) and fans from `ipmitool sensor`. READ ONLY: fan control through a BMC is vendor specific and
    the BMC's own firmware already regulates them; DLLM shows them and says so. Empty without ipmitool, without the device or without permission."""
    if not which("ipmitool") or not os.path.exists(device):
        return [], []
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout)
    try:
        text = run(["ipmitool", "sensor"])
    except (OSError, subprocess.SubprocessError):
        return [], []
    sensors, fans = [], []

    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    for line in text.splitlines():
        c = [x.strip() for x in line.split("|")]
        if len(c) < 10:
            continue
        name, val, unit = c[0], num(c[1]), c[2].lower()
        if val is None:
            continue
        if unit == "degrees c":
            if val <= 0 or val > 150:
                continue
            cls = classify("ipmi", name)
            limit, hard, target, src = derive_limits(cls, num(c[7]), num(c[8]), num(c[9]))
            sensors.append({"id": "ipmi/" + re.sub(r"\W+", "_", name).strip("_").lower(), "chip": "ipmi", "label": name, "class": cls, "primary": cls in ("cpu", "gpu", "memory", "storage"),
                            "temp": val, "limit": limit, "hard": hard, "target": target, "limit_source": "bmc" if src == "sensor" else src, "margin": round(limit - val, 1),
                            "level": level(val, limit, hard, target)})
        elif unit == "rpm":
            fans.append({"id": "ipmi/" + re.sub(r"\W+", "_", name).strip("_").lower(), "chip": "ipmi", "label": name, "rpm": int(val), "percent": None, "min": None, "max": None, "channel": None})
    return sensors, fans


def scan_smart(run=None, which=shutil.which, root_sys="/sys", skip=False):
    """SATA and spinning disks without a kernel temperature (drivetemp not loaded): what smartctl reports, with the operating limit the disk declares.
    `-n standby` never wakes a sleeping disk. Needs permission to open the device; without it the disk is simply not listed."""
    if skip or not which("smartctl"):
        return []
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout)
    out = []
    try:
        disks = sorted(d for d in os.listdir(os.path.join(root_sys, "block")) if re.fullmatch(r"sd[a-z]+", d))
    except OSError:
        return []
    import json as _json
    for d in disks:
        try:
            j = _json.loads(run(["smartctl", "-j", "-n", "standby", "-A", "-x", f"/dev/{d}"]) or "{}")
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        t = (j.get("temperature") or {})
        cur = t.get("current")
        if not isinstance(cur, (int, float)):
            continue
        kind = "hdd" if (j.get("rotation_rate") or 0) > 0 else "ssd"
        mx = t.get("op_limit_max") or t.get("limit_max")
        limit, hard, target, src = derive_limits("storage", float(mx) if mx else None, None, None, kind)
        out.append({"id": f"smart/{d}", "chip": "smartctl", "label": f"{j.get('model_name') or 'disk'} ({d})", "class": "storage", "primary": True, "temp": float(cur), "limit": limit,
                    "hard": hard, "target": target, "limit_source": "disk" if src == "sensor" else src, "margin": round(limit - cur, 1), "level": level(float(cur), limit, hard, target)})
    return out


def detect_controllers(proc="/proc", run=None, which=shutil.which):
    """Cooling controllers that are running: [{name, how}]. A process list is enough; systemd is asked only when it exists."""
    found, seen = [], set()
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        pids = []
    for p in pids:
        c = _read(os.path.join(proc, p, "comm"))
        if c and c in CONTROLLERS and c not in seen:
            seen.add(c)
            found.append({"name": CONTROLLERS[c], "process": c, "how": "process"})
    if which("systemctl"):
        run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout)
        for unit, label in (("coolercontrold", "CoolerControl"), ("fancontrol", "fancontrol (lm-sensors)"), ("thermald", "thermald (Intel)"), ("nbfc_service", "NoteBook FanControl")):
            if label in [f["name"] for f in found]:
                continue
            try:
                if run(["systemctl", "is-active", unit]).strip() == "active":
                    found.append({"name": label, "process": unit, "how": "systemd"})
            except (OSError, subprocess.SubprocessError):
                pass
    return found


def virtualization(root="/", run=None, which=shutil.which):
    """«lxc», «kvm»… when this computer is a container or a virtual machine (its chassis fans belong to the host), else None."""
    env = _read(os.path.join(root, "proc/1/environ")) or ""
    m = re.search(r"container=([a-z0-9-]+)", env.replace("\0", "\n"))
    if m:
        return m.group(1)
    if which("systemd-detect-virt"):
        run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout)
        try:
            v = run(["systemd-detect-virt"]).strip()
            return None if v in ("", "none") else v
        except (OSError, subprocess.SubprocessError):
            pass
    return "hypervisor" if "hypervisor" in (_read(os.path.join(root, "proc/cpuinfo")) or "") else None


VENDOR_CHIPS = (        # (what board_vendor contains, the chip family its boards use, the module, what to know)
    ("gigabyte", "ITE IT86xx", "it87", "the kernel's it87 supports the older chips; newer boards (IT8688E, IT8689E: most B550/X570/B650) need the out-of-tree it87 driver (github.com/frankcrawford/it87, built with DKMS) and often `ignore_resource_conflict=1`"),
    ("asus", "Nuvoton NCT67xx", "nct6775", "the kernel's nct6775 covers them (load it with `modprobe nct6775`)"),
    ("asrock", "Nuvoton NCT67xx or ITE", "nct6775", "try nct6775, then it87"),
    ("micro-star", "Nuvoton NCT6687D", "nct6683", "the kernel's nct6683 reads some boards (`modprobe nct6683 force=1`), but fan control needs the out-of-tree nct6687d driver"),
    ("msi", "Nuvoton NCT6687D", "nct6683", "the kernel's nct6683 reads some boards (`modprobe nct6683 force=1`), but fan control needs the out-of-tree nct6687d driver"),
)


def driver_hint(vendor, root_sys="/sys"):
    """What to do when a computer shows no fan channel: by board maker, which chip family it usually has and whether the kernel has the module."""
    v = (vendor or "").lower()
    for key, chip, mod, what in VENDOR_CHIPS:
        if key in v:
            have = any(os.path.exists(f"/lib/modules/{os.uname().release}/kernel/drivers/hwmon/{mod}.ko{x}") for x in ("", ".xz", ".zst", ".gz")) if hasattr(os, "uname") else False
            return (f"{vendor} boards usually carry a chip of the {chip} family: {what}." + (f" The kernel has the `{mod}` module: `modprobe {mod}` and, if it answers «No such device», the chip is not one it knows." if have else f" This kernel has no `{mod}` module."))
    return "the board's chip may need a kernel module (try `sensors-detect`; common ones are nct6775 and it87)."


def _hints(sensors, fans, channels, controllers, virt, root_sys="/sys", sysfs_rw=True):
    notes = []
    board = (_read(os.path.join(root_sys, "class/dmi/id/board_name")) or "").strip()
    if virt:
        notes.append(f"This is a {virt}: the CPU, chassis fans and board sensors belong to the physical host, which a virtual machine cannot see. To see and control them, install DLLM on the host itself in cooling-only mode (`dllm agent --cooling-only`, it lends nothing and runs no model) and add it to this cluster.")
    if not channels and not virt:
        vendor = (_read(os.path.join(root_sys, "class/dmi/id/board_vendor")) or "").strip()
        notes.append("No fan control channel found" + (f" on {board}" if board else "") + ": " + driver_hint(vendor, root_sys))
    if channels and not any(c["writable"] for c in channels) and not virt:
        notes.append("The channels are read-only for this user: controlling them needs the privileged helper (`dllm fan setup`).")
    if any(c["signal"] == "dc" for c in channels):
        notes.append("Some channels drive the fan by voltage (DC mode, 3-pin fans): they need a higher minimum to start turning, and calibration will measure it.")
    if any(not c["has_tach"] for c in channels):
        notes.append("Some channels have no tachometer (no RPM feedback): they would be controlled from temperature alone, with a conservative floor.")
    for c in channels:
        if not c["readable"]:
            if c.get("discrete"):
                notes.append(f"{c['chip']}: the BIOS fan has a few fixed speeds (off, low, high) and cannot be read back. DLLM can raise it and gives it back to the BIOS, and never lets it be off.")
            else:
                notes.append(f"{c['chip']} {c['id'].split('/')[-1]}: the driver does not let its value be read; it is probably managed by the firmware.")
    if controllers:
        notes.append("Another controller is running (" + ", ".join(x["name"] for x in controllers) + "): DLLM will not take over a channel without being told to.")
    try:
        disks = [d for d in os.listdir(os.path.join(root_sys, "block")) if re.fullmatch(r"sd[a-z]+", d)]
    except OSError:
        disks = []
    if disks and not any(s["chip"] in ("drivetemp", "smartctl") for s in sensors) and not virt:
        notes.append("SATA disks found but no temperature for them: `modprobe drivetemp` (and load it at boot) makes the kernel publish it.")
    if os.path.exists(os.path.join(root_sys, "../dev/ipmi0")) or os.path.exists("/dev/ipmi0") or os.path.isdir(os.path.join(root_sys, "module/ipmi_si")):
        notes.append("A BMC (IPMI) is present: its temperatures and fans are listed when `ipmitool` can read them (as root); its own firmware regulates the fans and DLLM does not take them over.")
    if any(s["limit_source"] == "assumed" for s in sensors if s["primary"]):
        notes.append("Some components publish no limit: a conservative default by class is used for them (marked «assumed»).")
    return notes


def scan(root=HWMON, proc="/proc", run=None, which=shutil.which, nvidia_run=None, root_sys="/sys", root_fs="/", smart=True):
    if not sys.platform.startswith("linux") and root == HWMON:        # (tests give their own sysfs)
        return _scan_other(which, nvidia_run)
    zones = scan_zones(os.path.join(root_sys, "class/thermal"))
    sensors, fans, channels, chips = scan_hwmon(root, zones, cpu_model(root_fs))
    covered = {_zone_of(c["device"]) for c in chips}
    has_cpu = any(x["class"] == "cpu" and x["primary"] for x in sensors)
    for z, v in zones.items():                                 # a zone no hwmon chip stands for (the SoC of a board, a package sensor)
        if z in covered:
            continue
        zc = classify(v["type"], v["type"])
        if zc == "cpu" and has_cpu:                            # the same package that coretemp or k10temp already reports
            continue
        limit, hard, target, src = derive_limits(zc, v.get("passive", v.get("hot")), v.get("critical"), None)
        sensors.append({"id": f"{z}/temp", "chip": "thermal_zone", "label": v["type"], "class": zc, "primary": True, "temp": v["temp"], "limit": limit, "hard": hard,
                        "target": target, "limit_source": "zone" if src == "sensor" else src, "margin": round(limit - v["temp"], 1), "level": level(v["temp"], limit, hard, target)})
    ns, nf = scan_nvidia(nvidia_run, which)
    for f in nf:                                                 # the fans of an NVIDIA card are driven through its driver (NVML), as a channel of 0-100 %
        i = f["id"].split("/")[0][len("nvidia"):]
        if f.get("percent") is not None:
            f["channel"] = f"nvidia{i}/fan"
            channels.append({"id": f"nvidia{i}/fan", "chip": "nvidia-smi", "path": f"nvidia:{i}", "range": 100, "value": f["percent"], "readable": True, "enable": None,
                             "mode": "auto", "has_enable": False, "method": "nvml", "signal": None, "chip_curve": False, "rpm_target": False, "has_tach": False,
                             "signal_switchable": False, "writable": nvml_available()})
    is_, if_ = scan_ipmi(None if run is None else run, which)
    sensors += is_
    fans += if_
    sensors += ns + (scan_smart(run, which, root_sys) if smart and not any(c["chip"] == "drivetemp" for c in chips) else [])
    fans += nf
    controllers = detect_controllers(proc, run, which)
    virt = virtualization(root_fs, run, which)
    return _pack(sensors, fans, channels, chips, controllers, _hints(sensors, fans, channels, controllers, virt, root_sys), virt)


def _pack(sensors, fans, channels, chips, controllers, notes, virt):
    prim = [s for s in sensors if s["primary"]]
    worst = max(prim or sensors, key=lambda s: (s["temp"] - s["target"]), default=None)
    ctl = bool(channels) and not virt
    return {
        "time": time.time(), "scope": {"virtual": virt}, "sensors": sensors, "fans": fans, "channels": channels, "chips": chips, "controllers": controllers,
        "notes": notes,
        "summary": {"sensors": len(sensors), "fans": len(fans), "channels": len(channels), "controllable": ctl and any(c["writable"] for c in channels),
                    "control_possible": ctl, "hottest": ({"label": worst["label"], "chip": worst["chip"], "temp": worst["temp"], "level": worst["level"]} if worst else None),
                    "levels": {k: sum(1 for s in prim if s["level"] == k) for k in ("ok", "warm", "hot", "critical")}},
    }


def _scan_other(which, nvidia_run):
    """Windows and macOS: no hwmon or thermal zones. NVIDIA cards are still read (nvidia-smi exists there). On Windows the CPU, board, fans and disks come from
    LibreHardwareMonitor's library when it is installed (see docs/COOLING-WINDOWS.md); without it DLLM says how to get them."""
    ns, nf = scan_nvidia(nvidia_run, which)
    sensors, fans, channels, notes, virt = list(ns), list(nf), [], [], None
    if sys.platform == "win32":
        virt = _win_virtual()
        from . import winlhm
        raw = winlhm.sensors() if not virt else []
        if raw:
            s2, f2, c2 = winlhm.to_scan(raw, _win_cpu())
            sensors += s2
            fans += f2
            channels += c2
            if not any(x["class"] == "cpu" for x in s2):
                notes.append("LibreHardwareMonitor is running but reads no CPU temperature: its driver (PawnIO) is probably not installed, so the CPU, the board and the fans cannot be reached (see docs/COOLING-WINDOWS.md).")
            if channels and not any(c["has_tach"] for c in channels):
                notes.append("Some channels have no tachometer (no RPM feedback): they would be controlled from temperature alone, with a conservative floor.")
        elif virt:
            notes.append(f"This is a {virt}: the CPU, chassis fans and board sensors belong to the physical host, which a virtual machine cannot see. To see and control them, install DLLM on the host itself in cooling-only mode (`dllm agent --cooling-only`, it lends nothing and runs no model) and add it to this cluster.")
        else:
            notes.append("To read the CPU, the board and the fans of this Windows computer DLLM uses the library of LibreHardwareMonitor (open source) with its driver PawnIO: install it from the Cooling tab, or see docs/COOLING-WINDOWS.md.")
    else:
        notes.append("On this system DLLM reads the NVIDIA cards (nvidia-smi). Board and CPU sensors and fans have no standard interface here yet: Windows is on the roadmap (see docs/COOLING-WINDOWS.md).")
    return _pack(sensors, fans, channels, [], [], notes, virt)


@functools.lru_cache(maxsize=1)
def _win_virtual():
    """«kvm», «hyper-v»… on a virtual Windows (its sensors belong to the host), else None."""
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "(Get-CimInstance Win32_ComputerSystem | Select-Object -First 1 | ForEach-Object { $_.Manufacturer + '|' + $_.Model })"],
                             capture_output=True, text=True, timeout=20).stdout.strip().lower()
    except (OSError, subprocess.SubprocessError):
        return None
    for key, name in (("qemu", "kvm"), ("kvm", "kvm"), ("vmware", "vmware"), ("virtualbox", "virtualbox"), ("microsoft corporation|virtual machine", "hyper-v"), ("xen", "xen"), ("parallels", "parallels")):
        if key in out:
            return name
    return None


@functools.lru_cache(maxsize=1)
def _win_cpu():
    try:
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name"],
                              capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def cached(ttl=5.0, **kw):
    """The scan of the last few seconds (the panel and the orchestrator may ask often)."""
    with _LOCK:
        if _CACHE["v"] is not None and time.time() - _CACHE["t"] < ttl and not kw:
            return _CACHE["v"]
        v = scan(**kw)
        if not kw:
            _CACHE.update(t=time.time(), v=v)
        return v


def collect(cl, timeout=6.0):
    """What the panel shows: the enabled flag and, for every computer (the orchestrator's own and each node), its scan. The nodes are asked in parallel and a slow or old
    one does not hold the others back (a node without this feature answers 404 and is listed as «not supported»)."""
    from . import orchestrator as _o
    enabled = bool((cl.cluster_opts() or {}).get("cooling"))
    out = {"enabled": enabled, "machines": [], "names": (cl.cluster_opts() or {}).get("cooling_names") or {}}
    if not enabled:
        return out
    results = {}

    def ask(n):
        try:
            results[n.id] = _o.call_agent(cl.reg.secret, n, "GET", "/thermal", timeout=timeout)
        except Exception as e:   # noqa: BLE001
            results[n.id] = {"error": str(e)[:120]}
    nodes = [n for n in cl.reg.all() if cl.reg.is_up(n)]      # a node that is off is not asked (and not listed)
    th = [threading.Thread(target=ask, args=(n,), daemon=True) for n in nodes]
    [t.start() for t in th]
    [t.join(timeout + 1) for t in th]
    from . import fanctl
    local = fanctl.live(cached())
    local_ids = {"127.0.0.1", "localhost"}
    out["machines"].append({"name": "orchestrator", "id": "local", "local": True, "data": local})
    for n in nodes:
        if getattr(n, "host", "") in local_ids:
            continue
        r = results.get(n.id) or {"error": "no answer"}
        err = r.get("error")
        out["machines"].append({"name": getattr(n, "name", n.id) or n.id, "id": n.id, "data": None if err else r, "error": err,
                                "reason": (None if not err else "old" if "404" in err else "unreachable")})   # 404: a DLLM from before this feature
    return out


NAME_MAX = 40


def act(cl, what, req):
    """The panel's writes: `name` (give a sensor, fan or channel a name of the user's own), `identify` (that channel at full speed for a few seconds) and `restore`.
    The machine is the id the panel got from `collect` («local» is the orchestrator's own computer). Returns (status, body)."""
    from . import fanctl
    from . import orchestrator as _o
    mid = str(req.get("machine") or "")
    if what == "name":
        key = f"{mid}|{req.get('id') or ''}"
        if not mid or not req.get("id") or len(key) > 200:
            return 400, {"error": "machine and id are needed"}
        name = " ".join(str(req.get("name") or "").split())[:NAME_MAX]
        cur = cl.cluster_opts()
        names = dict(cur.get("cooling_names") or {})
        if name:
            names[key] = name
        else:
            names.pop(key, None)
        cur["cooling_names"] = names
        cl._save_cluster_opts(cur)
        return 200, {"ok": True, "names": names}
    if what not in ("identify", "restore", "profile", "calibrate", "lhm"):
        return 404, {"error": "unknown"}
    path = str(req.get("path") or "")
    secs = req.get("seconds") or fanctl.SECONDS
    if mid in ("local", ""):
        cl.event(f"cooling: {what} of {path} on the orchestrator's computer", kind="system")
        return fanctl.identify(path, secs) if what == "identify" else fanctl.profile(path, req) if what == "profile" else fanctl.calibrate(req) if what == "calibrate" else fanctl.lhm_install(req) if what == "lhm" else fanctl.restore(path)
    n = next((x for x in cl.reg.all() if x.id == mid), None)
    if n is None:
        return 404, {"error": "that computer is not in the cluster"}
    try:
        cl.event(f"cooling: {what} of {path} on {getattr(n, 'name', n.id)}", kind="system")
        out = _o.call_agent(cl.reg.secret, n, "POST", f"/fan/{what}", dict(req, path=path, seconds=secs), timeout=40)
        return 200, out
    except Exception as e:   # noqa: BLE001
        st = getattr(e, "status", None)
        if st == 412:
            return 412, {"error": "the permission to move fans is not installed on that computer", "needs_helper": True}
        if st == 404:
            return 409, {"error": "that computer runs a DLLM older than this feature: update it"}
        return (st if st in (404, 409, 500) else 502), {"error": str(e)[:200]}
