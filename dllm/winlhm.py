# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Temperatures and fans of a PHYSICAL Windows computer, through LibreHardwareMonitor's library (see docs/COOLING-WINDOWS.md).

Windows has no standard interface for the CPU, the fans or the board: they need a kernel driver. DLLM ships none. Instead it uses the library of LibreHardwareMonitor (MPL-2.0,
open source), which the user has installed (or lets DLLM download from the project's own releases into DLLM's folder), together with its driver (PawnIO) for the CPU and the board's chip.

- A small PowerShell program (`PS_BRIDGE`) loads the library, and talks to DLLM through lines of JSON on its standard input and output: `scan` (every temperature, fan and control),
  `set` (a control at a percentage, with a time to live), `default` (give it back), `quit`.
- **Dead man:** every `set` carries a deadline; the bridge gives a control back to its firmware when the deadline passes without renewal, and when the standard input closes (DLLM died),
  and again when it exits. The bridge needs no other timer: if DLLM freezes, the deadline expires.
- The bridge never opens the GPUs (they are managed by their own drivers and by `nvidia-smi`/ADL; see the roadmap).
- DLLM's service on Windows already runs with administrator rights (SYSTEM), which the library needs to talk to its driver.
Standard library only. Experimental: it has been written against the library's documented API and checked with a fake bridge; see the notes of docs/COOLING-WINDOWS.md for what is verified."""
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

ID_RE = re.compile(r"^/[A-Za-z0-9_./\-]{1,120}$")
LIB = "LibreHardwareMonitorLib.dll"
RELEASES = "https://api.github.com/repos/LibreHardwareMonitor/LibreHardwareMonitor/releases/latest"
ASSET = "LibreHardwareMonitor.zip"            # the .NET Framework build: it runs in Windows PowerShell 5.1, which every Windows has

PS_BRIDGE = r"""
$Lib = $env:DLLM_LHM_LIB
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Emit($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress -Depth 6)); [Console]::Out.Flush() }
try {
  [void][System.Reflection.Assembly]::LoadFrom($Lib)
  $c = New-Object LibreHardwareMonitor.Hardware.Computer
  $c.IsCpuEnabled = $true; $c.IsMotherboardEnabled = $true; $c.IsControllerEnabled = $true; $c.IsStorageEnabled = $true; $c.IsMemoryEnabled = $true
  $c.IsGpuEnabled = $false; $c.IsNetworkEnabled = $false; $c.IsBatteryEnabled = $false; $c.IsPsuEnabled = $false
  $c.Open()
} catch { Emit @{ ok = $false; error = $_.Exception.Message }; exit 1 }
$touched = @{}
function AllHardware {
  $list = New-Object System.Collections.ArrayList
  $q = New-Object System.Collections.Queue
  foreach ($h in $c.Hardware) { $q.Enqueue($h) }
  while ($q.Count -gt 0) { $h = $q.Dequeue(); $h.Update(); [void]$list.Add($h); foreach ($s in $h.SubHardware) { $q.Enqueue($s) } }
  , $list
}
function Scan {
  $out = New-Object System.Collections.ArrayList
  foreach ($h in (AllHardware)) {
    foreach ($s in $h.Sensors) {
      $t = [string]$s.SensorType
      if ($t -ne 'Temperature' -and $t -ne 'Fan' -and $t -ne 'Control') { continue }
      $e = @{ id = $s.Identifier.ToString(); hw = [string]$h.HardwareType; hwname = $h.Name; name = $s.Name; type = $t; value = $s.Value; min = $s.Min; max = $s.Max }
      if ($s.Control -ne $null) { $e.control = $true; $e.mode = [string]$s.Control.ControlMode; $e.min_sw = $s.Control.MinSoftwareValue; $e.max_sw = $s.Control.MaxSoftwareValue }
      [void]$out.Add($e)
    }
  }
  , $out
}
function FindSensor($id) {
  foreach ($h in (AllHardware)) { foreach ($s in $h.Sensors) { if ($s.Identifier.ToString() -eq $id) { return $s } } }
  $null
}
function GiveBack($id) {
  $s = FindSensor $id
  if ($s -ne $null -and $s.Control -ne $null) { $s.Control.SetDefault() }
  $touched.Remove($id)
}
Emit @{ ok = $true; ready = $true }
# [Console]::In.ReadLineAsync() never completes under Windows PowerShell 5.1 when polled (checked on a real Windows 11): a StreamReader on the raw stdin does
$stdin = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), (New-Object System.Text.UTF8Encoding($false)))
$task = $stdin.ReadLineAsync()
try {
  while ($true) {
    if ($task.IsCompleted) {
      $line = $task.Result
      if ($line -eq $null) { break }
      $task = $stdin.ReadLineAsync()
      try {
        $m = $line | ConvertFrom-Json
        if ($m.cmd -eq 'quit') { break }
        elseif ($m.cmd -eq 'scan') { Emit @{ ok = $true; sensors = (Scan) } }
        elseif ($m.cmd -eq 'set') {
          $errs = @{}
          foreach ($o in $m.orders) {
            $s = FindSensor $o.id
            if ($s -eq $null -or $s.Control -eq $null) { $errs[$o.id] = 'not a control'; continue }
            try { $s.Control.SetSoftware([single]$o.value); $touched[$o.id] = (Get-Date).AddSeconds([int]$m.ttl) } catch { $errs[$o.id] = $_.Exception.Message }
          }
          Emit @{ ok = ($errs.Count -eq 0); errors = $errs }
        }
        elseif ($m.cmd -eq 'default') { foreach ($id in $m.ids) { GiveBack $id }; Emit @{ ok = $true } }
        else { Emit @{ ok = $false; error = 'unknown command' } }
      } catch { Emit @{ ok = $false; error = $_.Exception.Message } }
    }
    $now = Get-Date
    foreach ($id in @($touched.Keys)) { if ($touched[$id] -lt $now) { GiveBack $id } }
    Start-Sleep -Milliseconds 100
  }
} finally {
  foreach ($id in @($touched.Keys)) { try { GiveBack $id } catch { } }
  try { $c.Close() } catch { }
}
"""


def log(*a):
    try:
        from . import orch_base
        orch_base.log(*a)
    except Exception:   # noqa: BLE001
        pass


# ------------------------------------------------------------------ finding and installing the library
def home():
    from . import config
    return config.home() / "lhm"


def candidates():
    pf = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramData"), os.environ.get("LOCALAPPDATA")]
    paths = [os.environ.get("DLLM_LHM")] + [os.path.join(p, d) for p in pf if p for d in ("LibreHardwareMonitor", "DLLM\\lhm")]
    paths.append(str(home()))
    return [p for p in paths if p]


def find_lib():
    """Path of LibreHardwareMonitorLib.dll if it is installed where DLLM looks (its folder, the program's folder, an environment variable), else None."""
    for d in candidates():
        for f in (Path(d) / LIB, *Path(d).glob("*/" + LIB)) if os.path.isdir(d) else ():
            if f.is_file():
                return str(f)
    return None


def release(urlopen=urllib.request.urlopen):
    """(version, url, size, sha256 or None) of the latest official release's .NET Framework build."""
    with urlopen(urllib.request.Request(RELEASES, headers={"User-Agent": "dllm"}), timeout=20) as r:
        d = json.loads(r.read())
    for a in d.get("assets", []):
        if a.get("name") == ASSET:
            dig = (a.get("digest") or "")
            return d.get("tag_name"), a["browser_download_url"], a.get("size"), (dig.split(":", 1)[1] if dig.startswith("sha256:") else None)
    raise RuntimeError("the release has no " + ASSET)


def install_lib(dest=None, urlopen=urllib.request.urlopen, rel=None):
    """Downloads the official release into DLLM's folder (user-initiated from the panel) and checks it against the SHA-256 GitHub publishes for the asset. Returns the DLL's path.
    It does NOT install the driver (PawnIO): that is a kernel driver and the user installs it knowingly (see docs/COOLING-WINDOWS.md)."""
    import hashlib
    import tempfile
    version, url, size, sha = rel or release(urlopen)
    dest = Path(dest or home())
    dest.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as t:
        with urlopen(urllib.request.Request(url, headers={"User-Agent": "dllm"}), timeout=120) as r:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                h.update(b)
                t.write(b)
    try:
        if sha and h.hexdigest().lower() != sha.lower():
            raise RuntimeError("the download does not match the checksum GitHub publishes: not installed")
        with zipfile.ZipFile(t.name) as z:
            for n in z.namelist():                                   # no path may leave the folder
                if os.path.isabs(n) or ".." in Path(n).parts:
                    raise RuntimeError("the archive has an unsafe path: not installed")
            z.extractall(dest)
    finally:
        os.unlink(t.name)
    lib = next((str(p) for p in dest.rglob(LIB)), None)
    if not lib:
        raise RuntimeError("the archive has no " + LIB)
    (dest / "VERSION").write_text(str(version))
    return lib


# ------------------------------------------------------------------ the bridge
class Bridge:
    def __init__(self, lib, popen=subprocess.Popen, exe="powershell.exe"):
        self.lib, self.popen, self.exe = lib, popen, exe
        self.proc = None
        self.lines = queue.Queue()
        self.lock = threading.Lock()
        self.error = None

    def start(self, timeout=40):
        import base64
        enc = base64.b64encode(PS_BRIDGE.encode("utf-16-le")).decode()
        # the library path travels in the environment of the child, never inside the script
        self.proc = self.popen([self.exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc], env=dict(os.environ, DLLM_LHM_LIB=self.lib), stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._pump, daemon=True, name="lhm-bridge").start()
        first = self._read(timeout)
        if not first or not first.get("ready"):
            self.error = (first or {}).get("error") or "the bridge did not start"
            self.close()
            raise RuntimeError(self.error)

    def _pump(self):
        for line in self.proc.stdout:
            try:
                self.lines.put(json.loads(line))
            except ValueError:
                pass
        self.lines.put(None)

    def _read(self, timeout):
        try:
            return self.lines.get(timeout=timeout)
        except queue.Empty:
            return None

    def ask(self, msg, timeout=20):
        with self.lock:
            if not self.alive():
                raise RuntimeError("the bridge is not running")
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
            r = self._read(timeout)
        if r is None:
            raise RuntimeError("the bridge did not answer")
        return r

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def scan(self):
        r = self.ask({"cmd": "scan"})
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "scan failed")
        s = r.get("sensors") or []
        return [s] if isinstance(s, dict) else s            # Windows PowerShell 5.1 may write a list of one as a bare object

    def set(self, orders, ttl):
        """orders: [(identifier, percent)]. Returns {identifier: reason} for those refused."""
        bad = [i for i, _ in orders if not ID_RE.match(i or "")]
        if bad:
            return {i: "not a valid identifier" for i in bad}
        r = self.ask({"cmd": "set", "ttl": int(ttl), "orders": [{"id": i, "value": float(v)} for i, v in orders]})
        return dict(r.get("errors") or {}) if not r.get("ok") else {}

    def default(self, ids):
        ids = [i for i in ids if ID_RE.match(i or "")]
        if ids:
            self.ask({"cmd": "default", "ids": ids})

    def close(self):
        if self.proc is not None:
            try:
                if self.proc.poll() is None:
                    self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    self.proc.stdin.flush()
                    self.proc.wait(8)             # it gives every control back before it exits
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
            try:
                if self.proc.poll() is None:
                    self.proc.kill()
            except OSError:
                pass


_B = {"b": None, "lock": threading.Lock(), "cache": (0.0, [])}


def bridge():
    """The running bridge, started on first use; None when the library is not installed or does not start (the reason is in `last_error()`)."""
    with _B["lock"]:
        b = _B["b"]
        if b is not None and b.alive():
            return b
        lib = find_lib()
        if not lib:
            _B["err"] = "LibreHardwareMonitor is not installed"
            return None
        try:
            b = Bridge(lib)
            b.start()
            import atexit
            atexit.register(b.close)
            _B["b"] = b
            _B["err"] = None
            return b
        except (RuntimeError, OSError) as e:
            _B["err"] = str(e)[:200]
            return None


def last_error():
    return _B.get("err")


def sensors(max_age=2.0):
    """Raw sensors of the bridge (cached for `max_age` seconds); [] if there is none."""
    t, v = _B["cache"]
    if time.time() - t < max_age:
        return v
    b = bridge()
    if b is None:
        return []
    try:
        v = b.scan()
    except RuntimeError:
        v = []
    _B["cache"] = (time.time(), v)
    return v


# ------------------------------------------------------------------ into DLLM's own shapes
HW_CLASS = {"Cpu": "cpu", "Storage": "storage", "Memory": "memory", "Motherboard": "board", "SuperIO": "board", "EmbeddedController": "board", "Cooler": "other",
            "GpuNvidia": "gpu", "GpuAmd": "gpu", "GpuIntel": "gpu"}
PRIMARY_CPU = re.compile(r"^(cpu package|package|core \(tctl/tdie\)|tctl/tdie|tctl|tdie|cpu die.*|cpu)$", re.I)      # the package, not a core or a core complex (CCD1 (Tdie))


def _index(ident):
    m = re.search(r"/(?:fan|control)/(\d+)$", ident)
    return (ident.rsplit("/", 2)[0], m.group(1)) if m else None


def to_scan(raw, cpu_name=""):
    """(sensors, fans, channels) in the same shape as the Linux scan, from the bridge's raw list."""
    from . import thermal
    sensors, fans, channels = [], [], []
    rpm_of = {}
    for r in raw:
        if r.get("type") == "Fan" and r.get("value") is not None:
            k = _index(r["id"])
            if k:
                rpm_of[k] = int(r["value"])
    prim_cpu = [r for r in raw if r.get("type") == "Temperature" and r.get("hw") == "Cpu" and PRIMARY_CPU.search(r.get("name", ""))]
    for r in raw:
        t, cls = r.get("type"), HW_CLASS.get(r.get("hw"), "other")
        v = r.get("value")
        if t == "Temperature":
            if v is None or v <= 0 or v > 150:                       # nothing connected
                continue
            name = r.get("name", "")
            if cls == "cpu":
                primary = bool(PRIMARY_CPU.search(name)) or (not prim_cpu and name.lower() == "core max")
            elif cls in ("storage", "memory"):
                primary = name.lower() in ("temperature", "composite") or cls == "memory"
            else:
                primary = False                                      # board and Super I/O inputs: listed, never an alarm
            limit, hard, target, src = thermal.derive_limits(cls, None, None, None, "ssd" if cls == "storage" else None)
            if cls == "cpu" and thermal.known_cpu_limit(cpu_name or r.get("hwname")):
                k = thermal.known_cpu_limit(cpu_name or r.get("hwname"))
                limit, hard, target, src = k, k + 10.0, k - thermal.MARGIN["cpu"], "known"
            sensors.append({"id": r["id"], "chip": "librehardwaremonitor", "label": (name if cls != "storage" else f"{r.get('hwname')} ({name})") or r["id"], "class": cls,
                            "primary": primary, "temp": float(v), "limit": limit, "hard": hard, "target": target, "limit_source": src, "margin": round(limit - float(v), 1),
                            "level": thermal.level(float(v), limit, hard, target)})
        elif t == "Fan":
            k = _index(r["id"])
            fans.append({"id": r["id"], "chip": "librehardwaremonitor", "label": f"{r.get('hwname')} {r.get('name')}", "rpm": int(v) if v is not None else None, "percent": None,
                         "min": None, "max": None, "channel": (r["id"].replace("/fan/", "/control/") if k else None)})
        elif t == "Control" and r.get("control"):
            k = _index(r["id"])
            channels.append({"id": r["id"], "chip": "librehardwaremonitor", "path": r["id"], "range": 100, "value": round(v) if v is not None else None, "readable": v is not None,
                             "enable": None, "mode": "auto" if r.get("mode") == "Default" else "manual", "has_enable": False, "method": "lhm", "signal": None,
                             "chip_curve": False, "rpm_target": False, "has_tach": bool(k and k in rpm_of), "signal_switchable": False, "writable": True,
                             "min": r.get("min_sw"), "max": r.get("max_sw")})
    return sensors, fans, channels


def rpm_by_channel(raw):
    """{control identifier: rpm of the fan with the same index on the same chip} for the stall detection."""
    rpm = {}
    for r in raw:
        if r.get("type") == "Fan" and r.get("value") is not None:
            rpm[r["id"].replace("/fan/", "/control/")] = int(r["value"])
    return rpm
