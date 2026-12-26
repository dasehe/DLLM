# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Installation of llama.cpp (official binaries), copy of the program, startup services and diagnostics.

Design notes:
- The binaries are downloaded from the official ggml-org/llama.cpp releases and verified with the
  sha256 published by the GitHub API (if it provides one). They are extracted with an anti path-traversal check.
- All machines must use the SAME build: the orchestrator publishes the tag (bNNNN) in the
  join code and the nodes download exactly that one.
- Windows: the 'win-cpu' zip is downloaded and the backend's one (vulkan/cuda/rocm/sycl) on top of it, in the same folder.
- CUDA (Windows and Linux): the package for the highest CUDA version the driver supports is chosen
  (nvidia-smi) and its runtime (cudart) is added. If it cannot be used, the wizard tries Vulkan and then CPU.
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
    """Windows (Smart App Control, AppLocker/WDAC) prevents running llama.cpp: trying another backend
    is pointless, because all packages ship unsigned DLLs."""


# ============================================================ platform
CUDA_RE = re.compile(r"CUDA\s+(?:UMD\s+|Driver\s+)?Version\s*:\s*([\d.]+)")


def parse_cuda_version(text):
    """CUDA version the driver supports according to `nvidia-smi`. Recent drivers print "CUDA UMD Version: 13.5" (with "KMD
    Version" next to it) instead of "CUDA Version: 12.x": with the old expression CUDA was not recognised and the installer fell back to Vulkan (0.48.42)."""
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
            "other_gpu": _other_gpus(osn), "rocm": _rocm_runtime(osn), "host": platform.node()}


def _rocm_runtime(osn):
    """Linux: is AMD's ROCm runtime installed and known to the system (what llama.cpp's ROCm package loads)?"""
    if osn != "linux":
        return False
    import ctypes.util
    return bool(ctypes.util.find_library("amdhip64"))


# Backends with an official package per system and architecture, from fastest to most compatible
BACKENDS_BY_OS = {
    ("windows", "x64"): ["cuda", "vulkan", "rocm", "sycl", "cpu"],
    ("windows", "arm64"): ["cuda", "vulkan", "cpu"],
    ("linux", "x64"): ["cuda", "vulkan", "rocm", "sycl", "cpu"],
    ("linux", "arm64"): ["cuda", "vulkan", "cpu"],
}
MIN_CUDA = (12, 4)  # the oldest CUDA package llama.cpp publishes
BACKEND_NOTES = {
    "cuda": "NVIDIA, the fastest (needs a driver with CUDA ≥ 12.4)",
    "vulkan": "any GPU (AMD, Intel, NVIDIA) with an up-to-date driver",
    "rocm": "AMD with the ROCm runtime (experimental on Windows; Vulkan usually works as well)",
    "sycl": "Intel Arc with oneAPI installed (experimental)",
    "cpu": "no GPU",
}


def suggest_backends(info):
    """(suggested, [the alternatives that work on this computer, from fastest to most compatible]).
    NVIDIA with a sufficient driver -> CUDA; another GPU (or old NVIDIA) -> Vulkan; no GPU -> CPU.
    Only what can work here is offered: CUDA needs an NVIDIA card with a new enough driver; ROCm an AMD card (and on Linux its runtime installed);
    SYCL an Intel card on Windows (the official Linux package has no rpc-server, so it cannot serve as a node); Vulkan any GPU."""
    cuda_ok = bool(info["nvidia"]) and _ver(info["cuda"]) >= MIN_CUDA
    gpu = bool(info["nvidia"] or info["other_gpu"])
    others = " ".join(str(g) for g in info["other_gpu"]).lower()
    windows = info["os"] == "windows"
    works = {"cpu": True, "vulkan": gpu, "cuda": cuda_ok,
             "rocm": bool(re.search(r"amd|radeon|\bati\b", others)) and (windows or bool(info.get("rocm"))),
             "sycl": "intel" in others and windows}
    opts = [b for b in BACKENDS_BY_OS.get((info["os"], info.get("arch", "x64")), ["cpu"]) if works.get(b)]
    sug = "cuda" if cuda_ok and "cuda" in opts else ("vulkan" if gpu and "vulkan" in opts else "cpu")
    return sug, opts


def backend_warning(backend, info):
    """Warning if there is an NVIDIA GPU but CUDA will not be used (with the reason), or None."""
    if not info.get("nvidia") or backend == "cuda":
        return None
    cuda = info.get("cuda")
    if not cuda:
        why = "nvidia-smi does not report the CUDA version"
    elif _ver(cuda) < MIN_CUDA:
        why = f"the driver only supports CUDA {cuda} and ≥ is needed {MIN_CUDA[0]}.{MIN_CUDA[1]}"
    else:
        why = "another backend was chosen"
    return (f"there is an NVIDIA GPU ({info['nvidia'][0]['name']}) but will be used "
            f"{backend}, not CUDA: {why}. Update the NVIDIA driver (in a "
            "VM, the guest's) and run the wizard again with --backend cuda")


def fallback_backends(backend, info):
    """Retry order if the chosen backend does not start: the chosen one, then Vulkan (if there is a GPU) and CPU."""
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
# Packages a version must have to be considered "complete": this way any node that joins the cluster
# (Windows CPU/Vulkan/CUDA, Linux CPU/Vulkan/CUDA) finds its own of the SAME version as the orchestrator.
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
        raise InstallError(f"could not query llama.cpp releases ({e}). "
                           "Without Internet: use 'existing folder' or DLLM_RELEASE_FILE.")


def _release(data):
    assets = [{"name": a["name"], "url": a["browser_download_url"], "size": a.get("size", 0),
               "sha256": (a.get("digest") or "").replace("sha256:", "") or None} for a in data.get("assets", [])]
    return {"tag": data["tag_name"], "assets": assets}


def missing_core(rel):
    names = [a["name"] for a in rel["assets"]]
    return [p for p in CORE_ASSETS if not any(re.search(p, n) for n in names)]


def choose_release(releases):
    """The most recent bNNNN build with all the usual packages. Drafts and tags that are not
    builds are ignored (e.g. "v1.0.0", which llama.cpp marks as Latest but has no binaries). bNNNN
    builds are accepted even if marked as pre-release: since v1.0.0, llama.cpp publishes them that way."""
    builds = [r for r in releases if RE_BUILD_TAG.fullmatch(r.get("tag_name", "")) and not r.get("draft")]
    builds.sort(key=lambda r: int(r["tag_name"][1:]), reverse=True)
    for r in builds:
        rel = _release(r)
        if not missing_core(rel):
            return rel
    if builds:
        raise InstallError("no recent llama.cpp version publishes all packages (Windows, Linux, Mac); "
                           "try again later or use a folder with llama.cpp already installed")
    raise InstallError("no llama.cpp builds (bNNNN tags) were found in its releases")


def fetch_release(tag=None):
    """Returns {'tag', 'assets': [{name,url,size,sha256}]}. Without a tag: the most recent complete build
    (see choose_release). DLLM_RELEASE_FILE (JSON of a release or list of releases) allows installing without Internet."""
    f = os.environ.get("DLLM_RELEASE_FILE")
    if f:
        data = json.loads(Path(f).read_text())
        if isinstance(data, list):
            if tag:
                hit = next((r for r in data if r.get("tag_name") == tag), None)
                if not hit:
                    raise InstallError(f"the version {tag} of llama.cpp does not exist")
                return _release(hit)
            return choose_release(data)
        return _release(data)
    if tag:
        if not RE_BUILD_TAG.fullmatch(tag):
            raise InstallError(f"'{tag}' is not a llama.cpp build (expected bNNNN)")
        return _release(_gh_json(f"{GH_API}/tags/{tag}"))
    return choose_release(_gh_json(f"{GH_API}?per_page=40"))


def _find(assets, pattern):
    rx = re.compile(pattern)
    return next((a for a in assets if rx.search(a["name"])), None)


def _pick_cuda(assets, osp, arch, cuda):
    """(package, runtime) of the highest CUDA version the driver supports. osp: 'win' or 'ubuntu'."""
    ext = r"\.zip" if osp == "win" else r"\.tar\.gz"
    cands = []
    for a in assets:
        m = re.match(rf"^llama-.*-bin-{osp}-cuda-(?:cu)?([\d.]+)-{arch}{ext}$", a["name"])
        if m and _ver(m.group(1)) <= (_ver(cuda) if cuda else (99,)):
            cands.append((_ver(m.group(1)), m.group(1), a))
    if not cands:
        raise InstallError("no llama.cpp CUDA package is compatible with your driver "
                           f"(CUDA {cuda or '?'}): update the NVIDIA driver or use Vulkan")
    _, ver, pkg = max(cands, key=lambda c: c[0])
    rt = _find(assets, rf"^cudart-.*{osp}-cuda-(?:cu)?{re.escape(ver)}-{arch}{ext}$")
    return pkg, rt


def pick_assets(assets, osn, arch, backend, cuda=None):
    """List of files to download: the first one has the executables, the rest are overlaid."""
    ext = r"\.(?:tar\.gz|zip)$"
    extra = []
    if osn == "linux":
        if backend == "cuda":
            main, rt = _pick_cuda(assets, "ubuntu", arch, cuda)
            extra += [rt] if rt else []
        else:
            mid = {"cpu": "", "vulkan": "vulkan-", "rocm": r"rocm-[\d.]+-", "sycl": "sycl-fp16-"}.get(backend)
            if mid is None:
                raise InstallError(f"there are no prebuilt binaries of '{backend}' "
                                   "for Linux (use cuda/vulkan/rocm/sycl/cpu or build with scripts/build-llamacpp.sh)")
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
                raise InstallError(f"this llama.cpp version does not include the package {name} for Windows")
            extra.append(ov)
    else:
        raise InstallError(f"unsupported system: {osn}")
    if not main:
        names = ", ".join(a["name"] for a in assets[:12])
        raise InstallError("there is no llama.cpp package for "
                           f"{osn}/{arch}/{backend} in this release. Available: {names} …")
    return [main] + extra


def download(url, dest, sha256=None, progress=None):
    """Downloads with a progress bar and sha256 verification. Returns True if the hash was verified."""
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
        raise InstallError(f"download failed ({url}): {e}")
    if sha256:
        if h.hexdigest() != sha256.lower():
            Path(dest).unlink(missing_ok=True)
            raise InstallError("the download's sha256 does not match the published one: file discarded")
        return True
    return False


def safe_extract(archive, dest):
    """Extracts zip/tar.gz rejecting paths outside `dest` and links that escape."""
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    def inside(p):
        p = Path(os.path.realpath(p))
        return p == dest or dest in p.parents

    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                if not inside(dest / m.filename):
                    raise InstallError(f"dangerous path in the archive: {m.filename}")
            z.extractall(dest)
            for m in z.infolist():
                mode = m.external_attr >> 16
                if mode & 0o111 and not m.is_dir():
                    os.chmod(dest / m.filename, 0o755)
        return
    with tarfile.open(archive) as t:
        for m in t.getmembers():
            if not inside(dest / m.name):
                raise InstallError(f"dangerous path in the archive: {m.name}")
            if m.issym() and not inside((dest / m.name).parent / m.linkname):
                raise InstallError(f"dangerous symbolic link: {m.name} -> {m.linkname}")
            if m.islnk() and not inside(dest / m.linkname):
                raise InstallError(f"dangerous hard link: {m.name} -> {m.linkname}")
            if m.isdev() or m.isfifo():
                raise InstallError(f"special entry not allowed: {m.name}")
        try:
            t.extractall(dest, filter="data")
        except TypeError:  # Python < 3.12
            t.extractall(dest)


def locate_bin(root, need=("llama-server", "rpc-server")):
    """Folder (inside root) that contains the required executables."""
    for d, _, files in os.walk(root):
        if all(any(a + EXE in files for a in hw.bin_names(n)) for n in need):
            return Path(d)
    return None


def llama_complete(bin_dir, backend, windows=None):
    """Is this installed llama.cpp whole for `backend`? An interrupted download used to leave the executables without the
    GPU library, and the folder was then taken as installed. Static builds (no ggml-base library) are not judged."""
    files = [f.lower() for f in os.listdir(bin_dir)]
    lib = _BACKEND_LIB.get(backend)
    if not lib or not any(f.startswith(("ggml-base.", "libggml-base.")) for f in files):
        return True
    if not any(f.startswith((f"ggml-{lib}.", f"libggml-{lib}.")) for f in files):
        return False
    windows = os.name == "nt" if windows is None else windows
    return not (windows and backend == "cuda") or any(f.startswith("cudart") for f in files)


def link_runtime_libs(root, bin_dir):
    """Linux: the CUDA runtime (cudart) comes in its own folder next to llama.cpp's and the loader only looks in
    the executables' folder ($ORIGIN): its .so libraries are linked there so that `libggml-cuda.so` finds them."""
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
    """Path of executable `name` in bin_dir, accepting its alternative names (ggml-rpc-server/rpc-server)."""
    paths = [Path(bin_dir or "") / (a + EXE) for a in hw.bin_names(name)]
    return next((p for p in paths if p.is_file()), paths[0])


# NTSTATUS codes with which Windows prevents loading an executable or a DLL
WIN_BLOCKED = {0xC0E90002: "sac", 0xC0000428: "signature", 0xC000007B: "image", 0xC0000135: "dll"}
SAC_HINT = ("Windows blocked it: “Smart App Control” does not allow loading llama.cpp's unsigned DLLs "
            "(error 0xc0e90002). Turn it off in Windows Security → App & browser control "
            "→ Smart App Control settings → Off (it is irreversible on many Windows versions: Windows will not "
            "let you turn it on again unless you reinstall), and install again. See docs/TROUBLESHOOTING.md")


VCREDIST_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")
VCREDIST_CMD = "winget install -e --id Microsoft.VCRedist.2015+.x64"
VCREDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
VCREDIST_HINT = ("a DLL is missing (0xc0000135): it is almost always the “Visual C++ Redistributable 2015-2022 (x64)”, "
                 "which a freshly installed Windows does not include and llama.cpp needs. Install it with `" + VCREDIST_CMD + "` (or from " + VCREDIST_URL +
                 ") and install again; if you already have it, reinstall llama.cpp or your GPU runtime")


def vcredist_missing(sysdir=None):
    """Visual C++ Redistributable (x64) DLLs missing from System32 (Windows only; [] if present or it cannot be known).
    Python from python.org ships its own in its folder, so Python can exist without these in System32 and llama.cpp does not start."""
    if sysdir is None:
        if os.name != "nt":
            return []
        sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    try:
        return [d for d in VCREDIST_DLLS if not os.path.isfile(os.path.join(sysdir, d))]
    except OSError:
        return []


def vcredist_warning(sysdir=None):
    """Warning (in English; whoever shows it translates it) that the Visual C++ Redistributable is missing and the installer is going to install it;
    None if not needed."""
    miss = vcredist_missing(sysdir)
    if not miss:
        return None
    return ("The “Visual C++ Redistributable 2015-2022 (x64)” is missing (" + ", ".join(miss) + "), which llama.cpp needs: the installer will download it from Microsoft (signature "
            "checked) and install it; if it cannot, do it yourself with `" + VCREDIST_CMD + "` (or from " + VCREDIST_URL + ").")


def ensure_vcredist(progress=None, sysdir=None, download=None, run=None, is_admin=None):
    """Installs Microsoft's Visual C++ Redistributable (x64) if missing (0.48.15: llama.cpp does not start without it, 0xc0000135).
    Downloads the official installer, checks it has a valid Microsoft signature and runs it silently (elevated if not
    administrator). Returns a text describing what was done, or None if it was not needed. Raises InstallError if it could not.
    `download`, `run` and `is_admin` are injected in tests."""
    miss = vcredist_missing(sysdir)
    if not miss:
        return None
    say = progress or (lambda pct, msg: None)
    exe = os.path.join(tempfile.mkdtemp(prefix="dllm-vc-"), "vc_redist.x64.exe")
    try:
        say(0, "downloading the Visual C++ Redistributable from Microsoft")
        (download or _download_file)(VCREDIST_URL, exe)
        if not os.path.isfile(exe) or os.path.getsize(exe) < 5 << 20:
            raise InstallError("the Visual C++ Redistributable download is not valid")
        say(60, "checking Microsoft's signature")
        if run is None and os.name == "nt":
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                f"$s = Get-AuthenticodeSignature -LiteralPath '{exe}'; "
                                "if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'O=Microsoft Corporation') { 'OK' }"],
                               capture_output=True, text=True, timeout=120)
            if "OK" not in r.stdout:
                raise InstallError("the downloaded installer does not carry a valid Microsoft signature: it is not run")
        say(70, "installing the Visual C++ Redistributable")
        admin = is_admin() if is_admin else is_windows_admin()
        cmd = [exe, "/install", "/quiet", "/norestart"]
        if not admin:  # asks for elevation (the Windows prompt appears)
            cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                   f"$p = Start-Process -FilePath '{exe}' -ArgumentList '/install','/quiet','/norestart' -Verb RunAs -Wait -PassThru; exit $p.ExitCode"]
        code = (run or (lambda c: subprocess.run(c, timeout=900).returncode))(cmd)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise InstallError(f"could not install the Visual C++ Redistributable ({e}); install it with `{VCREDIST_CMD}` or from {VCREDIST_URL}")
    finally:
        shutil.rmtree(os.path.dirname(exe), ignore_errors=True)
    if code not in (0, 1638, 3010):   # 1638: a newer version is already installed; 3010: done, asks for a restart
        raise InstallError(f"the Visual C++ Redistributable installer finished with code {code}; install it with `{VCREDIST_CMD}`")
    still = vcredist_missing(sysdir)
    if still:
        raise InstallError("after installing the Visual C++ Redistributable these are still missing: " + ", ".join(still)
                           + (" (restart Windows and try again)" if code == 3010 else ""))
    return "Visual C++ Redistributable installed" + (" (Windows asks for a restart)" if code == 3010 else "")


def _download_file(url, dest):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "dllm-installer"})
    with util.urlopen_roots(req, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def smart_app_control(read=None):
    """State of Windows 11 "Smart App Control": "on", "evaluation" (the machine is being evaluated and it may
    turn on by itself), "off", or None if it is not Windows or it cannot be known. It is why Windows blocks llama.cpp's unsigned
    DLLs. `read` (for tests): function that returns the registry value."""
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


_SAC_TAIL = ("Windows will block llama.cpp, which is not signed, and DLLM will not be able to start its engine. To use "
             "this computer with DLLM you have to turn it off in Windows Security → App & browser control → Smart "
             "App Control settings → Off. CAUTION: it is irreversible on many Windows versions: Windows will not let you turn it on again unless you "
             "reinstall the system (Defender and SmartScreen stay on). If you do not want to turn it off, use another computer or Linux.")
SAC_WARNING = "This computer has Smart App Control turned on:  " + _SAC_TAIL
SAC_WARNING_EVAL = ("This computer has Smart App Control in evaluation mode, "
                    "which can already block unsigned programs:  " + _SAC_TAIL)
SAC_SETTINGS = "windowsdefender://smartapp/"       # the Smart App Control page of Windows Security itself


def open_sac_settings(start=None):
    """Opens the Windows Security page where the USER can turn Smart App Control off. DLLM never changes that setting itself. False if it could not be opened."""
    start = start or getattr(os, "startfile", None)
    if not start:
        return False
    try:
        start(SAC_SETTINGS)
        return True
    except OSError:
        return False


def sac_warning(read=None):
    """Warning (in English; whoever shows it translates it) before installing if Smart App Control is on or in
    evaluation; None if not needed."""
    st = smart_app_control(read)
    return SAC_WARNING if st == "on" else SAC_WARNING_EVAL if st == "evaluation" else None


# Win32 errors (OSError.winerror) when launching an executable that an application control policy blocks
WIN_POLICY_ERRORS = (4551, 1260)  # 4551: "An Application Control policy blocked this file"
POLICY_HINT = "A Windows Application Control policy has blocked llama.cpp. " + SAC_HINT


def explain_exit(code):
    """Text for a Windows exit code that indicates a load block, or None."""
    kind = WIN_BLOCKED.get((code or 0) & 0xFFFFFFFF)
    if kind == "sac":
        return SAC_HINT
    if kind == "signature":
        return "Windows requires a signature the executable does not have (0xc0000428): check the application control policy"
    if kind == "image":
        return "executable or DLL of another architecture or damaged (0xc000007b): reinstall llama.cpp"
    if kind == "dll":
        return VCREDIST_HINT
    return None


def run_check(binary):
    """(ok, text) of running the binary: detects missing libraries, Windows blocks, etc.
    llama-server answers --version; rpc-server does not support it, so --help is requested (it still loads
    all the backends, which is what can fail, prints the usage and exits with 0)."""
    rpc = hw.is_rpc_server(binary)
    try:
        r = subprocess.run([str(binary), "--help" if rpc else "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired:
        msg = "did not respond to --version in 60 s"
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
_CUDA_HINT = ("install the CUDA 12 runtime (e.g. \"sudo apt install nvidia-cuda-toolkit\" "
              "or the cuda-libraries-12-x package from NVIDIA's repository) and try again")


def gpu_backend_problem(bin_dir, backend):
    """Reason (text) why the llama.cpp in `bin_dir` with `backend` does not see the GPU. On Linux the backends are
    libraries that llama.cpp loads at startup and, if one lacks a dependency, it skips it silently: here
    `ldd` is asked what is missing."""
    lib = _BACKEND_LIB.get(backend, backend)
    files = sorted(Path(bin_dir).glob(f"*ggml-{lib}*")) if bin_dir else []
    if not files:
        return f"the llama.cpp package does not include the {backend} backend"
    if os.name != "nt" and shutil.which("ldd"):
        missing = []
        for f in files:
            try:
                out = subprocess.run(["ldd", str(f)], capture_output=True, text=True, timeout=20).stdout
            except (OSError, subprocess.TimeoutExpired):
                continue
            missing += [m for m in re.findall(r"^\s*(\S+)\s+=>\s+not found", out, re.M) if m not in missing]
        if missing:
            hint = _CUDA_HINT if backend == "cuda" else "install the driver or runtime for that technology"
            return f"llama.cpp with {backend} does not see the GPU: missing libraries ({', '.join(missing[:6])}); {hint}"
    if backend == "cuda":
        return "llama.cpp with cuda does not detect the GPU: check the NVIDIA driver (nvidia-smi) and the CUDA 12 runtime"
    return f"llama.cpp with {backend} does not detect the GPU: check the driver"


# System libraries llama.cpp needs on Linux and the package that provides them per package manager (0.48.28: a minimal
# Ubuntu Server has no libgomp1 and rpc-server did not start; now the installer installs it)
_LIB_PACKAGES = {
    "libgomp": {"apt-get": "libgomp1", "dnf": "libgomp", "yum": "libgomp", "pacman": "gcc-libs", "zypper": "libgomp1", "apk": "libgomp"},
    "libvulkan": {"apt-get": "libvulkan1", "dnf": "vulkan-loader", "yum": "vulkan-loader", "pacman": "vulkan-icd-loader",
                  "zypper": "libvulkan1", "apk": "vulkan-loader"},
}


def install_system_libs(out, which=shutil.which, run=None, euid=None, interactive=None):
    """If `out` (the output of an executable that does not start) says libgomp or libvulkan is missing, tries to install it with the system
    package manager: as root, with passwordless `sudo` or with normal `sudo` if there is a terminal. Returns the text of what was done or
    None if it could not or was not needed. Never raises."""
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
                return None          # no password or terminal: it cannot be asked for; the message explains what to install
            cmd = ["sudo"] + cmd
        if mgr == "apt-get":
            runner((["sudo"] if not root else []) + ["apt-get", "update", "-qq"])
        return f"installed {', '.join(pk)}" if runner(cmd) == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _pkg_manager(which=shutil.which):
    return next((m for m in ("apt-get", "dnf", "yum", "pacman", "zypper", "apk") if which(m)), None)


def _privileged(cmd, which=shutil.which, run=None, euid=None, interactive=None):
    """`cmd` with the necessary privileges: as is if we are root, with `sudo` if it can be used (passwordless or with a terminal);
    None if there is no way to elevate."""
    if (os.geteuid() if hasattr(os, "geteuid") else 0) == 0 if euid is None else euid == 0:
        return list(cmd)
    if not which("sudo"):
        return None
    runner = run or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=60).returncode)
    tty = sys.stdin.isatty() if interactive is None else interactive
    if runner(["sudo", "-n", "true"]) != 0 and not tty:
        return None
    return ["sudo"] + list(cmd)


_VK_DRIVER_PKGS = {  # Mesa Vulkan drivers (Intel / AMD) per package manager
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
        return True      # cannot be checked: no alarm is raised
    return lib in (out or "")


def _common_checks(add, install_dir, free_bytes=None, reach=None):
    """Network to GitHub and disk space: the same on Linux and Windows."""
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
    add("network", "error" if bad else "ok", f"no access to {', '.join(bad)} (network, proxy or firewall): needed to download llama.cpp" if bad
        else "GitHub access OK")
    try:
        free = free_bytes if free_bytes is not None else shutil.disk_usage(install_dir if os.path.isdir(install_dir) else os.path.dirname(install_dir) or "/").free
        need = 3 << 30
        add("disk", "error" if free < need else "ok", f"{free / (1 << 30):.1f} GiB free in {install_dir} and llama.cpp needs about 3" if free < need
            else f"{free / (1 << 30):.0f} GiB free")
    except OSError:
        pass


def linux_preflight(info, backend, install_dir, fix=True, which=shutil.which, run=None, euid=None, interactive=None,
                    user=None, free_bytes=None, reach=None, ldconfig=None, dri=None, icd_dirs=("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d"),
                    groups_of=None):
    """Checks whether this Linux meets what DLLM needs and, with `fix`, installs or fixes what it can (0.48.29). Returns a list of
    {"id", "level": ok|fixed|warn|error, "msg"}. Covers: network to GitHub, disk space, system libraries (libgomp, Vulkan
    loader), Mesa Vulkan driver for the Intel/AMD GPU and permission on /dev/dri (render group). Never raises."""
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
    # 3 · system libraries
    has = ldconfig or (lambda lib: _ldconfig_has(lib))
    for key, lib, pk in (("libgomp", "libgomp.so.1", {m: v for m, v in _LIB_PACKAGES["libgomp"].items()}),) + \
            ((("libvulkan", "libvulkan.so.1", _LIB_PACKAGES["libvulkan"]),) if backend == "vulkan" else ()):
        if has(lib):
            add(key, "ok", f"{lib} presente")
        elif not fix or not mgr:
            add(key, "warn", f"{lib} is missing" + (f": install {pk.get(mgr)}" if mgr else ""))
        elif install_pkgs([pk[mgr]]):
            add(key, "fixed", f"installed {pk[mgr]}")
        else:
            add(key, "warn", f"{lib}: install {pk[mgr]} (sudo {mgr} install {pk[mgr]}) is missing")
    # 4 · Mesa Vulkan driver for the Intel/AMD GPU
    if backend == "vulkan":
        names = " ".join(str(g.get("name", g) if isinstance(g, dict) else g) for g in (info.get("other_gpu") or [])).lower()
        vendor = "intel" if "intel" in names else ("amd" if ("amd" in names or "radeon" in names or "advanced micro" in names) else None)
        if vendor:
            present = any(os.path.isfile(os.path.join(d, _VK_ICD[vendor] + ".json")) for d in icd_dirs)
            if present:
                add("vulkan-driver", "ok", f"Vulkan driver for {vendor.upper()} presente")
            else:
                pk = _VK_DRIVER_PKGS[vendor].get(mgr) if mgr else None
                if fix and pk and install_pkgs([pk]):
                    add("vulkan-driver", "fixed", f"installed {pk} (Vulkan driver)")
                else:
                    add("vulkan-driver", "warn", f"the Vulkan driver is missing for {vendor.upper()}" + (f": install {pk}" if pk else ""))
    # 5 · permission on the GPU (/dev/dri/renderD*)
    nodes = dri if dri is not None else sorted(str(p) for p in Path("/dev/dri").glob("renderD*"))
    if nodes and backend != "cpu":
        if any(os.access(n, os.R_OK | os.W_OK) for n in nodes):
            add("gpu-access", "ok", "GPU permission is correct")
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
                    done = True     # already in the groups: only a new session is needed
                if done:
                    uid = os.getuid() if hasattr(os, "getuid") else 0
                    rs = priv(["systemctl", "restart", f"user@{uid}.service"])
                    try:
                        if rs:
                            runner(rs)
                    except (OSError, subprocess.SubprocessError):
                        pass
            if done:
                add("gpu-access", "fixed", f"{me} added to the groups {', '.join(want) or 'render, video'} to use the GPU; it "
                    "applies when the user service restarts (or on the next login)")
            else:
                add("gpu-access", "warn", f"{me or 'the user'} cannot open {nodes[0]} and Vulkan will not see the "
                    f"GPU: run `sudo usermod -aG render,video {me or '$USER'}` and log in again")
    return out


def windows_preflight(info, backend, install_dir, free_bytes=None, reach=None, sysdir=None):
    """Windows requirements (0.48.32): network, disk and, with Vulkan, the `vulkan-1.dll` loader installed by the GPU driver. The
    Visual C++ Redistributable is handled by `ensure_vcredist`. Returns the same as `linux_preflight`. Never raises."""
    out = []

    def add(i, level, msg):
        out.append({"id": i, "level": level, "msg": msg})
    _common_checks(add, install_dir, free_bytes, reach)
    if backend == "vulkan":
        d = sysdir or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        if os.path.isfile(os.path.join(d, "vulkan-1.dll")):
            add("vulkan-driver", "ok", "Vulkan loader (vulkan-1.dll) present")
        else:
            add("vulkan-driver", "warn", "vulkan-1.dll is missing: install or update the GPU driver (NVIDIA, AMD or Intel)")
    return out


def preflight(info, backend, install_dir, **kw):
    """Checks the requirements of the system where it is installed (Linux or Windows) and fixes what it can."""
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
    """Checks that the executables exist and start; returns the llama-server or rpc-server build."""
    bid = None
    for n in need:
        p = bin_path(bin_dir, n)
        if not p.is_file():
            raise InstallError(f"{' or '.join(a + EXE for a in hw.bin_names(n))} in {bin_dir} is missing")
        ok, out = run_check(p)
        if not ok and install_system_libs(out):   # a system library is missing: it is installed and retried once
            ok, out = run_check(p)
        if not ok:
            if out in (POLICY_HINT, SAC_HINT):
                raise PolicyBlocked(f"{n} does not start: {out}")
            hint = ""
            if "libvulkan" in out:
                hint = " (install the Vulkan driver: sudo apt install libvulkan1)"
            elif "libgomp" in out:
                hint = " (install libgomp1)"
            raise InstallError(f"{n} does not start: {out[:600]}{hint}")
        bid = bid or hw.build_id(str(p))
    return bid


def remove_fan_helper(dry_run=False, files=("/etc/sudoers.d/dllm-fan", "/usr/local/libexec/dllm-fan")):
    """The root helper 0.49.x installed to move fans (the Cooling section, now removed)."""
    found = [f for f in files if os.path.exists(f)]
    if not found or dry_run:
        return []
    from .firewall import _sudo
    ok, out = _sudo(["rm", "-f", *found], sys.stdin is not None and sys.stdin.isatty())
    return ["fan helper removed"] if ok else [f"fan helper NOT removed ({out}): run `sudo rm -f {' '.join(found)}`"]


def install_llama(dest_root, tag, backend, info, progress, need=("llama-server", "rpc-server")):
    """Downloads and installs llama.cpp. progress(pct:int, msg:str). Returns {bin_dir, tag, build, verified}."""
    pinned = bool(tag)
    rel = fetch_release(tag)
    tag = rel["tag"]
    target = Path(dest_root) / f"llama-{tag}-{backend}"
    bin_dir = None
    others = [d for d in Path(dest_root).glob(target.name + "-*") if d.is_dir()]     # a repaired copy (see below)
    for d in [target] + sorted(others, reverse=True):
        found = locate_bin(d, need) if d.exists() else None
        if found and llama_complete(found, backend):      # a half installed one is downloaded again
            target, bin_dir = d, found
            break
    verified = None
    if bin_dir:
        progress(100, f"llama.cpp {tag} already installed")
    else:
        try:
            assets = pick_assets(rel["assets"], info["os"], info["arch"], backend, info.get("cuda"))
        except InstallError as e:
            if not pinned:
                raise
            raise InstallError(f"{e}. The version {tag} is set by the orchestrator (all computers "
                               "must use the same) and that package was not published: update "
                               "DLLM on the orchestrator and run its wizard again so it "
                               "picks a complete version; then use its new join code on this computer")
        staging = target.with_name(target.name + ".partial")     # the final folder only appears once it is whole
        shutil.rmtree(staging, ignore_errors=True)
        with tempfile.TemporaryDirectory() as tmp:
            for i, a in enumerate(assets):
                p = Path(tmp) / a["name"]
                verified = download(a["url"], p, a["sha256"],
                                    lambda pct, i=i, a=a: progress(pct, f"downloading {a['name']} ({i + 1}/{len(assets)})"))
                progress(100, f"extracting {a['name']}")
                safe_extract(p, staging)
        bin_dir = locate_bin(staging, need)
        if not bin_dir:
            raise InstallError(f"the downloaded package does not contain {' y '.join(need)} "
                               "(nor ggml-rpc-server). That prebuilt binary does not "
                               "include RPC: build from source with scripts/build-llamacpp.sh")
        if target.exists():
            try:
                shutil.rmtree(target)
            except OSError:       # Windows keeps a loaded DLL locked: the new copy goes to a folder next to it
                target = target.with_name(f"{target.name}-{int(time.time())}")
        staging.rename(target)
        bin_dir = locate_bin(target, need)
    if os.name != "nt":
        for f in bin_dir.iterdir():
            if f.is_file() and not f.suffix:
                f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    link_runtime_libs(target, bin_dir)
    build = verify_bins(bin_dir, need)
    return {"bin_dir": str(bin_dir), "tag": tag, "build": build, "backend": backend, "verified": verified}


# ============================================================ program and service
def running_from_pyz():
    a = Path(sys.argv[0])
    return a.is_file() and zipfile.is_zipfile(a)


def install_program():
    """Copies the .pyz to ~/.dllm so the service does not depend on the download folder."""
    if not running_from_pyz():
        return None
    dst = config.home() / "dllm.pyz"
    config.home().mkdir(parents=True, exist_ok=True)
    src = Path(sys.argv[0]).resolve()
    if not (dst.exists() and src == dst.resolve()):
        if dst.exists():
            # the running DLLM reads its dllm.pyz while it works: replacing it underneath causes "bad local file header".
            # It is stopped first (service and any leftover processes) and copied atomically.
            stop_service()
            cleanup.kill_all([config.home()])
        tmp = dst.with_name(dst.name + ".tmp")
        shutil.copy2(src, tmp)
        try:   # data on disk before the rename: a power cut must never leave an empty dllm.pyz
            from . import selfupdate
            selfupdate.fsync_file(tmp)
            os.replace(tmp, dst)
            selfupdate.fsync_dir(dst.parent)
        except OSError:
            os.replace(tmp, dst)
    return dst


def installed_version(cfg=None):
    """Version of the installation already on this machine (or None)."""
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
    if os.name == "nt":  # pythonw: no console window
        pw = Path(py).with_name("pythonw.exe")
        py = str(pw) if pw.exists() else py
    return ([py, str(pyz), "run"] if pyz else [py, "-m", "dllm", "run"]), \
        ({} if pyz else {"PYTHONPATH": str(Path(__file__).resolve().parent.parent)})


SYSTEM_UNIT = Path("/etc/systemd/system/dllm.service")


def _is_root():
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _user_unit():
    return Path.home() / ".config/systemd/user/dllm.service"


def _current_user():
    import getpass
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER") or os.environ.get("LOGNAME") or ""


def systemd_scope():
    """Where the Linux service lives: ("system", ["systemctl"], unit) normally (installed as root, or by an administrator with sudo),
    ("user", ["systemctl", "--user"], unit) only for an older install (or when no administrator rights were available)."""
    if not SYSTEM_UNIT.exists() and _user_unit().exists() and not _is_root():
        return "user", ["systemctl", "--user"], _user_unit()
    return "system", ["systemctl"], SYSTEM_UNIT


def _user_bus_env():
    """`su`/`sudo -u` shells lack XDG_RUNTIME_DIR: point `systemctl --user` to the user's runtime directory when it exists."""
    if _is_root() or os.environ.get("XDG_RUNTIME_DIR") or not hasattr(os, "getuid"):
        return
    d = f"/run/user/{os.getuid()}"
    if os.path.isdir(d):
        os.environ["XDG_RUNTIME_DIR"] = d
        os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={d}/bus")


def _sysctl(*args, dry_run=False):
    """Runs `systemctl <args>` for the service in its scope, elevating with sudo for the system service. (ok, output)"""
    scope, sc, _unit = systemd_scope()
    if scope == "user":
        _user_bus_env()
        return _run(sc + list(args), dry_run)
    cmd = _privileged(sc + list(args))
    if cmd is None:
        return False, "administrator rights are needed: run `sudo systemctl " + " ".join(args) + " dllm.service`"
    return _run(cmd, dry_run)


def systemd_unit(cmd, env=None, system=False, user=None):
    envs = "".join(f"Environment={shlex.quote(f'{k}={v}')}\n" for k, v in (env or {}).items())
    return ("[Unit]\nDescription=DLLM (Distributed LLM)\nAfter=network-online.target\nWants=network-online.target\n\n"
            f"[Service]\nExecStart={' '.join(shlex.quote(c) for c in cmd)}\nRestart=always\nRestartSec=3\n"
            f"{'User=' + user + chr(10) if user else ''}"
            f"{envs}{'NoNewPrivileges=true' + chr(10) if system and not user else ''}PrivateTmp=true\n\n[Install]\nWantedBy={'multi-user.target' if system else 'default.target'}\n")


def schtasks_create(cmd):
    """Last resort if PowerShell fails: task at logon of the installing user (with schtasks' default limits,
    which stop the task after 72 h; that is why `windows_task_ps` is used)."""
    return ["schtasks", "/Create", "/TN", "DLLM", "/SC", "ONLOGON", "/TR", subprocess.list2cmdline(cmd), "/F"]


def windows_task_ps(cmd, at_startup=False, user=None):
    """Windows scheduled task with PowerShell (Register-ScheduledTask). No time limit (schtasks sets 72 h and
    Windows stopped the node after 3 days), also on battery and restarting if it fails. `at_startup` (needs
    administrator): starts with the machine as `user`, whether or not someone is logged on and without storing a
    password (S4U: local resources only, which is what DLLM uses). Otherwise, at logon of the installing user."""
    q = lambda x: "'" + str(x).replace("'", "''") + "'"
    trig = "New-ScheduledTaskTrigger -AtStartup" if at_startup else "New-ScheduledTaskTrigger -AtLogOn -User $u"
    logon = "S4U" if at_startup else "Interactive"
    # (concatenated, not an f-string: it is PowerShell code, not a text to translate)
    ps = ("$u = " + q(user or "") + "; if (-not $u) { $u = [Security.Principal.WindowsIdentity]::GetCurrent().Name }; "
          "$a = New-ScheduledTaskAction -Execute " + q(cmd[0]) + " -Argument " + q(subprocess.list2cmdline(cmd[1:]))
          + "; $t = " + trig + "; "
          # the LocalSystem account (a service installed as SYSTEM, e.g. over a remote agent) cannot use S4U: it is a service account
          "$p = if ($u -match '(^|\\\\)SYSTEM$') { New-ScheduledTaskPrincipal -UserId $u -LogonType ServiceAccount -RunLevel Limited } "
          "else { New-ScheduledTaskPrincipal -UserId $u -LogonType " + logon + " -RunLevel Limited }; "
          "$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries "
          "-DontStopIfGoingOnBatteries -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable; "
          "Register-ScheduledTask -TaskName DLLM -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null")
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]


def is_windows_admin():
    """Is the process running with administrator rights on Windows? (False on other systems or if it cannot be known)."""
    try:
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin():
            return True
    except Exception:
        return False
    # the LocalSystem account (USERNAME is «MACHINE$») is above administrator but IsUserAnAdmin does not always say so
    return os.name == "nt" and os.environ.get("USERNAME", "").endswith("$")


def windows_user():
    """DOMAIN\\user of whoever installs (for the task that starts with the machine)."""
    u, d = os.environ.get("USERNAME"), os.environ.get("USERDOMAIN")
    if u and u.endswith("$"):          # LocalSystem (its USERNAME is «MACHINE$»): the task runs as the service account
        return "NT AUTHORITY\\SYSTEM"
    if not d or d.upper() == "WORKGROUP":  # local account (over SSH Windows gives WORKGROUP): the machine name
        d = os.environ.get("COMPUTERNAME")
    return f"{d}\\{u}" if u and d else u


def _run(cmd, dry):
    if dry:
        return True, "(simulated)"
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e:
        return False, str(e)


def install_service(cmd, env=None, dry_run=False):
    """Installs and starts the service: a user service without administrator rights, or a system service when running as root."""
    osn = platform.system().lower()
    notes, manual = [], " ".join(shlex.quote(c) for c in cmd)
    if osn == "linux":
        if not shutil.which("systemctl"):
            return {"kind": "none", "ok": False, "path": None, "note": "systemd not available", "manual": manual}
        # always a SYSTEM service (starts with the computer, nobody has to log in), whether installed as root or by an administrator
        # with sudo; it runs as the user who installs (as root when root installs)
        user = None if _is_root() else _current_user()
        text = systemd_unit(cmd, env, system=True, user=user)
        put = None
        if not dry_run:
            import tempfile
            with tempfile.NamedTemporaryFile("w", suffix=".service", delete=False) as t:
                t.write(text)
            put = _privileged(["install", "-m", "0644", "-o", "root", "-g", "root", t.name, str(SYSTEM_UNIT)])
        if dry_run or put is not None:
            ok0 = dry_run or _run(put, dry_run)[0]
            if not dry_run:
                os.unlink(t.name)
            if ok0:
                _stop_user_service(dry_run)           # an older install: its user service would fight for the port
                ok1 = _sysctl("daemon-reload", dry_run=dry_run)[0]
                _sysctl("enable", "dllm.service", dry_run=dry_run)
                ok2, o2 = _sysctl("restart", "dllm.service", dry_run=dry_run)     # restart: it may already be running (update)
                note = "installed as a system service" + (f" (runs as {user})" if user else " (runs as root)")
                if ok1 and ok2:
                    return {"kind": "systemd", "ok": True, "path": str(SYSTEM_UNIT), "manual": manual, "boot": True, "note": note}
                return {"kind": "systemd", "ok": False, "path": str(SYSTEM_UNIT), "manual": manual,
                        "note": f"the system service could not be started ({o2[:160]})"}
        elif not dry_run:
            os.unlink(t.name)
        # no administrator rights: a user service (it starts with the computer only with `loginctl enable-linger`)
        notes.append("no administrator rights (sudo): installed as a user service; run the installer as root or with sudo to install a system service")
        _user_bus_env()
        unit = _user_unit()
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(systemd_unit(cmd, env))
        ok1, o1 = _run(["systemctl", "--user", "daemon-reload"], dry_run)
        _run(["systemctl", "--user", "enable", "dllm.service"], dry_run)
        ok2, o2 = _run(["systemctl", "--user", "restart", "dllm.service"], dry_run)
        if not (ok1 and ok2):
            return {"kind": "systemd", "ok": False, "path": str(unit), "manual": manual,
                    "note": f"the user service could not be enabled ({(o2 or o1)[:160]})"}
        okl, _ = _run(["loginctl", "enable-linger", user or ""], dry_run) if user else (False, "")
        if not okl:
            notes.append("it will only start when you log in; to start with the computer: sudo loginctl enable-linger " + (user or ""))
        return {"kind": "systemd", "ok": True, "path": str(unit), "manual": manual, "boot": bool(okl), "note": "; ".join(notes)}
    if osn == "windows":
        _run(["schtasks", "/End", "/TN", "DLLM"], dry_run)  # if it was already running, it is stopped before relaunching it
        # starts with the machine even if nobody logs in (needs administrator: if the installer is not elevated, Windows asks once);
        # if that is not possible, at logon
        startup_ps = windows_task_ps(cmd, True, windows_user())
        refused = False
        if is_windows_admin() or dry_run:
            ok, out = _run(startup_ps, dry_run)
        else:
            ok, out = _run_elevated_ps(startup_ps[-1])
            refused = not ok and "not granted" in out
        startup = ok
        if not ok:
            ok, out = _run(windows_task_ps(cmd), dry_run)
            if not ok:  # no usable PowerShell: schtasks (with its 72 h limit)
                ok, out = _run(schtasks_create(cmd), dry_run)
            if ok:
                notes.append(("administrator permission was refused: DLLM will only start when this user logs on" if refused else
                              "DLLM will only start when this user logs on (it could not be set to start with the computer)")
                             + "; to start with the computer, accept the administrator prompt: run `dllm autostart on` or the installer again")
        if ok:
            _run(["schtasks", "/Run", "/TN", "DLLM"], dry_run)
        path = "Scheduled task 'DLLM'" + (" (at computer startup)" if startup else " (at logon)")
        return {"kind": "schtasks", "ok": ok, "path": path, "manual": manual, "boot": bool(ok and startup),
                "note": "; ".join(notes) if ok else f"schtasks failed: {out[:160]}"}
    return {"kind": "none", "ok": False, "path": None, "note": f"unsupported system: {osn}", "manual": manual}


def autostart_status():
    """How DLLM starts on this computer: {installed, enabled, boot, kind}. `boot` = it starts with the computer, nobody has to log in."""
    osn = platform.system().lower()
    if osn == "linux":
        scope, sc, unit = systemd_scope()
        if not unit.exists():
            return {"installed": False, "enabled": False, "boot": False, "kind": "none"}
        ok, out = _run(sc + ["is-enabled", "dllm.service"], False)
        enabled = ok and out.strip().startswith("enabled")
        boot = enabled and (scope == "system" or os.path.exists(f"/var/lib/systemd/linger/{_current_user()}"))
        return {"installed": True, "enabled": bool(enabled), "boot": bool(boot), "kind": f"systemd-{scope}"}
    if osn == "windows":
        ps = ("$t = Get-ScheduledTask -TaskName DLLM -ErrorAction SilentlyContinue; if (-not $t) { 'none' } else { "
              "$b = ($t.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' }) -ne $null; "
              "($t.Settings.Enabled.ToString()) + ' ' + $b }")
        ok, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], False)
        out = (out or "").strip()
        if not ok or out.startswith("none") or not out:
            return {"installed": False, "enabled": False, "boot": False, "kind": "none"}
        enabled = out.lower().startswith("true")
        trig = out.lower().endswith("true")           # the task has a startup trigger (not only a logon one)
        return {"installed": True, "enabled": enabled, "boot": enabled and trig, "boot_task": trig, "kind": "task"}
    return {"installed": False, "enabled": False, "boot": False, "kind": "none"}


def set_autostart(enabled, pyz=None, dry_run=False):
    """Turns the start with the computer on or off WITHOUT touching the rest of the configuration. (ok, detail, status)
    On: enables the service (or installs it if it is missing, asking for administrator permission when needed)."""
    osn = platform.system().lower()
    st = autostart_status()
    ok, detail = False, ""
    if osn == "linux":
        if st["installed"]:
            ok, detail = _sysctl("enable" if enabled else "disable", "dllm.service", dry_run=dry_run)
            if ok and st["kind"] == "systemd-user" and enabled:
                okl, _ = _run(["loginctl", "enable-linger", _current_user()], dry_run)
                detail = "" if okl else "it will only start when you log in; to start with the computer: sudo loginctl enable-linger " + _current_user()
        elif enabled:
            cmd, env = entry_cmd(pyz)
            r = install_service(cmd, env, dry_run=dry_run)
            ok, detail = r["ok"], r.get("note", "")
        else:
            ok = True
    elif osn == "windows":
        if enabled and not (st["installed"] and st.get("boot_task")):
            cmd, env = entry_cmd(pyz)
            r = install_service(cmd, env, dry_run=dry_run)     # (re)creates the startup task: Windows asks for administrator permission
            ok, detail = r["ok"], r.get("note", "")
        elif st["installed"]:
            verb = "Enable" if enabled else "Disable"
            ps = f"{verb}-ScheduledTask -TaskName DLLM | Out-Null"
            cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]
            ok, detail = _run(cmd, dry_run)
            if not ok and not is_windows_admin() and not dry_run:
                ok, detail = _run_elevated_ps(ps)
        else:
            ok = not enabled
    else:
        return False, f"unsupported system: {osn}", st
    return ok, detail, autostart_status()


def start_service(dry_run=False):
    """Starts the already installed user service. (ok, detail)"""
    osn = platform.system().lower()
    if osn == "linux":
        return _sysctl("start", "dllm.service", dry_run=dry_run)
    if osn == "windows":
        return _run(["schtasks", "/Run", "/TN", "DLLM"], dry_run)
    return False, f"unsupported system: {osn}"


def stop_service(dry_run=False):
    """Stops DLLM until the next logon (or until `dllm open`). (ok, detail)"""
    osn = platform.system().lower()
    if osn == "linux":
        return _sysctl("stop", "dllm.service", dry_run=dry_run)
    if osn == "windows":
        return _run(["schtasks", "/End", "/TN", "DLLM"], dry_run)
    return False, f"unsupported system: {osn}"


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
    """"DLLM" shortcut (desktop and Start menu on Windows; applications menu on Linux) that opens the panel
    with `dllm open`: starts DLLM if it is stopped and hides the console. Returns the paths created."""
    osn = platform.system().lower()
    paths, made = _shortcut_paths(), []
    if not paths or dry_run or not pyz:
        return made
    py = sys.executable  # python.exe (with console): the console hides itself and reappears if needed
    if osn == "windows":
        for p in paths:
            if not p.parent.is_dir():
                continue
            ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);$s.TargetPath=$env:PY;"
                  "$s.Arguments=$env:ARGS;$s.WorkingDirectory=$env:WD;$s.Description='DLLM panel';"
                  "$s.WindowStyle=7;$s.Save()")  # 7 = minimized: the console flicker is not even seen
            env = dict(os.environ, LNK=str(p), PY=py, ARGS=f'"{pyz}" open --hide-console', WD=str(Path(pyz).parent))
            ok, _ = (lambda r: (r.returncode == 0, r))(subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env, capture_output=True,
                text=True, timeout=30))
            if ok and p.exists():
                made.append(str(p))
    elif osn == "linux":
        p = paths[0]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Desktop Entry]\nType=Application\nName=DLLM\nComment=DLLM panel (Distributed LLM)\n"
                     f"Exec={shlex.quote(py)} {shlex.quote(str(pyz))} open\nTerminal=true\nCategories=Utility;\n")
        made.append(str(p))
    return made


def remove_shortcuts():
    for p in _shortcut_paths():
        try:
            p.unlink()
        except OSError:
            pass
    remove_command()


COMMAND_SYSTEM = Path("/usr/local/bin/dllm")


def _command_paths():
    return [COMMAND_SYSTEM, Path.home() / ".local/bin/dllm"] if os.name != "nt" else []


def install_command(pyz=None, dry_run=False):
    """The `dllm` command (Linux/macOS): a small launcher in /usr/local/bin, which is on the PATH of every session, also of
    `ssh host dllm chat` (an alias is not seen there). Without administrator rights it goes to ~/.local/bin. Returns the path
    created or None."""
    if os.name == "nt" or dry_run:
        return None
    pyz = pyz or (config.home() / "dllm.pyz")
    if not Path(pyz).is_file():
        return None
    body = f'#!/bin/sh\n# DLLM command, created by the installer\nexec {shlex.quote(sys.executable)} {shlex.quote(str(pyz))} "$@"\n'
    priv = _privileged(["tee", str(COMMAND_SYSTEM)])
    if priv is not None and (os.geteuid() == 0 or shutil.which("sudo")):
        try:
            r = subprocess.run(priv, input=body, capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                subprocess.run((_privileged(["chmod", "755", str(COMMAND_SYSTEM)]) or ["true"]), capture_output=True, timeout=30)
                return str(COMMAND_SYSTEM)
        except (OSError, subprocess.SubprocessError):
            pass
    p = Path.home() / ".local/bin/dllm"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        p.chmod(0o755)
        return str(p)
    except OSError:
        return None


def ensure_command():
    """At startup: if the `dllm` command does not exist yet (installation or update from before it was created), create it. The
    service runs without a terminal, so /usr/local/bin only works if it runs as root or with passwordless sudo."""
    if os.name == "nt" or any(p.exists() for p in _command_paths()):
        return None
    return install_command()


def remove_command():
    for p in _command_paths():
        try:
            if p.is_file() and "created by the installer" in p.read_text()[:200]:
                try:
                    p.unlink()
                except PermissionError:
                    priv = _privileged(["rm", "-f", str(p)])
                    if priv:
                        subprocess.run(priv, capture_output=True, timeout=30)
        except OSError:
            pass


def _stop_user_service(dry_run=False):
    """Removes a user service left by an older install (best effort)."""
    uu = _user_unit()
    if not uu.exists():
        return
    _user_bus_env()
    _run(["systemctl", "--user", "disable", "--now", "dllm.service"], dry_run)
    if not dry_run:
        uu.unlink(missing_ok=True)
    _run(["systemctl", "--user", "daemon-reload"], dry_run)


def uninstall_service(dry_run=False):
    """Removes the automatic start. Returns a problem text (the system service needs sudo) or "" if everything was removed."""
    osn = platform.system().lower()
    if osn == "linux":
        _stop_user_service(dry_run)
        if SYSTEM_UNIT.exists():
            ok, out = _sysctl("disable", "--now", "dllm.service", dry_run=dry_run)
            rm = _privileged(["rm", "-f", str(SYSTEM_UNIT)])
            if rm:
                _run(rm, dry_run)
            _sysctl("daemon-reload", dry_run=dry_run)
            if not dry_run and SYSTEM_UNIT.exists():
                return (out or "administrator rights (sudo) are needed") + f": run `sudo systemctl disable --now dllm; sudo rm {SYSTEM_UNIT}`"
    elif osn == "windows":
        _run(["schtasks", "/End", "/TN", "DLLM"], dry_run)
        _run(["schtasks", "/Delete", "/TN", "DLLM", "/F"], dry_run)
    return ""


FW_PREFIX = "DLLM"


def firewall_plan(cfg):
    """What has to be opened: [(name, protocol, ports, remote_ip)]. Only what is essential:
    - node: agent API and RPC proxy, accepting only the orchestrator (or the local subnet if not restricted);
    - orchestrator: UDP beacons from the nodes and, if exposed, the API; from the local subnet (or anyone with a VPN).
    rpc-server is never opened: it listens only on 127.0.0.1."""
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
            if o.get("ollama_port", 11434):  # Ollama-compatible API (it used to not be opened: it was unreachable from the network)
                out.append((f"{FW_PREFIX}-Ollama", "TCP", str(o.get("ollama_port", 11434)), lan))
    return out


def _fw_programs():
    """Python executables that will listen (the service uses pythonw.exe; `dllm run` by hand, python.exe)."""
    py = Path(sys.executable)
    progs = [py.with_name("pythonw.exe"), py.with_name("python.exe"), py]
    seen, out = set(), []
    for p in progs:
        if p.exists() and str(p).lower() not in seen:
            seen.add(str(p).lower())
            out.append(str(p))
    return out


def netsh_rules(cfg, programs=None):
    """netsh arguments (Windows) for each rule: per program, port and remote IP, on all profiles."""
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
    """PowerShell script (as administrator) that deletes the previous DLLM rules and creates the new ones: PER PROGRAM,
    without fixing ports (0.37.0), so changing a port does not require touching the firewall again."""
    from . import firewall
    programs = programs if programs is not None else _fw_programs()
    lines = ["$ErrorActionPreference='Continue'"]
    for name in sorted(set(WIN_OLD_RULES) | {firewall.WIN_RULE}):
        lines.append(f"& netsh advfirewall firewall delete rule {_ps_quote('name=' + name)} | Out-Null")
    for r in firewall.win_rules(cfg, programs):
        lines.append("& netsh " + " ".join(_ps_quote(x) for x in r[1:]) + " | Out-Null")
    return "\n".join(lines)


def _run_elevated_ps(script, timeout=180):
    """Runs a PowerShell script as administrator (a single UAC confirmation). (ok, detail)"""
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
        return False, "administrator permission was not granted"
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def firewall_rule_exists(name):
    try:
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                           capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def open_firewall(cfg, dry_run=False, interactive=False):
    """Leaves the firewall open only for DLLM, without manual commands (0.37.0). {ok, auto, detail}
    - Windows: per-program rules (asks for administrator permission once).
    - Linux: installs the helper (sudo once; with `interactive` it may ask for the password) and syncs: opens what is
      needed in ufw/firewalld and nothing if there is no active firewall."""
    from . import firewall
    plan = firewall_plan(cfg)
    if not plan:
        return {"ok": True, "auto": False, "detail": "nothing needs to be opened"}
    if firewall.disabled():
        return {"ok": True, "auto": False, "detail": "firewall disabled (DLLM_NO_FIREWALL)"}
    osn = platform.system().lower()
    if dry_run:
        return {"ok": True, "auto": True, "detail": "(simulated)"}
    if osn == "linux":
        if not firewall.helper_installed() or firewall.helper_outdated():
            ok, d = firewall.install_linux_helper(interactive=interactive)
            if not ok:
                return {"ok": False, "auto": False,
                        "detail": f"could not install the firewall helper ({d}): run “dllm firewall setup”"}
        if cfg.get("role") in ("orchestrator", "both"):      # permission (once) for the high-availability cluster's floating IP; without it, it simply cannot be set
            from . import vip
            if not vip.helper_installed() or vip.helper_outdated():
                vip.install_linux_helper(interactive=interactive)
        r = firewall.sync(cfg, interactive=interactive)
        return {"ok": r["ok"], "auto": True, "detail": r["detail"].replace("\n", " · ")}
    if osn != "windows":
        return {"ok": False, "auto": False, "detail": f"unsupported system: {osn}"}
    ok, d = _run_elevated_ps(firewall_script(cfg))
    if not firewall_rule_exists(firewall.WIN_RULE):
        return {"ok": False, "auto": True, "detail": d or "the DLLM rule was not created"}
    return {"ok": True, "auto": True, "detail": f"{firewall.WIN_RULE}: DLLM's Python, "
                                                f"any port, from {firewall.win_remote(cfg)}"}


def close_firewall(dry_run=False, interactive=False):
    """Removes DLLM's firewall rules on uninstall (Windows: DLLM rules; Linux: what the
    helper opened, the helper and its sudo rule)."""
    from . import firewall
    if dry_run or firewall.disabled():
        return True, ""
    if platform.system().lower() == "linux":
        from . import vip
        ok, detail = firewall.remove_linux_helper(interactive=interactive)
        ok2, detail2 = vip.remove_linux_helper(interactive=interactive)
        return ok and ok2, "; ".join(x for x in (detail if not ok else "", detail2 if not ok2 else "") if x)
    if platform.system().lower() != "windows":
        return True, ""
    names = list(WIN_OLD_RULES) + [firewall.WIN_RULE]
    names += cleanup.legacy_firewall_names()  # rules from the previous version
    if any(firewall_rule_exists(n) for n in names):
        _run_elevated_ps("\n".join(f"& netsh advfirewall firewall delete rule {_ps_quote('name=' + n)} | Out-Null"
                                   for n in names))
    return True, ""


def uninstall_all(cfg=None, purge=True, models=False, dry_run=False):
    """Uninstalls DLLM from this machine (agent, orchestrator or both). Returns the list of what was done.
    - always: stops the program and removes the automatic startup and the firewall rules;
    - purge: deletes the downloaded llama.cpp and the configuration (~/.dllm: secret, settings, program);
    - models: also deletes the models folder, but ONLY if it is the one DLLM created (<DLLM folder>/models)."""
    cfg = cfg if cfg is not None else (config.load() or {})
    from . import i18n
    i18n.preload()  # the program itself is about to be deleted: afterwards it could not translate what is shown
    done = []
    problem = uninstall_service(dry_run)
    if not dry_run:
        remove_shortcuts()
    done += cleanup.remove_legacy_service(dry_run)
    done.append("autostart and shortcuts removed" if not problem else f"autostart NOT removed: {problem}")
    # closes EVERYTHING still running (agent, orchestrator, llama-server, rpc-server), also from the previous version
    llama = config.llama_dir(cfg)
    closed, left = cleanup.kill_all([llama, config.home()] + cleanup.legacy_dirs()[1], dry_run)
    done.append(("processes closed: " + ", ".join(closed)) if closed else "there were no running processes")
    if left:
        done.append("Could NOT be closed: " + ", ".join(left) + " → close them in the Task Manager or restart the computer")
    if platform.system().lower() in ("windows", "linux"):
        res = close_firewall(dry_run, interactive=sys.stdin is not None and sys.stdin.isatty())
        ok_fw, why = res if isinstance(res, tuple) else (True, "")
        done.append("firewall rules removed" if ok_fw else
                    f"firewall helper NOT removed ({why}): run `sudo rm -f /etc/sudoers.d/dllm-firewall /etc/sudoers.d/dllm-vip "
                    "/usr/local/libexec/dllm-firewall /usr/local/libexec/dllm-vip`")
    if platform.system().lower() == "linux":
        done += remove_fan_helper(dry_run)
    if not purge:
        return done
    idir = Path(cfg["install_dir"]).resolve() if cfg.get("install_dir") else None
    mdir = Path(cfg["models_dir"]).resolve() if cfg.get("models_dir") else None
    conf_old, llama_old = cleanup.legacy_dirs()
    targets = [config.llama_dir(cfg), config.home()] + llama_old + conf_old
    # copy of the code the installer downloads from a command (install.sh / install.ps1): only if it really is a DLLM folder
    src = Path(os.environ.get("DLLM_SRC") or (Path.home() / "dllm-src"))
    if (src / "scripts" / "build_package.py").is_file() and (src / "dllm" / "__init__.py").is_file():
        targets.append(src)
    if models and mdir:
        if idir and mdir == idir / "models":
            targets.append(mdir)
        else:
            done.append(f"models kept in {mdir}: not a folder created by DLLM, delete it manually if you want")
    elif mdir and cfg.get("role") != "node":
        done.append(f"models kept in {mdir}")
    for t in targets:
        if Path(t).exists():
            if not dry_run:
                cleanup.force_rmtree(t)
            done.append(f"deleted {t}" if dry_run or not Path(t).exists() else
                        f"could NOT delete {t} completely (something is using it: restart the computer and delete it by hand)")
    if idir and idir.is_dir() and not dry_run:
        try:
            idir.rmdir()  # only if it ended up empty
            done.append(f"deleted {idir}")
        except OSError:
            pass
    return done


def firewall_hints(cfg):
    """Equivalent commands to open it by hand (Windows: the ones open_firewall runs)."""
    osn, out = platform.system().lower(), []
    plan = firewall_plan(cfg)
    if osn == "linux" and plan:
        out.append("dllm firewall setup   (installs the helper and opens the ports; asks for sudo once)")
    elif osn == "windows":
        from . import firewall
        out = [" ".join(f'"{x}"' if " " in x else x for x in r) for r in firewall.win_rules(cfg, _fw_programs())]
    return out


# ============================================================ diagnostics
def check_local(cfg, timeout=25):
    """Waits for the freshly started program to respond on this machine. Returns (ok, detail)."""
    import http.client
    from . import orchestrator
    deadline, last = time.time() + timeout, "no response"
    while time.time() < deadline:
        try:
            if cfg["role"] in ("orchestrator", "both"):
                c = http.client.HTTPConnection("127.0.0.1", cfg["orchestrator"]["port"], timeout=2)
                c.request("GET", "/healthz")
                if c.getresponse().status == 200:
                    return True, f"orchestrator running on port {cfg['orchestrator']['port']}"
            elif not cfg.get("secret"):  # unpaired node: it is enough that its pairing endpoint answers
                c = http.client.HTTPConnection("127.0.0.1", cfg["agent"]["port"], timeout=2)
                c.request("GET", "/pair/local")
                if c.getresponse().status == 200:
                    return True, "agent running, waiting for an orchestrator to claim it"
            else:
                node = orchestrator.Node("127.0.0.1", cfg["agent"]["port"])
                info = orchestrator.call_agent(cfg["secret"], node, "GET", "/info", timeout=2)
                return True, f"agent running ({info.get('backend')}, {info.get('cap_bytes', 0) / hw.GiB:.1f} GiB)"
        except Exception as e:
            last = str(e)[:100]
        time.sleep(1)
    return False, last


def doctor(cfg):
    """List of {name, ok, detail} with local checks."""
    out = []
    add = lambda n, ok, d="": out.append({"name": n, "ok": ok, "detail": d})
    add("Python ≥ 3.9", sys.version_info >= (3, 9), platform.python_version())
    sac = hw.smart_app_control()
    if sac in ("on", "eval"):
        add("Smart App Control", False,
            ("enabled" if sac == "on" else "in evaluation") + ": may block llama.cpp's unsigned DLLs")
    if not cfg:
        add("Configuration", False, "there is no config.json: run `dllm setup`")
        return out
    role = cfg["role"]
    add("Configuration", True, f"role {role}, name {cfg['name']}")
    need = {"orchestrator": ["llama-server"], "node": ["rpc-server"], "both": ["llama-server", "rpc-server"]}[role]
    builds = set()
    for n in need:
        p = bin_path(cfg["bin_dir"], n)
        ok, txt = run_check(p) if p.is_file() else (False, "no existe")
        add(n, ok, txt.splitlines()[0] if txt else "")
        if ok:
            builds.add(hw.build_id(str(p)))
    if len(builds) > 1:
        add("Same build", False, f"llama-server and rpc-server differ: {builds}")
    ok, d = check_local(cfg, timeout=2)
    add("Program running", ok, d if ok else "does not respond (service stopped? try `dllm run`)")
    return out
