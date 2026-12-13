# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Instalación de llama.cpp (binarios oficiales), copia del programa, servicios de arranque y diagnóstico.

Notas de diseño:
- Los binarios se descargan de las releases oficiales de ggml-org/llama.cpp y se verifican con el
  sha256 que publica la API de GitHub (si lo da). Se extraen con comprobación anti path-traversal.
- Todos los equipos deben usar la MISMA build: el orquestador publica la etiqueta (bNNNN) en el
  código de unión y los nodos descargan exactamente esa.
- Windows: se descarga el zip 'win-cpu' y encima el del backend (vulkan/cuda/rocm/sycl) en la misma carpeta.
- CUDA (Windows y Linux): se elige el paquete de la versión de CUDA más alta que admita el driver
  (nvidia-smi) y se añade su runtime (cudart). Si no se puede usar, el asistente prueba Vulkan y luego CPU.
"""
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from . import cleanup, config, hw, util

GH_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
UA = {"User-Agent": "dllm-installer"}
EXE = ".exe" if os.name == "nt" else ""


class InstallError(Exception):
    pass


class PolicyBlocked(InstallError):
    """Windows (Control inteligente de aplicaciones, AppLocker/WDAC) impide ejecutar llama.cpp: probar otro backend
    no sirve, porque todos los paquetes llevan DLL sin firmar."""


# ============================================================ plataforma
CUDA_RE = re.compile(r"CUDA\s+(?:UMD\s+|Driver\s+)?Version\s*:\s*([\d.]+)")


def parse_cuda_version(text):
    """Versión de CUDA que admite el driver según `nvidia-smi`. Los drivers recientes imprimen «CUDA UMD Version: 13.5» (con «KMD
    Version» al lado) en vez de «CUDA Version: 12.x»: con la expresión antigua no se reconocía CUDA y el instalador caía a Vulkan (0.48.42)."""
    m = CUDA_RE.search(text or "")
    return m.group(1) if m else None


def _cuda_version():
    try:
        r = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=8)
        return parse_cuda_version(r.stdout)
    except Exception:
        return None


def _other_gpus(osn):
    try:
        if osn == "linux" and shutil.which("lspci"):
            out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=8).stdout
            return [l.split(": ", 1)[-1] for l in out.splitlines()
                    if re.search(r"VGA|3D|Display", l) and re.search(r"AMD|ATI|Intel", l)]
        if osn == "windows":
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "(Get-CimInstance Win32_VideoController).Name"],
                                 capture_output=True, text=True, timeout=15).stdout
            return [l.strip() for l in out.splitlines() if re.search(r"AMD|Radeon|Intel", l)]
    except Exception:
        pass
    return []


def platform_info():
    osn = {"linux": "linux", "windows": "windows"}.get(platform.system().lower(), platform.system().lower())
    m = platform.machine().lower()
    arch = "arm64" if m in ("arm64", "aarch64") else "x64" if m in ("x86_64", "amd64") else m
    total, avail = hw.mem_info()
    return {"os": osn, "arch": arch, "python": platform.python_version(), "cores": os.cpu_count() or 1,
            "ram_total": total, "ram_free": avail, "nvidia": hw.nvidia_gpus(), "cuda": _cuda_version(),
            "other_gpu": _other_gpus(osn), "host": platform.node()}


# Backends con paquete oficial por sistema y arquitectura, del más rápido al más compatible
BACKENDS_BY_OS = {
    ("windows", "x64"): ["cuda", "vulkan", "rocm", "sycl", "cpu"],
    ("windows", "arm64"): ["cuda", "vulkan", "cpu"],
    ("linux", "x64"): ["cuda", "vulkan", "rocm", "sycl", "cpu"],
    ("linux", "arm64"): ["cuda", "vulkan", "cpu"],
}
MIN_CUDA = (12, 4)  # el paquete CUDA más antiguo que publica llama.cpp
BACKEND_NOTES = {
    "cuda": "NVIDIA, el más rápido (necesita driver con CUDA ≥ 12.4)",
    "vulkan": "cualquier GPU (AMD, Intel, NVIDIA) con driver actualizado",
    "rocm": "AMD con ROCm/HIP instalado (experimental; Vulkan suele ir igual de bien)",
    "sycl": "Intel Arc con oneAPI instalado (experimental)",
    "cpu": "sin GPU",
}


def suggest_backends(info):
    """(sugerido, [alternativas válidas en esta plataforma, de la más rápida a la más compatible]).
    NVIDIA con driver suficiente → CUDA; otra GPU (o NVIDIA antigua) → Vulkan; sin GPU → CPU."""
    opts = BACKENDS_BY_OS.get((info["os"], info.get("arch", "x64")), ["cpu"])
    cuda_ok = bool(info["nvidia"]) and _ver(info["cuda"]) >= MIN_CUDA
    gpu = bool(info["nvidia"] or info["other_gpu"])
    sug = "cuda" if cuda_ok and "cuda" in opts else ("vulkan" if gpu and "vulkan" in opts else "cpu")
    return sug, opts


def backend_warning(backend, info):
    """Aviso si hay una GPU NVIDIA pero no se va a usar CUDA (con el motivo), o None."""
    if not info.get("nvidia") or backend == "cuda":
        return None
    cuda = info.get("cuda")
    if not cuda:
        why = "nvidia-smi no informa de la versión de CUDA"
    elif _ver(cuda) < MIN_CUDA:
        why = f"el driver solo admite CUDA {cuda} y hace falta ≥ {MIN_CUDA[0]}.{MIN_CUDA[1]}"
    else:
        why = "se eligió otro backend"
    return (f"hay una GPU NVIDIA ({info['nvidia'][0]['name']}) pero se usará {backend}, no CUDA: {why}. "
            "Actualiza el driver de NVIDIA (en una VM, el del sistema invitado) y repite el asistente con "
            "--backend cuda")


def fallback_backends(backend, info):
    """Orden de reintento si el backend elegido no arranca: el elegido, luego Vulkan (si hay GPU) y CPU."""
    _, opts = suggest_backends(info)
    out = [backend]
    for b in ("vulkan", "cpu"):
        if b in opts and b not in out and (b == "cpu" or info["nvidia"] or info["other_gpu"]):
            out.append(b)
    return out


def _ver(s):
    try:
        return tuple(int(x) for x in str(s).split("."))
    except ValueError:
        return (0,)


# ============================================================ releases
# Paquetes que debe tener una versión para considerarla «completa»: así cualquier nodo que se una al clúster
# (Windows CPU/Vulkan/CUDA, Linux CPU/Vulkan/CUDA) encuentra el suyo de la MISMA versión que el orquestador.
CORE_ASSETS = (r"-bin-win-cpu-x64\.zip$", r"-bin-win-vulkan-x64\.zip$", r"-bin-win-cuda-[\d.]+-x64\.zip$",
               r"-bin-ubuntu-x64\.tar\.gz$", r"-bin-ubuntu-vulkan-x64\.tar\.gz$",
               r"-bin-ubuntu-cuda-[\d.]+-x64\.tar\.gz$")
RE_BUILD_TAG = re.compile(r"b(\d+)")


def _gh_json(url):
    req = urllib.request.Request(url, headers={**UA, "Accept": "application/vnd.github+json"})
    try:
        with util.urlopen_roots(req, timeout=30) as r:
            return json.load(r)
    except Exception as e:
        raise InstallError(f"no se pudo consultar las releases de llama.cpp ({e}). "
                           "Sin Internet: usa 'carpeta existente' o DLLM_RELEASE_FILE.")


def _release(data):
    assets = [{"name": a["name"], "url": a["browser_download_url"], "size": a.get("size", 0),
               "sha256": (a.get("digest") or "").replace("sha256:", "") or None} for a in data.get("assets", [])]
    return {"tag": data["tag_name"], "assets": assets}


def missing_core(rel):
    names = [a["name"] for a in rel["assets"]]
    return [p for p in CORE_ASSETS if not any(re.search(p, n) for n in names)]


def choose_release(releases):
    """La compilación bNNNN más reciente con todos los paquetes habituales. Se ignoran borradores y etiquetas que no
    son compilaciones (p. ej. «v1.0.0», que llama.cpp marca como Latest pero no trae binarios). Las compilaciones
    bNNNN se aceptan aunque estén marcadas como pre-release: desde v1.0.0, llama.cpp las publica así."""
    builds = [r for r in releases if RE_BUILD_TAG.fullmatch(r.get("tag_name", "")) and not r.get("draft")]
    builds.sort(key=lambda r: int(r["tag_name"][1:]), reverse=True)
    for r in builds:
        rel = _release(r)
        if not missing_core(rel):
            return rel
    if builds:
        raise InstallError("ninguna versión reciente de llama.cpp publica todos los paquetes (Windows, Linux, Mac); "
                           "vuelve a intentarlo más tarde o usa una carpeta con llama.cpp ya instalado")
    raise InstallError("no se encontraron compilaciones de llama.cpp (etiquetas bNNNN) en sus releases")


def fetch_release(tag=None):
    """Devuelve {'tag', 'assets': [{name,url,size,sha256}]}. Sin etiqueta: la compilación completa más reciente
    (ver choose_release). DLLM_RELEASE_FILE (JSON de una release o lista de releases) permite instalar sin Internet."""
    f = os.environ.get("DLLM_RELEASE_FILE")
    if f:
        data = json.loads(Path(f).read_text())
        if isinstance(data, list):
            if tag:
                hit = next((r for r in data if r.get("tag_name") == tag), None)
                if not hit:
                    raise InstallError(f"la versión {tag} de llama.cpp no existe")
                return _release(hit)
            return choose_release(data)
        return _release(data)
    if tag:
        if not RE_BUILD_TAG.fullmatch(tag):
            raise InstallError(f"'{tag}' no es una compilación de llama.cpp (se esperaba bNNNN)")
        return _release(_gh_json(f"{GH_API}/tags/{tag}"))
    return choose_release(_gh_json(f"{GH_API}?per_page=40"))


def _find(assets, pattern):
    rx = re.compile(pattern)
    return next((a for a in assets if rx.search(a["name"])), None)


def _pick_cuda(assets, osp, arch, cuda):
    """(paquete, runtime) de la versión de CUDA más alta que admite el driver. osp: 'win' o 'ubuntu'."""
    ext = r"\.zip" if osp == "win" else r"\.tar\.gz"
    cands = []
    for a in assets:
        m = re.match(rf"^llama-.*-bin-{osp}-cuda-(?:cu)?([\d.]+)-{arch}{ext}$", a["name"])
        if m and _ver(m.group(1)) <= (_ver(cuda) if cuda else (99,)):
            cands.append((_ver(m.group(1)), m.group(1), a))
    if not cands:
        raise InstallError(f"ningún paquete CUDA de llama.cpp es compatible con tu driver (CUDA {cuda or '?'}): "
                           "actualiza el driver de NVIDIA o usa Vulkan")
    _, ver, pkg = max(cands, key=lambda c: c[0])
    rt = _find(assets, rf"^cudart-.*{osp}-cuda-(?:cu)?{re.escape(ver)}-{arch}{ext}$")
    return pkg, rt


def pick_assets(assets, osn, arch, backend, cuda=None):
    """Lista de archivos a descargar: el primero trae los ejecutables, el resto se superponen."""
    ext = r"\.(?:tar\.gz|zip)$"
    extra = []
    if osn == "linux":
        if backend == "cuda":
            main, rt = _pick_cuda(assets, "ubuntu", arch, cuda)
            extra += [rt] if rt else []
        else:
            mid = {"cpu": "", "vulkan": "vulkan-", "rocm": r"rocm-[\d.]+-", "sycl": "sycl-fp16-"}.get(backend)
            if mid is None:
                raise InstallError(f"no hay binarios precompilados de '{backend}' para Linux "
                                   "(usa cuda/vulkan/rocm/sycl/cpu o compila con scripts/build-llamacpp.sh)")
            main = _find(assets, rf"^llama-.*-bin-ubuntu-{mid}{arch}{ext}")
    elif osn == "windows":
        main = _find(assets, rf"^llama-.*-bin-win-(?:cpu|avx2)-{arch}\.zip$")
        if backend == "cuda":
            pkg, rt = _pick_cuda(assets, "win", arch, cuda)
            extra += [pkg] + ([rt] if rt else [])
        elif backend in ("vulkan", "rocm", "sycl"):
            pat = {"vulkan": "vulkan", "rocm": r"(?:rocm|hip)[\w.-]*", "sycl": "sycl"}[backend]
            ov = _find(assets, rf"^llama-.*-bin-win-{pat}-{arch}\.zip$")
            if not ov:
                name = {"vulkan": "Vulkan", "rocm": "ROCm", "sycl": "SYCL"}[backend]
                raise InstallError(f"esta versión de llama.cpp no incluye el paquete {name} para Windows")
            extra.append(ov)
    else:
        raise InstallError(f"sistema no soportado: {osn}")
    if not main:
        names = ", ".join(a["name"] for a in assets[:12])
        raise InstallError(f"no hay paquete de llama.cpp para {osn}/{arch}/{backend} en esta release. "
                           f"Disponibles: {names} …")
    return [main] + extra


def download(url, dest, sha256=None, progress=None):
    """Descarga con barra de progreso y verificación sha256. Devuelve True si se verificó el hash."""
    h, got = hashlib.sha256(), 0
    req = urllib.request.Request(url, headers=UA)
    try:
        with util.urlopen_roots(req, timeout=60) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if progress and total:
                    progress(int(got * 100 / total))
    except Exception as e:
        raise InstallError(f"descarga fallida ({url}): {e}")
    if sha256:
        if h.hexdigest() != sha256.lower():
            Path(dest).unlink(missing_ok=True)
            raise InstallError("el sha256 de la descarga no coincide con el publicado: archivo descartado")
        return True
    return False


def safe_extract(archive, dest):
    """Extrae zip/tar.gz rechazando rutas fuera de `dest` y enlaces que escapen."""
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    def inside(p):
        p = Path(os.path.realpath(p))
        return p == dest or dest in p.parents

    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                if not inside(dest / m.filename):
                    raise InstallError(f"ruta peligrosa en el archivo: {m.filename}")
            z.extractall(dest)
            for m in z.infolist():
                mode = m.external_attr >> 16
                if mode & 0o111 and not m.is_dir():
                    os.chmod(dest / m.filename, 0o755)
        return
    with tarfile.open(archive) as t:
        for m in t.getmembers():
            if not inside(dest / m.name):
                raise InstallError(f"ruta peligrosa en el archivo: {m.name}")
            if m.issym() and not inside((dest / m.name).parent / m.linkname):
                raise InstallError(f"enlace simbólico peligroso: {m.name} -> {m.linkname}")
            if m.islnk() and not inside(dest / m.linkname):
                raise InstallError(f"enlace duro peligroso: {m.name} -> {m.linkname}")
            if m.isdev() or m.isfifo():
                raise InstallError(f"entrada especial no permitida: {m.name}")
        try:
            t.extractall(dest, filter="data")
        except TypeError:  # Python < 3.12
            t.extractall(dest)


def locate_bin(root, need=("llama-server", "rpc-server")):
    """Carpeta (dentro de root) que contiene los ejecutables necesarios."""
    for d, _, files in os.walk(root):
        if all(any(a + EXE in files for a in hw.bin_names(n)) for n in need):
            return Path(d)
    return None


def link_runtime_libs(root, bin_dir):
    """Linux: el runtime de CUDA (cudart) viene en su propia carpeta junto a la de llama.cpp y el cargador solo busca en
    la de los ejecutables ($ORIGIN): se enlazan allí sus bibliotecas .so para que `libggml-cuda.so` las encuentre."""
    if os.name == "nt":
        return
    for d, _, files in os.walk(root):
        if Path(d) == Path(bin_dir):
            continue
        for f in files:
            dst = Path(bin_dir) / f
            if ".so" in f and not dst.exists() and not dst.is_symlink():
                try:
                    dst.symlink_to(Path(d) / f)
                except OSError:
                    pass


def bin_path(bin_dir, name):
    """Ruta del ejecutable `name` en bin_dir, aceptando sus nombres alternativos (ggml-rpc-server/rpc-server)."""
    paths = [Path(bin_dir or "") / (a + EXE) for a in hw.bin_names(name)]
    return next((p for p in paths if p.is_file()), paths[0])


# Códigos NTSTATUS con los que Windows impide cargar un ejecutable o una DLL
WIN_BLOCKED = {0xC0E90002: "sac", 0xC0000428: "firma", 0xC000007B: "imagen", 0xC0000135: "dll"}
SAC_HINT = ("Windows lo ha bloqueado: el «Control inteligente de aplicaciones» (Smart App Control) no deja cargar las "
            "DLL sin firmar de llama.cpp (error 0xc0e90002). Desactívalo en Seguridad de Windows → Control de "
            "aplicaciones y navegador → Configuración de Control inteligente de aplicaciones → Desactivado (es irreversible: "
            "Windows no deja reactivarlo salvo reinstalando), y vuelve a instalar. Ver docs/TROUBLESHOOTING.md")


VCREDIST_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")
VCREDIST_CMD = "winget install -e --id Microsoft.VCRedist.2015+.x64"
VCREDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
VCREDIST_HINT = ("falta una DLL (0xc0000135): casi siempre es el «Visual C++ Redistributable 2015-2022 (x64)», que un Windows recién "
                 "instalado no trae y llama.cpp necesita. Instálalo con `" + VCREDIST_CMD + "` (o desde " + VCREDIST_URL +
                 ") y vuelve a instalar; si ya lo tienes, reinstala llama.cpp o el runtime de tu GPU")


def vcredist_missing(sysdir=None):
    """DLL del Visual C++ Redistributable (x64) que faltan en System32 (solo Windows; [] si están o no se puede saber).
    Python de python.org lleva las suyas en su carpeta, por eso puede haber Python sin esto en System32 y llama.cpp no arranca."""
    if sysdir is None:
        if os.name != "nt":
            return []
        sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    try:
        return [d for d in VCREDIST_DLLS if not os.path.isfile(os.path.join(sysdir, d))]
    except OSError:
        return []


def vcredist_warning(sysdir=None):
    """Aviso (en español; quien lo muestra lo traduce) de que falta el Visual C++ Redistributable y el instalador lo va a instalar;
    None si no hace falta."""
    miss = vcredist_missing(sysdir)
    if not miss:
        return None
    return ("Falta el «Visual C++ Redistributable 2015-2022 (x64)» (" + ", ".join(miss) + "), que llama.cpp necesita: el instalador lo "
            "descargará de Microsoft (con firma comprobada) y lo instalará; si no puede, hazlo tú con `" + VCREDIST_CMD + "` (o desde " + VCREDIST_URL + ").")


def ensure_vcredist(progress=None, sysdir=None, download=None, run=None, is_admin=None):
    """Instala el Visual C++ Redistributable (x64) de Microsoft si falta (0.48.15: llama.cpp no arranca sin él, 0xc0000135).
    Descarga el instalador oficial, comprueba que tiene firma válida de Microsoft y lo ejecuta en silencio (con elevación si no
    se es administrador). Devuelve un texto con lo hecho, o None si no hacía falta. Lanza InstallError si no se pudo.
    `download`, `run` e `is_admin` se inyectan en las pruebas."""
    miss = vcredist_missing(sysdir)
    if not miss:
        return None
    say = progress or (lambda pct, msg: None)
    exe = os.path.join(tempfile.mkdtemp(prefix="dllm-vc-"), "vc_redist.x64.exe")
    try:
        say(0, "descargando el Visual C++ Redistributable de Microsoft")
        (download or _download_file)(VCREDIST_URL, exe)
        if not os.path.isfile(exe) or os.path.getsize(exe) < 5 << 20:
            raise InstallError("la descarga del Visual C++ Redistributable no es válida")
        say(60, "comprobando la firma de Microsoft")
        if run is None and os.name == "nt":
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                f"$s = Get-AuthenticodeSignature -LiteralPath '{exe}'; "
                                "if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'O=Microsoft Corporation') { 'OK' }"],
                               capture_output=True, text=True, timeout=120)
            if "OK" not in r.stdout:
                raise InstallError("el instalador descargado no lleva una firma válida de Microsoft: no se ejecuta")
        say(70, "instalando el Visual C++ Redistributable")
        admin = is_admin() if is_admin else is_windows_admin()
        cmd = [exe, "/install", "/quiet", "/norestart"]
        if not admin:  # pide elevación (aparece el aviso de Windows)
            cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                   f"$p = Start-Process -FilePath '{exe}' -ArgumentList '/install','/quiet','/norestart' -Verb RunAs -Wait -PassThru; exit $p.ExitCode"]
        code = (run or (lambda c: subprocess.run(c, timeout=900).returncode))(cmd)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise InstallError(f"no se pudo instalar el Visual C++ Redistributable ({e}); instálalo con `{VCREDIST_CMD}` o desde {VCREDIST_URL}")
    finally:
        shutil.rmtree(os.path.dirname(exe), ignore_errors=True)
    if code not in (0, 1638, 3010):   # 1638: ya hay una versión más nueva; 3010: hecho, pide reiniciar
        raise InstallError(f"el instalador del Visual C++ Redistributable terminó con el código {code}; instálalo con `{VCREDIST_CMD}`")
    still = vcredist_missing(sysdir)
    if still:
        raise InstallError("tras instalar el Visual C++ Redistributable siguen faltando " + ", ".join(still)
                           + (" (reinicia Windows y vuelve a intentarlo)" if code == 3010 else ""))
    return "Visual C++ Redistributable instalado" + (" (Windows pide reiniciar)" if code == 3010 else "")


def _download_file(url, dest):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "dllm-installer"})
    with util.urlopen_roots(req, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def smart_app_control(read=None):
    """Estado del «Control inteligente de aplicaciones» de Windows 11: «on», «evaluation» (se está evaluando el equipo y puede
    activarse solo), «off», o None si no es Windows o no se puede saber. Es la causa de que Windows bloquee las DLL sin firmar de
    llama.cpp. `read` (para pruebas): función que devuelve el valor del registro."""
    if read is None:
        if os.name != "nt":
            return None

        def read():
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
                return winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0]
    try:
        return {0: "off", 1: "on", 2: "evaluation"}.get(int(read()))
    except (OSError, ValueError, TypeError, ImportError):
        return None


_SAC_TAIL = ("Windows bloqueará llama.cpp, que no está firmado, y DLLM no podrá arrancar el motor. Para usar este equipo con DLLM "
             "tienes que desactivarlo en Seguridad de Windows → Control de aplicaciones y navegador → Configuración de Control "
             "inteligente de aplicaciones → Desactivado. OJO: es irreversible; Windows no deja volver a activarlo salvo reinstalando "
             "el sistema (Defender y SmartScreen siguen activos). Si no quieres desactivarlo, usa otro equipo o Linux.")
SAC_WARNING = "Este equipo tiene activado el «Control inteligente de aplicaciones» (Smart App Control): " + _SAC_TAIL
SAC_WARNING_EVAL = ("Este equipo tiene el «Control inteligente de aplicaciones» (Smart App Control) en modo evaluación, y Windows "
                    "puede activarlo solo: " + _SAC_TAIL)


def sac_warning(read=None):
    """Aviso (en español; quien lo muestra lo traduce) antes de instalar si el Control inteligente de aplicaciones está activo o en
    evaluación; None si no hace falta."""
    st = smart_app_control(read)
    return SAC_WARNING if st == "on" else SAC_WARNING_EVAL if st == "evaluation" else None


# Errores de Win32 (OSError.winerror) al lanzar un ejecutable que una directiva de control de aplicaciones bloquea
WIN_POLICY_ERRORS = (4551, 1260)  # 4551: «Una directiva de Control de aplicaciones bloqueó este archivo»
POLICY_HINT = "Una directiva de Control de aplicaciones de Windows ha bloqueado llama.cpp. " + SAC_HINT


def explain_exit(code):
    """Texto para un código de salida de Windows que indica un bloqueo de carga, o None."""
    kind = WIN_BLOCKED.get((code or 0) & 0xFFFFFFFF)
    if kind == "sac":
        return SAC_HINT
    if kind == "firma":
        return "Windows exige una firma que el ejecutable no tiene (0xc0000428): revisa la directiva de control de aplicaciones"
    if kind == "imagen":
        return "ejecutable o DLL de otra arquitectura o dañado (0xc000007b): reinstala llama.cpp"
    if kind == "dll":
        return VCREDIST_HINT
    return None


def run_check(binary):
    """(ok, texto) de ejecutar el binario: detecta librerías que faltan, bloqueos de Windows, etc.
    llama-server responde a --version; rpc-server no lo admite, así que se le pide --help (carga igualmente
    todos los backends, que es lo que puede fallar, imprime el uso y sale con 0)."""
    rpc = hw.is_rpc_server(binary)
    try:
        r = subprocess.run([str(binary), "--help" if rpc else "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired:
        msg = "no respondió a --version en 60 s"
        if hw.smart_app_control() in ("on", "eval"):
            msg += ". " + SAC_HINT
        return False, msg
    except Exception as e:
        if getattr(e, "winerror", None) in WIN_POLICY_ERRORS:
            return False, POLICY_HINT
        return False, str(e)
    out = (r.stdout + r.stderr).strip()
    if r.returncode and explain_exit(r.returncode):
        return False, explain_exit(r.returncode)
    if rpc:
        return r.returncode == 0 and "usage:" in out.lower(), out
    return bool(re.search(r"version:\s*\d+", out)), out


def tag_from_build(build):
    m = re.match(r"(\d+)", build or "")
    return f"b{m.group(1)}" if m else None


_BACKEND_LIB = {"cuda": "cuda", "vulkan": "vulkan", "rocm": "hip", "sycl": "sycl"}
_CUDA_HINT = ("instala el runtime de CUDA 12 (p. ej. «sudo apt install nvidia-cuda-toolkit» o el paquete "
              "cuda-libraries-12-x del repositorio de NVIDIA) y vuelve a intentarlo")


def gpu_backend_problem(bin_dir, backend):
    """Motivo (texto) por el que el llama.cpp de `bin_dir` con `backend` no ve la GPU. En Linux los backends son
    bibliotecas que llama.cpp carga al arrancar y, si les falta una dependencia, las omite sin avisar: aquí se
    pregunta a `ldd` qué falta."""
    lib = _BACKEND_LIB.get(backend, backend)
    files = sorted(Path(bin_dir).glob(f"*ggml-{lib}*")) if bin_dir else []
    if not files:
        return f"el paquete de llama.cpp no incluye el backend {backend}"
    if os.name != "nt" and shutil.which("ldd"):
        missing = []
        for f in files:
            try:
                out = subprocess.run(["ldd", str(f)], capture_output=True, text=True, timeout=20).stdout
            except (OSError, subprocess.TimeoutExpired):
                continue
            missing += [m for m in re.findall(r"^\s*(\S+)\s+=>\s+not found", out, re.M) if m not in missing]
        if missing:
            hint = _CUDA_HINT if backend == "cuda" else "instala el driver o el runtime de esa tecnología"
            return f"llama.cpp con {backend} no ve la GPU: faltan bibliotecas ({', '.join(missing[:6])}); {hint}"
    if backend == "cuda":
        return "llama.cpp con cuda no detecta la GPU: revisa el driver de NVIDIA (nvidia-smi) y el runtime de CUDA 12"
    return f"llama.cpp con {backend} no detecta la GPU: revisa el driver"


# Bibliotecas del sistema que llama.cpp necesita en Linux y paquete que las trae según el gestor (0.48.28: un Ubuntu Server
# mínimo no trae libgomp1 y el rpc-server no arrancaba; ahora el instalador la instala)
_LIB_PACKAGES = {
    "libgomp": {"apt-get": "libgomp1", "dnf": "libgomp", "yum": "libgomp", "pacman": "gcc-libs", "zypper": "libgomp1", "apk": "libgomp"},
    "libvulkan": {"apt-get": "libvulkan1", "dnf": "vulkan-loader", "yum": "vulkan-loader", "pacman": "vulkan-icd-loader",
                  "zypper": "libvulkan1", "apk": "vulkan-loader"},
}


def install_system_libs(out, which=shutil.which, run=None, euid=None, interactive=None):
    """Si `out` (la salida de un ejecutable que no arranca) dice que falta libgomp o libvulkan, intenta instalarla con el gestor de
    paquetes del sistema: como root, con `sudo` sin contraseña o con `sudo` normal si hay terminal. Devuelve el texto de lo hecho o
    None si no se pudo o no hacía falta. Nunca lanza."""
    if os.name == "nt":
        return None
    libs = [k for k in _LIB_PACKAGES if k in (out or "")]
    if not libs:
        return None
    mgr = next((m for m in ("apt-get", "dnf", "yum", "pacman", "zypper", "apk") if which(m)), None)
    if not mgr:
        return None
    pk = [_LIB_PACKAGES[k][mgr] for k in libs]
    cmd = {"apt-get": ["apt-get", "install", "-y"], "dnf": ["dnf", "install", "-y"], "yum": ["yum", "install", "-y"],
           "pacman": ["pacman", "-S", "--noconfirm"], "zypper": ["zypper", "--non-interactive", "install"],
           "apk": ["apk", "add"]}[mgr] + pk
    runner = run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=900).returncode)
    root = (os.geteuid() if hasattr(os, "geteuid") else 0) == 0 if euid is None else euid == 0
    try:
        if not root:
            if not which("sudo"):
                return None
            tty = sys.stdin.isatty() if interactive is None else interactive
            if runner(["sudo", "-n", "true"]) != 0 and not tty:
                return None          # sin contraseña ni terminal: no se puede pedir; el mensaje explica qué instalar
            cmd = ["sudo"] + cmd
        if mgr == "apt-get":
            runner((["sudo"] if not root else []) + ["apt-get", "update", "-qq"])
        return f"instalado {', '.join(pk)}" if runner(cmd) == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _pkg_manager(which=shutil.which):
    return next((m for m in ("apt-get", "dnf", "yum", "pacman", "zypper", "apk") if which(m)), None)


def _privileged(cmd, which=shutil.which, run=None, euid=None, interactive=None):
    """`cmd` con los privilegios necesarios: tal cual si somos root, con `sudo` si se puede usar (sin contraseña o con terminal);
    None si no hay forma de elevarse."""
    if (os.geteuid() if hasattr(os, "geteuid") else 0) == 0 if euid is None else euid == 0:
        return list(cmd)
    if not which("sudo"):
        return None
    runner = run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=60).returncode)
    tty = sys.stdin.isatty() if interactive is None else interactive
    if runner(["sudo", "-n", "true"]) != 0 and not tty:
        return None
    return ["sudo"] + list(cmd)


_VK_DRIVER_PKGS = {  # controladores Vulkan de Mesa (Intel / AMD) según el gestor de paquetes
    "intel": {"apt-get": "mesa-vulkan-drivers", "dnf": "mesa-vulkan-drivers", "yum": "mesa-vulkan-drivers", "pacman": "vulkan-intel",
              "zypper": "libvulkan_intel", "apk": "mesa-vulkan-intel"},
    "amd": {"apt-get": "mesa-vulkan-drivers", "dnf": "mesa-vulkan-drivers", "yum": "mesa-vulkan-drivers", "pacman": "vulkan-radeon",
            "zypper": "libvulkan_radeon", "apk": "mesa-vulkan-ati"},
}
_VK_ICD = {"intel": "intel_icd", "amd": "radeon_icd"}


def _ldconfig_has(lib, run=None):
    try:
        out = (run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=20).stdout))(["ldconfig", "-p"])
    except (OSError, subprocess.SubprocessError):
        return True      # no se puede comprobar: no se alarma
    return lib in (out or "")


def _common_checks(add, install_dir, free_bytes=None, reach=None):
    """Red hacia GitHub y espacio en disco: valen igual en Linux y en Windows."""
    bad = []
    for host in ("api.github.com", "codeload.github.com"):
        try:
            if reach:
                ok = reach(host)
            else:
                import socket
                socket.create_connection((host, 443), timeout=6).close()
                ok = True
        except OSError:
            ok = False
        if not ok:
            bad.append(host)
    add("red", "error" if bad else "ok", f"sin acceso a {', '.join(bad)} (red, proxy o cortafuegos): hace falta para descargar llama.cpp" if bad
        else "acceso a GitHub correcto")
    try:
        free = free_bytes if free_bytes is not None else shutil.disk_usage(install_dir if os.path.isdir(install_dir) else os.path.dirname(install_dir) or "/").free
        need = 3 << 30
        add("disco", "error" if free < need else "ok", f"quedan {free / (1 << 30):.1f} GiB libres en {install_dir} y llama.cpp necesita unos 3" if free < need
            else f"{free / (1 << 30):.0f} GiB libres")
    except OSError:
        pass


def linux_preflight(info, backend, install_dir, fix=True, which=shutil.which, run=None, euid=None, interactive=None,
                    user=None, free_bytes=None, reach=None, ldconfig=None, dri=None, icd_dirs=("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d"),
                    groups_of=None):
    """Mide si este Linux cumple lo que DLLM necesita y, con `fix`, instala o corrige lo que pueda (0.48.29). Devuelve una lista de
    {"id", "level": ok|fixed|warn|error, "msg"}. Cubre: red hacia GitHub, espacio en disco, bibliotecas del sistema (libgomp, cargador
    Vulkan), controlador Vulkan de Mesa para la GPU Intel/AMD y permiso sobre /dev/dri (grupo render). Nunca lanza."""
    out = []

    def add(i, level, msg):
        out.append({"id": i, "level": level, "msg": msg})
    runner = run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=900).returncode)
    mgr = _pkg_manager(which)
    priv = lambda c: _privileged(c, which=which, run=run, euid=euid, interactive=interactive)  # noqa: E731

    def install_pkgs(pk):
        if not mgr:
            return False
        base = {"apt-get": ["apt-get", "install", "-y"], "dnf": ["dnf", "install", "-y"], "yum": ["yum", "install", "-y"],
                "pacman": ["pacman", "-S", "--noconfirm"], "zypper": ["zypper", "--non-interactive", "install"], "apk": ["apk", "add"]}[mgr]
        full = priv(base + list(pk))
        if not full:
            return False
        try:
            if mgr == "apt-get":
                runner(priv(["apt-get", "update", "-qq"]) or [])
            return runner(full) == 0
        except (OSError, subprocess.SubprocessError):
            return False
    _common_checks(add, install_dir, free_bytes, reach)
    # 3 · bibliotecas del sistema
    has = ldconfig or (lambda lib: _ldconfig_has(lib))
    for key, lib, pk in (("libgomp", "libgomp.so.1", {m: v for m, v in _LIB_PACKAGES["libgomp"].items()}),) + \
            ((("libvulkan", "libvulkan.so.1", _LIB_PACKAGES["libvulkan"]),) if backend == "vulkan" else ()):
        if has(lib):
            add(key, "ok", f"{lib} presente")
        elif not fix or not mgr:
            add(key, "warn", f"falta {lib}" + (f": instala {pk.get(mgr)}" if mgr else ""))
        elif install_pkgs([pk[mgr]]):
            add(key, "fixed", f"instalado {pk[mgr]}")
        else:
            add(key, "warn", f"falta {lib}: instala {pk[mgr]} (sudo {mgr} install {pk[mgr]})")
    # 4 · controlador Vulkan de Mesa de la GPU Intel/AMD
    if backend == "vulkan":
        names = " ".join(str(g.get("name", g) if isinstance(g, dict) else g) for g in (info.get("other_gpu") or [])).lower()
        vendor = "intel" if "intel" in names else ("amd" if ("amd" in names or "radeon" in names or "advanced micro" in names) else None)
        if vendor:
            present = any(os.path.isfile(os.path.join(d, _VK_ICD[vendor] + ".json")) for d in icd_dirs)
            if present:
                add("vulkan-driver", "ok", f"controlador Vulkan de {vendor.upper()} presente")
            else:
                pk = _VK_DRIVER_PKGS[vendor].get(mgr) if mgr else None
                if fix and pk and install_pkgs([pk]):
                    add("vulkan-driver", "fixed", f"instalado {pk} (controlador Vulkan)")
                else:
                    add("vulkan-driver", "warn", f"falta el controlador Vulkan de {vendor.upper()}" + (f": instala {pk}" if pk else ""))
    # 5 · permiso sobre la GPU (/dev/dri/renderD*)
    nodes = dri if dri is not None else sorted(str(p) for p in Path("/dev/dri").glob("renderD*"))
    if nodes and backend != "cpu":
        if any(os.access(n, os.R_OK | os.W_OK) for n in nodes):
            add("gpu-acceso", "ok", "permiso sobre la GPU correcto")
        else:
            me = user or os.environ.get("USER") or os.environ.get("LOGNAME") or ""
            gs = groups_of(me) if groups_of else _user_groups(me)
            want = [g for g in ("render", "video") if g not in gs]
            done = False
            if fix and me:
                if want:
                    cmd = priv(["usermod", "-aG", ",".join(want), me])
                    if cmd:
                        try:
                            done = runner(cmd) == 0
                        except (OSError, subprocess.SubprocessError):
                            done = False
                else:
                    done = True     # ya está en los grupos: solo falta una sesión nueva
                if done:
                    uid = os.getuid() if hasattr(os, "getuid") else 0
                    rs = priv(["systemctl", "restart", f"user@{uid}.service"])
                    try:
                        if rs:
                            runner(rs)
                    except (OSError, subprocess.SubprocessError):
                        pass
            if done:
                add("gpu-acceso", "fixed", f"{me} añadido a los grupos {', '.join(want) or 'render, video'} para usar la GPU; se aplica al reiniciar el servicio "
                    "de usuario (o al volver a entrar)")
            else:
                add("gpu-acceso", "warn", f"{me or 'el usuario'} no puede abrir {nodes[0]} y Vulkan no verá la GPU: ejecuta "
                    f"`sudo usermod -aG render,video {me or '$USER'}` y vuelve a entrar")
    return out


def windows_preflight(info, backend, install_dir, free_bytes=None, reach=None, sysdir=None):
    """Requisitos en Windows (0.48.32): red, disco y, con Vulkan, el cargador `vulkan-1.dll` que instala el driver de la GPU. El
    Visual C++ Redistributable lo gestiona `ensure_vcredist`. Devuelve lo mismo que `linux_preflight`. Nunca lanza."""
    out = []

    def add(i, level, msg):
        out.append({"id": i, "level": level, "msg": msg})
    _common_checks(add, install_dir, free_bytes, reach)
    if backend == "vulkan":
        d = sysdir or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        if os.path.isfile(os.path.join(d, "vulkan-1.dll")):
            add("vulkan-driver", "ok", "cargador Vulkan (vulkan-1.dll) presente")
        else:
            add("vulkan-driver", "warn", "falta vulkan-1.dll: instala o actualiza el driver de la GPU (NVIDIA, AMD o Intel)")
    return out


def preflight(info, backend, install_dir, **kw):
    """Mide los requisitos del sistema donde se instala (Linux o Windows) y corrige lo que pueda."""
    if os.name == "nt":
        return windows_preflight(info, backend, install_dir, **{k: v for k, v in kw.items() if k in ("free_bytes", "reach", "sysdir")})
    return linux_preflight(info, backend, install_dir, **kw)


def _user_groups(user):
    try:
        import grp
        return {g.gr_name for g in grp.getgrall() if user in g.gr_mem}
    except (ImportError, KeyError):
        return set()


def verify_bins(bin_dir, need):
    """Comprueba que los ejecutables existen y arrancan; devuelve la build de llama-server o rpc-server."""
    bid = None
    for n in need:
        p = bin_path(bin_dir, n)
        if not p.is_file():
            raise InstallError(f"falta {' o '.join(a + EXE for a in hw.bin_names(n))} en {bin_dir}")
        ok, out = run_check(p)
        if not ok and install_system_libs(out):   # falta una biblioteca del sistema: se instala y se reintenta una vez
            ok, out = run_check(p)
        if not ok:
            if out in (POLICY_HINT, SAC_HINT):
                raise PolicyBlocked(f"{n} no arranca: {out}")
            hint = ""
            if "libvulkan" in out:
                hint = " (instala el driver Vulkan: sudo apt install libvulkan1)"
            elif "libgomp" in out:
                hint = " (instala libgomp1)"
            raise InstallError(f"{n} no arranca: {out[:600]}{hint}")
        bid = bid or hw.build_id(str(p))
    return bid


def install_llama(dest_root, tag, backend, info, progress, need=("llama-server", "rpc-server")):
    """Descarga e instala llama.cpp. progress(pct:int, msg:str). Devuelve {bin_dir, tag, build, verified}."""
    pinned = bool(tag)
    rel = fetch_release(tag)
    tag = rel["tag"]
    target = Path(dest_root) / f"llama-{tag}-{backend}"
    bin_dir = locate_bin(target, need) if target.exists() else None
    verified = None
    if bin_dir:
        progress(100, f"llama.cpp {tag} ya instalado")
    else:
        try:
            assets = pick_assets(rel["assets"], info["os"], info["arch"], backend, info.get("cuda"))
        except InstallError as e:
            if not pinned:
                raise
            raise InstallError(f"{e}. La versión {tag} la fija el orquestador (todos los equipos deben usar la "
                               "misma) y no publicó ese paquete: actualiza DLLM en el orquestador y vuelve a "
                               "ejecutar su asistente para que elija una versión completa; después usa su nuevo "
                               "código de unión en este equipo")
        with tempfile.TemporaryDirectory() as tmp:
            for i, a in enumerate(assets):
                p = Path(tmp) / a["name"]
                verified = download(a["url"], p, a["sha256"],
                                    lambda pct, i=i, a=a: progress(pct, f"descargando {a['name']} ({i + 1}/{len(assets)})"))
                progress(100, f"extrayendo {a['name']}")
                safe_extract(p, target)
        bin_dir = locate_bin(target, need)
        if not bin_dir:
            raise InstallError(f"el paquete descargado no contiene {' y '.join(need)} (ni ggml-rpc-server). "
                               "Ese binario precompilado no incluye RPC: compila desde fuente con "
                               "scripts/build-llamacpp.sh")
    if os.name != "nt":
        for f in bin_dir.iterdir():
            if f.is_file() and not f.suffix:
                f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    link_runtime_libs(target, bin_dir)
    build = verify_bins(bin_dir, need)
    return {"bin_dir": str(bin_dir), "tag": tag, "build": build, "backend": backend, "verified": verified}


# ============================================================ programa y servicio
def running_from_pyz():
    a = Path(sys.argv[0])
    return a.is_file() and zipfile.is_zipfile(a)


def install_program():
    """Copia el .pyz a ~/.dllm para que el servicio no dependa de la carpeta de descarga."""
    if not running_from_pyz():
        return None
    dst = config.home() / "dllm.pyz"
    config.home().mkdir(parents=True, exist_ok=True)
    src = Path(sys.argv[0]).resolve()
    if not (dst.exists() and src == dst.resolve()):
        if dst.exists():
            # el DLLM en marcha lee su dllm.pyz mientras funciona: sustituirlo debajo provoca «bad local file header».
            # Se para antes (servicio y procesos que queden) y se copia de forma atómica.
            stop_service()
            cleanup.kill_all([config.home()])
        tmp = dst.with_name(dst.name + ".tmp")
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    return dst


def installed_version(cfg=None):
    """Versión de la instalación que ya hay en este equipo (o None)."""
    cfg = cfg if cfg is not None else config.load()
    if cfg and cfg.get("version"):
        return cfg["version"]
    pyz = config.home() / "dllm.pyz"
    if pyz.is_file():
        try:
            r = subprocess.run([sys.executable, str(pyz), "--version"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=30, env=dict(os.environ, DLLM_LANG="en"))
            m = re.search(r"dllm (\d+\.\d+\.\d+\S*)", r.stdout + r.stderr)
            if m:
                return m.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def entry_cmd(pyz=None):
    py = sys.executable
    if os.name == "nt":  # pythonw: sin ventana de consola
        pw = Path(py).with_name("pythonw.exe")
        py = str(pw) if pw.exists() else py
    return ([py, str(pyz), "run"] if pyz else [py, "-m", "dllm", "run"]), \
        ({} if pyz else {"PYTHONPATH": str(Path(__file__).resolve().parent.parent)})


def systemd_unit(cmd, env=None):
    envs = "".join(f"Environment={shlex.quote(f'{k}={v}')}\n" for k, v in (env or {}).items())
    return ("[Unit]\nDescription=DLLM (Distributed LLM)\nAfter=network-online.target\nWants=network-online.target\n\n"
            f"[Service]\nExecStart={' '.join(shlex.quote(c) for c in cmd)}\nRestart=always\nRestartSec=3\n"
            f"{envs}NoNewPrivileges=true\nPrivateTmp=true\n\n[Install]\nWantedBy=default.target\n")


def schtasks_create(cmd):
    """Último recurso si PowerShell falla: tarea al iniciar sesión el usuario que instala (con los límites por defecto de
    schtasks, que paran la tarea a las 72 h; por eso se usa `windows_task_ps`)."""
    return ["schtasks", "/Create", "/TN", "DLLM", "/SC", "ONLOGON", "/TR", subprocess.list2cmdline(cmd), "/F"]


def windows_task_ps(cmd, at_startup=False, user=None):
    """Tarea programada de Windows con PowerShell (Register-ScheduledTask). Sin límite de tiempo (schtasks pone 72 h y
    Windows paraba el nodo a los 3 días), también con batería y reiniciándose si falla. `at_startup` (necesita
    administrador): arranca con el equipo como `user`, haya o no alguien con la sesión iniciada y sin guardar
    contraseña (S4U: solo recursos locales, que es lo que usa DLLM). Si no, al iniciar sesión el usuario que instala."""
    q = lambda x: "'" + str(x).replace("'", "''") + "'"
    trig = "New-ScheduledTaskTrigger -AtStartup" if at_startup else "New-ScheduledTaskTrigger -AtLogOn -User $u"
    logon = "S4U" if at_startup else "Interactive"
    # (concatenado, no f-string: es código de PowerShell, no un texto que se traduzca)
    ps = ("$u = " + q(user or "") + "; if (-not $u) { $u = [Security.Principal.WindowsIdentity]::GetCurrent().Name }; "
          "$a = New-ScheduledTaskAction -Execute " + q(cmd[0]) + " -Argument " + q(subprocess.list2cmdline(cmd[1:]))
          + "; $t = " + trig + "; "
          "$p = New-ScheduledTaskPrincipal -UserId $u -LogonType " + logon + " -RunLevel Limited; "
          "$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries "
          "-DontStopIfGoingOnBatteries -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable; "
          "Register-ScheduledTask -TaskName DLLM -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null")
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]


def is_windows_admin():
    """¿Proceso con permisos de administrador en Windows? (False en otros sistemas o si no se puede saber)."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def windows_user():
    """DOMINIO\\usuario de quien instala (para la tarea que arranca con el equipo)."""
    u, d = os.environ.get("USERNAME"), os.environ.get("USERDOMAIN")
    if not d or d.upper() == "WORKGROUP":  # cuenta local (por SSH Windows da WORKGROUP): el nombre del equipo
        d = os.environ.get("COMPUTERNAME")
    return f"{d}\\{u}" if u and d else u


def _run(cmd, dry):
    if dry:
        return True, "(simulado)"
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e:
        return False, str(e)


def install_service(cmd, env=None, dry_run=False):
    """Instala y arranca el servicio de usuario (sin permisos de administrador)."""
    osn = platform.system().lower()
    notes, manual = [], " ".join(shlex.quote(c) for c in cmd)
    if osn == "linux":
        if not shutil.which("systemctl"):
            return {"kind": "none", "ok": False, "path": None, "note": "systemd no disponible", "manual": manual}
        unit = Path.home() / ".config/systemd/user/dllm.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(systemd_unit(cmd, env))
        ok1, o1 = _run(["systemctl", "--user", "daemon-reload"], dry_run)
        _run(["systemctl", "--user", "enable", "dllm.service"], dry_run)
        # restart y no «enable --now»: si ya estaba en marcha (reinstalación o actualización) hay que reiniciarlo
        ok2, o2 = _run(["systemctl", "--user", "restart", "dllm.service"], dry_run)
        if not (ok1 and ok2):
            return {"kind": "systemd", "ok": False, "path": str(unit), "manual": manual,
                    "note": f"no se pudo activar el servicio de usuario ({(o2 or o1)[:160]})"}
        user = os.environ.get("USER") or ""
        okl, _ = _run(["loginctl", "enable-linger", user], dry_run) if user else (False, "")
        if user and not okl and not dry_run:   # 0.48.32: sin permiso de polkit; con sudo (credencial reciente o terminal) se activa igual
            priv = _privileged(["loginctl", "enable-linger", user])
            okl = bool(priv) and _run(priv, dry_run)[0]
        if not okl:
            notes.append("para que arranque sin iniciar sesión: sudo loginctl enable-linger " + user)
        return {"kind": "systemd", "ok": True, "path": str(unit), "manual": manual, "note": "; ".join(notes)}
    if osn == "windows":
        _run(["schtasks", "/End", "/TN", "DLLM"], dry_run)  # si ya estaba en marcha, se para antes de relanzarla
        # con administrador: arranca con el equipo aunque nadie inicie sesión; si no se puede, al iniciar sesión
        ok, out = _run(windows_task_ps(cmd, True, windows_user()), dry_run) if is_windows_admin() else (False, "")
        startup = ok
        if not ok:
            ok, out = _run(windows_task_ps(cmd), dry_run)
            if not ok:  # sin PowerShell utilizable: schtasks (con su límite de 72 h)
                ok, out = _run(schtasks_create(cmd), dry_run)
            if ok:
                notes.append("arranca al iniciar sesión este usuario; para que arranque con el equipo aunque nadie "
                             "inicie sesión, instala como administrador")
        if ok:
            _run(["schtasks", "/Run", "/TN", "DLLM"], dry_run)
        path = "Tarea programada 'DLLM'" + (" (al arrancar el equipo)" if startup else " (al iniciar sesión)")
        return {"kind": "schtasks", "ok": ok, "path": path, "manual": manual,
                "note": "; ".join(notes) if ok else f"schtasks falló: {out[:160]}"}
    return {"kind": "none", "ok": False, "path": None, "note": f"sistema no soportado: {osn}", "manual": manual}


def start_service(dry_run=False):
    """Arranca el servicio de usuario ya instalado. (ok, detalle)"""
    osn = platform.system().lower()
    if osn == "linux":
        return _run(["systemctl", "--user", "start", "dllm.service"], dry_run)
    if osn == "windows":
        return _run(["schtasks", "/Run", "/TN", "DLLM"], dry_run)
    return False, f"sistema no soportado: {osn}"


def stop_service(dry_run=False):
    """Para DLLM hasta el próximo inicio de sesión (o hasta `dllm open`). (ok, detalle)"""
    osn = platform.system().lower()
    if osn == "linux":
        return _run(["systemctl", "--user", "stop", "dllm.service"], dry_run)
    if osn == "windows":
        return _run(["schtasks", "/End", "/TN", "DLLM"], dry_run)
    return False, f"sistema no soportado: {osn}"


SHORTCUT_NAME = "DLLM"


def _shortcut_paths():
    osn = platform.system().lower()
    if osn == "windows":
        app = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Microsoft/Windows/Start Menu/Programs"
        return [Path.home() / "Desktop" / f"{SHORTCUT_NAME}.lnk", app / f"{SHORTCUT_NAME}.lnk"]
    if osn == "linux":
        return [Path.home() / ".local/share/applications/dllm.desktop"]
    return []


def install_shortcuts(pyz, dry_run=False):
    """Acceso directo «DLLM» (escritorio y menú Inicio en Windows; menú de aplicaciones en Linux) que abre el panel
    con `dllm open`: arranca DLLM si está parado y esconde la consola. Devuelve las rutas creadas."""
    osn = platform.system().lower()
    paths, made = _shortcut_paths(), []
    if not paths or dry_run or not pyz:
        return made
    py = sys.executable  # python.exe (con consola): la consola se esconde sola y reaparece si hace falta
    if osn == "windows":
        for p in paths:
            if not p.parent.is_dir():
                continue
            ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);$s.TargetPath=$env:PY;"
                  "$s.Arguments=$env:ARGS;$s.WorkingDirectory=$env:WD;$s.Description='Panel de DLLM';"
                  "$s.WindowStyle=7;$s.Save()")  # 7 = minimizada: ni se ve el parpadeo de la consola
            env = dict(os.environ, LNK=str(p), PY=py, ARGS=f'"{pyz}" open --hide-console', WD=str(Path(pyz).parent))
            ok, _ = (lambda r: (r.returncode == 0, r))(subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env, capture_output=True,
                text=True, timeout=30))
            if ok and p.exists():
                made.append(str(p))
    elif osn == "linux":
        p = paths[0]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Desktop Entry]\nType=Application\nName=DLLM\nComment=Panel de DLLM (Distributed LLM)\n"
                     f"Exec={shlex.quote(py)} {shlex.quote(str(pyz))} open\nTerminal=true\nCategories=Utility;\n")
        made.append(str(p))
    return made


def remove_shortcuts():
    for p in _shortcut_paths():
        try:
            p.unlink()
        except OSError:
            pass


def uninstall_service(dry_run=False):
    osn = platform.system().lower()
    if osn == "linux":
        _run(["systemctl", "--user", "disable", "--now", "dllm.service"], dry_run)
        (Path.home() / ".config/systemd/user/dllm.service").unlink(missing_ok=True)
        _run(["systemctl", "--user", "daemon-reload"], dry_run)
    elif osn == "windows":
        _run(["schtasks", "/End", "/TN", "DLLM"], dry_run)
        _run(["schtasks", "/Delete", "/TN", "DLLM", "/F"], dry_run)


FW_PREFIX = "DLLM"


def firewall_plan(cfg):
    """Lo que hay que abrir: [(nombre, protocolo, puertos, ip_remota)]. Solo lo imprescindible:
    - nodo: API del agente y proxy RPC, aceptando solo al orquestador (o la subred local si no se restringe);
    - orquestador: beacons UDP de los nodos y, si se expone, la API; desde la subred local (o cualquiera con VPN).
    rpc-server nunca se abre: escucha solo en 127.0.0.1."""
    a, o, role = cfg["agent"], cfg["orchestrator"], cfg["role"]
    remote = [ip for ip in (a.get("allow_ip") or []) if ip not in ("127.0.0.1", "::1")]
    lan = "any" if cfg.get("advertise_host") else "LocalSubnet"
    out = []
    if role == "node":
        out.append((f"{FW_PREFIX}-agente", "TCP", f"{a['port']},{a['rpc_port']}", ",".join(remote) or "LocalSubnet"))
    if role in ("orchestrator", "both"):
        out.append((f"{FW_PREFIX}-beacon", "UDP", str(o["beacon_port"]), lan))
        if o["host"] != "127.0.0.1":
            out.append((f"{FW_PREFIX}-API", "TCP", str(o["port"]), lan))
            if o.get("ollama_port", 11434):  # API compatible con Ollama (antes no se abría: no llegaba desde la red)
                out.append((f"{FW_PREFIX}-Ollama", "TCP", str(o.get("ollama_port", 11434)), lan))
    return out


def _fw_programs():
    """Ejecutables de Python que escucharán (el servicio usa pythonw.exe; `dllm run` a mano, python.exe)."""
    py = Path(sys.executable)
    progs = [py.with_name("pythonw.exe"), py.with_name("python.exe"), py]
    seen, out = set(), []
    for p in progs:
        if p.exists() and str(p).lower() not in seen:
            seen.add(str(p).lower())
            out.append(str(p))
    return out


def netsh_rules(cfg, programs=None):
    """Argumentos de netsh (Windows) para cada regla: por programa, puerto e IP remota, en todos los perfiles."""
    programs = programs if programs is not None else _fw_programs()
    rules = []
    for name, proto, ports, remote in firewall_plan(cfg):
        for prog in programs or [None]:
            r = ["netsh", "advfirewall", "firewall", "add", "rule", f"name={name}", "dir=in", "action=allow",
                 f"protocol={proto}", f"localport={ports}", f"remoteip={remote}", "profile=any", "enable=yes"]
            if prog:
                r.append(f"program={prog}")
            rules.append(r)
    return rules


def _ps_quote(s):
    return "'" + s.replace("'", "''") + "'"


WIN_OLD_RULES = (f"{FW_PREFIX}-agente", f"{FW_PREFIX}-beacon", f"{FW_PREFIX}-API", f"{FW_PREFIX}-Ollama",
                 "DLLM agent", "DLLM beacon")


def firewall_script(cfg, programs=None):
    """Script de PowerShell (como administrador) que borra las reglas DLLM anteriores y crea las nuevas: POR PROGRAMA,
    sin fijar puertos (0.37.0), así cambiar un puerto no exige volver a tocar el cortafuegos."""
    from . import firewall
    programs = programs if programs is not None else _fw_programs()
    lines = ["$ErrorActionPreference='Continue'"]
    for name in sorted(set(WIN_OLD_RULES) | {firewall.WIN_RULE}):
        lines.append(f"& netsh advfirewall firewall delete rule {_ps_quote('name=' + name)} | Out-Null")
    for r in firewall.win_rules(cfg, programs):
        lines.append("& netsh " + " ".join(_ps_quote(x) for x in r[1:]) + " | Out-Null")
    return "\n".join(lines)


def _run_elevated_ps(script, timeout=180):
    """Ejecuta un script de PowerShell como administrador (una sola confirmación de UAC). (ok, detalle)"""
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    outer = ("try{$p=Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
             f"-ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{enc}';exit $p.ExitCode}}"
             "catch{[Console]::Error.Write($_.Exception.Message);exit 1223}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", outer],
                           capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return False, str(e)
    if r.returncode == 1223:
        return False, "no se concedió permiso de administrador"
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def firewall_rule_exists(name):
    try:
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                           capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def open_firewall(cfg, dry_run=False, interactive=False):
    """Deja el cortafuegos abierto solo para DLLM, sin comandos a mano (0.37.0). {ok, auto, detail}
    - Windows: reglas por programa (pide permiso de administrador una vez).
    - Linux: instala el ayudante (sudo una vez; con `interactive` puede pedir la contraseña) y sincroniza: abre lo que
      hace falta en ufw/firewalld y nada si no hay cortafuegos activo."""
    from . import firewall
    plan = firewall_plan(cfg)
    if not plan:
        return {"ok": True, "auto": False, "detail": "no hace falta abrir nada"}
    if firewall.disabled():
        return {"ok": True, "auto": False, "detail": "cortafuegos desactivado (DLLM_NO_FIREWALL)"}
    osn = platform.system().lower()
    if dry_run:
        return {"ok": True, "auto": True, "detail": "(simulado)"}
    if osn == "linux":
        if not firewall.helper_installed() or firewall.helper_outdated():
            ok, d = firewall.install_linux_helper(interactive=interactive)
            if not ok:
                return {"ok": False, "auto": False,
                        "detail": f"no se pudo instalar el ayudante de cortafuegos ({d}): ejecuta «dllm firewall setup»"}
        if cfg.get("role") in ("orchestrator", "both"):      # permiso (una vez) para la IP flotante del clúster de alta disponibilidad; sin él solo no se podrá poner
            from . import vip
            if not vip.helper_installed() or vip.helper_outdated():
                vip.install_linux_helper(interactive=interactive)
        r = firewall.sync(cfg, interactive=interactive)
        return {"ok": r["ok"], "auto": True, "detail": r["detail"].replace("\n", " · ")}
    if osn != "windows":
        return {"ok": False, "auto": False, "detail": f"sistema no soportado: {osn}"}
    ok, d = _run_elevated_ps(firewall_script(cfg))
    if not firewall_rule_exists(firewall.WIN_RULE):
        return {"ok": False, "auto": True, "detail": d or "no se creó la regla DLLM"}
    return {"ok": True, "auto": True, "detail": f"{firewall.WIN_RULE}: Python de DLLM, cualquier puerto, desde "
                                                f"{firewall.win_remote(cfg)}"}


def close_firewall(dry_run=False, interactive=False):
    """Quita las reglas de DLLM del cortafuegos al desinstalar (Windows: reglas DLLM; Linux: lo que abrió el
    ayudante, el ayudante y su regla de sudo)."""
    from . import firewall
    if dry_run or firewall.disabled():
        return
    if platform.system().lower() == "linux":
        firewall.remove_linux_helper(interactive=interactive)
        return
    if platform.system().lower() != "windows":
        return
    names = list(WIN_OLD_RULES) + [firewall.WIN_RULE]
    names += cleanup.legacy_firewall_names()  # reglas de la versión anterior
    if any(firewall_rule_exists(n) for n in names):
        _run_elevated_ps("\n".join(f"& netsh advfirewall firewall delete rule {_ps_quote('name=' + n)} | Out-Null"
                                   for n in names))


def uninstall_all(cfg=None, purge=True, models=False, dry_run=False):
    """Desinstala DLLM de este equipo (agente, orquestador o ambos). Devuelve la lista de lo hecho.
    - siempre: para el programa y quita el arranque automático y las reglas del cortafuegos;
    - purge: borra llama.cpp descargado y la configuración (~/.dllm: secreto, ajustes, programa);
    - models: borra también la carpeta de modelos, pero SOLO si es la que creó DLLM (<carpeta de DLLM>/models)."""
    cfg = cfg if cfg is not None else (config.load() or {})
    from . import i18n
    i18n.preload()  # se va a borrar el propio programa: después no podría traducir lo que se muestra
    done = []
    uninstall_service(dry_run)
    if not dry_run:
        remove_shortcuts()
    done += cleanup.remove_legacy_service(dry_run)
    done.append("arranque automático y accesos directos eliminados")
    # cierra TODO lo que quede en marcha (agente, orquestador, llama-server, rpc-server), también de la versión anterior
    llama = config.llama_dir(cfg)
    closed, left = cleanup.kill_all([llama, config.home()] + cleanup.legacy_dirs()[1], dry_run)
    done.append(("procesos cerrados: " + ", ".join(closed)) if closed else "no había procesos en marcha")
    if left:
        done.append("NO se pudieron cerrar: " + ", ".join(left) + " → ciérralos en el Administrador de tareas o reinicia el equipo")
    if platform.system().lower() in ("windows", "linux"):
        close_firewall(dry_run)
        done.append("reglas del cortafuegos eliminadas")
    if not purge:
        return done
    idir = Path(cfg["install_dir"]).resolve() if cfg.get("install_dir") else None
    mdir = Path(cfg["models_dir"]).resolve() if cfg.get("models_dir") else None
    conf_old, llama_old = cleanup.legacy_dirs()
    targets = [config.llama_dir(cfg), config.home()] + llama_old + conf_old
    # copia del código que descarga el instalador de una orden (install.sh / install.ps1): solo si de verdad es una carpeta de DLLM
    src = Path(os.environ.get("DLLM_SRC") or (Path.home() / "dllm-src"))
    if (src / "scripts" / "build_package.py").is_file() and (src / "dllm" / "__init__.py").is_file():
        targets.append(src)
    if models and mdir:
        if idir and mdir == idir / "models":
            targets.append(mdir)
        else:
            done.append(f"modelos conservados en {mdir}: no es una carpeta creada por DLLM, bórrala a mano si quieres")
    elif mdir and cfg.get("role") != "node":
        done.append(f"modelos conservados en {mdir}")
    for t in targets:
        if Path(t).exists():
            if not dry_run:
                cleanup.force_rmtree(t)
            done.append(f"borrado {t}" if dry_run or not Path(t).exists() else
                        f"NO se pudo borrar del todo {t} (algo lo está usando: reinicia el equipo y bórralo a mano)")
    if idir and idir.is_dir() and not dry_run:
        try:
            idir.rmdir()  # solo si ha quedado vacía
            done.append(f"borrado {idir}")
        except OSError:
            pass
    return done


def firewall_hints(cfg):
    """Comandos equivalentes para abrirlo a mano (Windows: los que ejecuta open_firewall)."""
    osn, out = platform.system().lower(), []
    plan = firewall_plan(cfg)
    if osn == "linux" and plan:
        out.append("dllm firewall setup   (instala el ayudante y abre los puertos; pide sudo una vez)")
    elif osn == "windows":
        from . import firewall
        out = [" ".join(f'"{x}"' if " " in x else x for x in r) for r in firewall.win_rules(cfg, _fw_programs())]
    return out


# ============================================================ diagnóstico
def check_local(cfg, timeout=25):
    """Espera a que el programa recién arrancado responda en este equipo. Devuelve (ok, detalle)."""
    import http.client
    from . import orchestrator
    deadline, last = time.time() + timeout, "sin respuesta"
    while time.time() < deadline:
        try:
            if cfg["role"] in ("orchestrator", "both"):
                c = http.client.HTTPConnection("127.0.0.1", cfg["orchestrator"]["port"], timeout=2)
                c.request("GET", "/healthz")
                if c.getresponse().status == 200:
                    return True, f"orquestador activo en el puerto {cfg['orchestrator']['port']}"
            elif not cfg.get("secret"):  # nodo sin emparejar: basta con que responda su emparejamiento
                c = http.client.HTTPConnection("127.0.0.1", cfg["agent"]["port"], timeout=2)
                c.request("GET", "/pair/local")
                if c.getresponse().status == 200:
                    return True, "agente activo, esperando a que un orquestador lo reclame"
            else:
                node = orchestrator.Node("127.0.0.1", cfg["agent"]["port"])
                info = orchestrator.call_agent(cfg["secret"], node, "GET", "/info", timeout=2)
                return True, f"agente activo ({info.get('backend')}, {info.get('cap_bytes', 0) / hw.GiB:.1f} GiB)"
        except Exception as e:
            last = str(e)[:100]
        time.sleep(1)
    return False, last


def doctor(cfg):
    """Lista de {name, ok, detail} con comprobaciones locales."""
    out = []
    add = lambda n, ok, d="": out.append({"name": n, "ok": ok, "detail": d})
    add("Python ≥ 3.9", sys.version_info >= (3, 9), platform.python_version())
    sac = hw.smart_app_control()
    if sac in ("on", "eval"):
        add("Control inteligente de aplicaciones", False,
            ("activado" if sac == "on" else "en evaluación") + ": puede bloquear las DLL sin firmar de llama.cpp")
    if not cfg:
        add("Configuración", False, "no hay config.json: ejecuta `dllm setup`")
        return out
    role = cfg["role"]
    add("Configuración", True, f"rol {role}, nombre {cfg['name']}")
    need = {"orchestrator": ["llama-server"], "node": ["rpc-server"], "both": ["llama-server", "rpc-server"]}[role]
    builds = set()
    for n in need:
        p = bin_path(cfg["bin_dir"], n)
        ok, txt = run_check(p) if p.is_file() else (False, "no existe")
        add(n, ok, txt.splitlines()[0] if txt else "")
        if ok:
            builds.add(hw.build_id(str(p)))
    if len(builds) > 1:
        add("Misma build", False, f"llama-server y rpc-server difieren: {builds}")
    ok, d = check_local(cfg, timeout=2)
    add("Programa en marcha", ok, d if ok else "no responde (¿servicio parado? prueba `dllm run`)")
    return out
