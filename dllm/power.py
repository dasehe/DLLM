# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Que el equipo no deje caer el nodo (0.49.0): un portátil o un mini-PC que se suspende, o un adaptador de red USB que Windows o
Linux «duermen» para ahorrar energía, hacen que el nodo desaparezca del clúster a ratos (visto con un adaptador USB de 2,5 G).

Mientras el agente está activo y el ajuste `power_tweaks` esté encendido (por defecto sí; el instalador avisa y el orquestador lo
puede apagar nodo a nodo) DLLM:
  · impide la suspensión del sistema (Windows: SetThreadExecutionState; Linux: un bloqueo de systemd-inhibit que muere con el agente);
  · Windows (con permisos de administrador): desactiva la suspensión selectiva del adaptador de red y la «eficiencia energética»
    (EEE/Green Ethernet) de su driver, la suspensión selectiva de USB (corriente y batería) y suspender el equipo con corriente;
  · Linux (con root): mantiene encendidos los adaptadores de red USB (power/control = on) y apaga el ahorro de energía del Wi-Fi.
Lo anterior se guarda en `power_backup.json` y `revert()` lo deja como estaba. Todo es «mejor esfuerzo»: lo que no se puede (sin permisos,
sin esa herramienta) se anota en `skipped` y no impide arrancar."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from . import config

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
USB_SUB, USB_SELECTIVE = "2a737441-1930-4402-8d77-b2bebba308a3", "48e6b7a6-50f5-4782-a5d4-53bb8f07e226"
SLEEP_SUB, STANDBY_IDLE = "238c9fa8-0aad-41ed-83f4-97be242c8f20", "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"
VIDEO_SUB, VIDEO_IDLE = "7516b95f-f776-4464-8c53-06167f40cc99", "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"
BUTTONS_SUB, LID_ACTION = "4f971e89-eebd-4455-a8de-9e59040e7347", "5ca83367-6e45-459f-a27b-476b1d01c936"   # cerrar la tapa: 0 = no hacer nada
CONSOLE_LOCK = "8ec4b3a5-6868-48c2-be75-4f3044be88a7"   # apagar la pantalla con la sesión bloqueada (oculto; 1 min por defecto)

# PowerShell: desactiva los ahorros de energía de los adaptadores físicos conectados y devuelve en JSON lo que había antes
PS_APPLY = r"""
$ErrorActionPreference = 'SilentlyContinue'
$o = @{ admin = $false; adapters = @(); adv = @(); wmi = @(); skipped = @() }
$o.admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $o.admin) { $o | ConvertTo-Json -Compress -Depth 5; exit 0 }
# 'Allow the computer to turn off this device' for the adapter and the USB hubs it hangs from
function Disable-PnpPower($id) {
  foreach ($w in (Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable | Where-Object { $_.InstanceName -like ($id + '*') })) {
    if ($w.Enable) { $w | Set-CimInstance -Property @{ Enable = $false }; $script:o.wmi += @{ inst = $w.InstanceName } }
  }
}
foreach ($a in (Get-NetAdapter -Physical | Where-Object Status -eq 'Up')) {
  $pid_ = $a.PnPDeviceID
  Disable-PnpPower $pid_
  for ($i = 0; $i -lt 5 -and $pid_; $i++) {   # USB hubs and, at the end of the chain, the board's USB (xHCI) controller
    $pid_ = (Get-PnpDeviceProperty -InstanceId $pid_ -KeyName 'DEVPKEY_Device_Parent').Data
    if ($pid_ -match '^USB\\') { Disable-PnpPower $pid_ }
    elseif ($pid_ -match '^PCI\\') { Disable-PnpPower $pid_; break }
  }
  $pm = Get-NetAdapterPowerManagement -Name $a.Name
  if ($pm -and "$($pm.SelectiveSuspend)" -eq 'Enabled') {
    Set-NetAdapterPowerManagement -Name $a.Name -SelectiveSuspend Disabled
    $o.adapters += @{ name = $a.Name; selective = 'Enabled' }
  }
  foreach ($p in (Get-NetAdapterAdvancedProperty -Name $a.Name | Where-Object { $_.DisplayName -match 'Green Ethernet|Energy.?Efficient|EEE|Power Saving|Ahorro' -and $_.DisplayValue -notmatch 'Disabled|Off|Desactiv' })) {
    $off = $p.ValidDisplayValues | Where-Object { $_ -match '^(Disabled|Off|Desactivado)' } | Select-Object -First 1
    if ($off) { Set-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $p.DisplayName -DisplayValue $off; $o.adv += @{ name = $a.Name; prop = $p.DisplayName; value = $p.DisplayValue } }
  }
}
$o | ConvertTo-Json -Compress -Depth 5
"""
PS_REVERT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$o = '__JSON__' | ConvertFrom-Json
foreach ($a in @($o.adapters)) { if ($a.name) { Set-NetAdapterPowerManagement -Name $a.name -SelectiveSuspend $a.selective } }
foreach ($p in @($o.adv)) { if ($p.name) { Set-NetAdapterAdvancedProperty -Name $p.name -DisplayName $p.prop -DisplayValue $p.value } }
foreach ($x in @($o.wmi)) { if ($x.inst) { Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable | Where-Object { $_.InstanceName -eq $x.inst } | Set-CimInstance -Property @{ Enable = $true } } }
"""


def _run(cmd, timeout=90):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def _hex_values(text):
    return [int(h, 16) for h in re.findall(r"0x([0-9a-fA-F]{8})", text or "")]


class Power:
    def __init__(self, home=None, run=None, system=None, sysfs="/sys/class/net", admin=None):
        self.file = Path(home or config.home()) / "power_backup.json"
        self.run = run or _run
        # DLLM_POWER_DRYRUN=1 (pruebas): no toca nada del equipo, solo lleva la cuenta
        self.sys = system or ("dry" if os.environ.get("DLLM_POWER_DRYRUN") else "windows" if os.name == "nt" else "linux")
        self.sysfs = sysfs
        self._admin = admin
        self.lock = threading.RLock()
        self.enabled, self.items, self.skipped = False, [], []
        self._stop = self._thread = self._inhibit = None

    # ------------------------------------------------------------------ estado
    def status(self):
        with self.lock:
            return {"enabled": self.enabled, "items": list(self.items), "skipped": list(self.skipped), "os": self.sys}

    def _load(self):
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, d):
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            if d:
                self.file.write_text(json.dumps(d), encoding="utf-8")
            elif self.file.exists():
                self.file.unlink()
        except OSError:
            pass

    def is_admin(self):
        """¿Con permisos para tocar la red y la energía del sistema? El agente NO corre como administrador/root (por seguridad): esa
        parte se aplica al instalar o con `dllm power on` desde una consola de administrador/root."""
        if self._admin is not None:
            return bool(self._admin() if callable(self._admin) else self._admin)
        try:
            if self.sys == "windows":
                import ctypes
                return bool(ctypes.windll.shell32.IsUserAnAdmin())
            return os.geteuid() == 0
        except (AttributeError, OSError):
            return False

    # ------------------------------------------------------------------ aplicar / deshacer
    def apply(self):
        with self.lock:
            if self.enabled:
                return self.status()
            self.items, self.skipped = [], []
            backup = self._load()
            if self.sys == "dry":
                self.items.append("simulado")
            else:
                (self._apply_windows if self.sys == "windows" else self._apply_linux)(backup)
            self._save(backup)
            self.enabled = True
            return self.status()

    def revert(self):
        with self.lock:
            backup = self._load()
            self._release_awake()
            if self.sys == "windows" and backup.get("windows") and not self.is_admin():
                self.skipped.append("el ahorro de energía de la red y de USB sigue desactivado: deshacerlo necesita permisos de "
                                    "administrador (`dllm power off` en una consola de administrador)")
                self.enabled, self.items = False, []
                return self.status()   # se conserva la copia para poder deshacerlo luego
            if self.sys != "dry":
                (self._revert_windows if self.sys == "windows" else self._revert_linux)(backup)
            self._save({})
            self.enabled, self.items, self.skipped = False, [], []
            return self.status()

    # ------------------------------------------------------------------ Windows
    def _powercfg_get(self, sub, setting):
        rc, out = self.run(["powercfg", "/q", "SCHEME_CURRENT", sub, setting])
        v = _hex_values(out)
        return (v[-2], v[-1]) if rc == 0 and len(v) >= 2 else None   # (corriente, batería)

    def _apply_windows(self, backup):
        self._hold_awake_windows()
        self.items.append("sin suspensión del sistema mientras el nodo esté activo")
        if not self.is_admin():
            if backup.get("windows"):
                self.items.append("ahorro de energía de la red y de USB: ya desactivado (con permisos de administrador)")
            else:
                self.skipped.append("el ahorro de energía de la red y de USB se desactiva solo con permisos de administrador: "
                                    "ejecuta `dllm power on` en una consola de administrador")
            return
        w = backup.setdefault("windows", {})
        if "wmi" in w or "adapters" in w:   # la parte de red ya está hecha: no se vuelve a leer (lo «actual» ya sería lo cambiado y se perdería el original)
            self.items.append("ahorro de energía de la red y de USB: ya desactivado")
        else:
            rc, out = self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_APPLY])
            try:
                res = json.loads(out[out.index("{"):out.rindex("}") + 1])
            except ValueError:
                res = None
            if not res:
                self.skipped.append("no se pudo consultar a los adaptadores de red")
            elif not res.get("admin"):
                self.skipped.append("el ahorro de energía de la red y de USB se desactiva solo con permisos de administrador")
            else:
                w["adapters"], w["adv"], w["wmi"] = res.get("adapters") or [], res.get("adv") or [], res.get("wmi") or []
                for a in w["adapters"]:
                    self.items.append(f"adaptador {a['name']}: sin suspensión selectiva")
                for p in w["adv"]:
                    self.items.append(f"adaptador {p['name']}: «{p['prop']}» desactivado")
                if w["wmi"]:
                    self.items.append(f"«permitir que el equipo apague este dispositivo» desactivado en {len(w['wmi'])} dispositivo(s) (adaptador, concentradores y controlador USB)")
        # «display»: los portátiles con espera moderna (S0) entran en ella al apagarse la pantalla y entonces Windows apaga el
        # adaptador de red USB (visto en un Latitude 5330): con corriente la pantalla no se apaga mientras el nodo esté activo
        pc, changed = w.setdefault("powercfg", {}), False
        for key, sub, setting, both in (("usb", USB_SUB, USB_SELECTIVE, True), ("standby", SLEEP_SUB, STANDBY_IDLE, False),
                                        ("display", VIDEO_SUB, VIDEO_IDLE, False), ("lockdisplay", VIDEO_SUB, CONSOLE_LOCK, False),
                                        ("lid", BUTTONS_SUB, LID_ACTION, False)):
            if key in pc:   # ya aplicado (su valor original está en la copia)
                continue
            if key in ("lockdisplay", "lid"):   # ajustes ocultos: se hace visible para poder leer su valor (no cambia nada más)
                self.run(["powercfg", "/attributes", sub, setting, "-ATTRIB_HIDE"])
            cur = self._powercfg_get(sub, setting)
            if cur is None:
                continue
            pc[key] = list(cur)
            for kind, val in (("ac", cur[0]), ("dc", cur[1])):
                if val != 0 and (both or kind == "ac"):
                    self.run(["powercfg", f"/set{kind}valueindex", "SCHEME_CURRENT", sub, setting, "0"])
                    changed = True
                    self.items.append({"usb": "suspensión selectiva de USB", "standby": "suspender el equipo",
                                       "display": "apagar la pantalla (evita la espera moderna, que apaga el adaptador de red USB)",
                                       "lockdisplay": "apagar la pantalla con la sesión bloqueada",
                                       "lid": "suspender al cerrar la tapa"}[key]
                                      + (" con corriente" if kind == "ac" else " con batería") + " desactivada")
        if changed:
            self.run(["powercfg", "/setactive", "SCHEME_CURRENT"])
        if not (w.get("adapters") or w.get("adv") or w.get("wmi") or pc):
            backup.pop("windows", None)

    def _revert_windows(self, backup):
        w = backup.get("windows") or {}
        if w.get("adapters") or w.get("adv") or w.get("wmi"):
            self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                      PS_REVERT.replace("__JSON__", json.dumps({"adapters": w.get("adapters") or [], "adv": w.get("adv") or [],
                                                                "wmi": w.get("wmi") or []}).replace("'", "''"))])
        for key, sub, setting in (("usb", USB_SUB, USB_SELECTIVE), ("standby", SLEEP_SUB, STANDBY_IDLE), ("display", VIDEO_SUB, VIDEO_IDLE),
                                    ("lockdisplay", VIDEO_SUB, CONSOLE_LOCK), ("lid", BUTTONS_SUB, LID_ACTION)):
            prev = (w.get("powercfg") or {}).get(key)
            if prev:
                for kind, val in (("ac", prev[0]), ("dc", prev[1])):
                    self.run(["powercfg", f"/set{kind}valueindex", "SCHEME_CURRENT", sub, setting, str(int(val))])
        if w.get("powercfg"):
            self.run(["powercfg", "/setactive", "SCHEME_CURRENT"])

    def _hold_awake_windows(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop = threading.Event()

        def hold(stop):
            try:
                import ctypes
                k = ctypes.windll.kernel32
                k.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)   # es por hilo: este hilo vive mientras dure el nodo
                stop.wait()
                k.SetThreadExecutionState(ES_CONTINUOUS)
            except (OSError, AttributeError):
                pass
        self._thread = threading.Thread(target=hold, args=(self._stop,), daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ Linux
    def _usb_device(self, ifname):
        """Directorio sysfs del dispositivo USB del que cuelga una interfaz de red (None si no es USB)."""
        try:
            p = Path(os.path.realpath(os.path.join(self.sysfs, ifname, "device")))
        except OSError:
            return None
        while p != p.parent:
            if re.fullmatch(r"\d+-\d+(\.\d+)*", p.name) and (p / "power" / "control").exists():
                return p
            p = p.parent
        return None

    def _apply_linux(self, backup):
        lx = backup.setdefault("linux", {})
        if shutil.which("systemd-inhibit"):
            try:
                self._inhibit = subprocess.Popen(
                    ["systemd-inhibit", "--what=sleep:idle:handle-lid-switch", "--who=DLLM", "--why=Nodo de DLLM activo",
                     "--mode=block", "sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 5; done"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                try:
                    self._inhibit.wait(timeout=1.0)   # si systemd lo rechaza (sin sesión interactiva) termina enseguida
                    why = (self._inhibit.stderr.read() or "").strip().splitlines()
                    self._inhibit.stderr.close()
                    self._inhibit = None
                    self.skipped.append("systemd no deja bloquear la suspensión sin una sesión iniciada o permisos de root"
                                        + (f" ({why[0][:80]})" if why else "")
                                        + ": si hace falta, desactiva la suspensión con `sudo systemctl mask sleep.target suspend.target`")
                except subprocess.TimeoutExpired:
                    self.items.append("sin suspensión del sistema mientras el nodo esté activo")
            except OSError as e:
                self.skipped.append(f"no se pudo impedir la suspensión ({e})")
        else:
            self.skipped.append("no hay systemd-inhibit: no se impide la suspensión del sistema")
        usb, wifi = lx.setdefault("usb", {}), lx.setdefault("wifi", [])
        try:
            names = sorted(os.listdir(self.sysfs))
        except OSError:
            names = []
        for n in names:
            if n == "lo":
                continue
            d = self._usb_device(n)
            if d is not None:
                ctl = d / "power" / "control"
                try:
                    cur = ctl.read_text().strip()
                    if cur != "on":
                        ctl.write_text("on")
                        usb[str(ctl)] = cur
                        self.items.append(f"adaptador USB {n}: siempre encendido")
                except OSError as e:
                    self.skipped.append(f"adaptador USB {n}: {'requiere root' if isinstance(e, PermissionError) else e}")
            if os.path.isdir(os.path.join(self.sysfs, n, "wireless")) and shutil.which("iw"):
                rc, out = self.run(["iw", "dev", n, "get", "power_save"])
                if rc == 0 and re.search(r"power save:\s*on", out, re.I):
                    rc2, _ = self.run(["iw", "dev", n, "set", "power_save", "off"])
                    if rc2 == 0:
                        wifi.append(n)
                        self.items.append(f"Wi-Fi {n}: sin ahorro de energía")
                    else:
                        self.skipped.append(f"Wi-Fi {n}: requiere root")

    def _revert_linux(self, backup):
        lx = backup.get("linux") or {}
        for ctl, prev in (lx.get("usb") or {}).items():
            try:
                Path(ctl).write_text(prev)
            except OSError:
                pass
        for n in lx.get("wifi") or []:
            self.run(["iw", "dev", n, "set", "power_save", "on"])

    # ------------------------------------------------------------------ común
    def _release_awake(self):
        if self._stop:
            self._stop.set()
            self._stop = self._thread = None
        if self._inhibit and self._inhibit.poll() is None:
            self._inhibit.terminate()
            try:
                self._inhibit.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._inhibit.kill()
        self._inhibit = None


def cli(action):
    """`dllm power on|off|status` desde una consola de administrador/root: aplica o deshace la parte que el agente no puede hacer
    (el agente no corre con esos permisos). Devuelve (código de salida, líneas de texto)."""
    p = Power()
    if action == "status":
        b = p._load()
        return 0, ["Ajustes de energía aplicados: " + ("sí" if b.get("windows") or b.get("linux", {}).get("usb") or b.get("linux", {}).get("wifi") else "no (o solo la suspensión mientras el nodo corre)"),
                   "Permisos de administrador/root: " + ("sí" if p.is_admin() else "no")]
    if action == "on":
        st = p.apply()
        p._release_awake()   # el bloqueo de suspensión es del agente, no de esta consola
    else:
        st = p.revert()
    lines = [("Hecho: " if action == "on" else "Deshecho: ") + i for i in st["items"]] or ([] if action == "off" else ["Nada que cambiar"])
    lines += ["No se pudo: " + x for x in st["skipped"]]
    return (1 if st["skipped"] and action != "status" and not st["items"] else 0), lines
