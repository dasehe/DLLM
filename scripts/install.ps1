# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# One-command DLLM installation for Windows with PowerShell (5.1 or 7):
#   irm https://raw.githubusercontent.com/dasehe/DLLM/main/scripts/install.ps1 | iex
# Installs Python with winget if missing, downloads the code (GitHub zip, no git), builds the package and opens the
# wizard. Variables: DLLM_SRC (default %USERPROFILE%\dllm-src), DLLM_REPO (default dasehe/DLLM), DLLM_REF (default main),
# DLLM_LANG (en|es; if not set, the wizard asks), GH_TOKEN (only if the repository were private).
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Repo = if ($env:DLLM_REPO) { $env:DLLM_REPO } else { 'dasehe/DLLM' }
$Ref  = if ($env:DLLM_REF)  { $env:DLLM_REF }  else { 'main' }
$Src  = if ($env:DLLM_SRC)  { $env:DLLM_SRC }  else { Join-Path $env:USERPROFILE 'dllm-src' }
# Messages are in English; DLLM_LANG only chooses the language of the wizard (it asks before downloading the translation)

function T([string]$en) { $en }
function Say([string]$en) { Write-Host $en -ForegroundColor Cyan }
function Fail([string]$en) { Write-Host $en -ForegroundColor Red; throw 'DLLM' }

function Find-Python {
  # py -3 first; "python" may be the Microsoft Store alias (not a real Python): the version is checked
  foreach ($c in @(@('py', '-3'), @('python'))) {
    $exe = Get-Command $c[0] -ErrorAction SilentlyContinue
    if (-not $exe) { continue }
    $args_ = @($c | Select-Object -Skip 1) + @('-c', 'import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)')
    try { & $c[0] @args_ 2>$null; if ($LASTEXITCODE -eq 0) { return , $c } } catch { }
  }
  return $null
}

function Check-SAC {
  # Windows 11 "Smart App Control" blocks llama.cpp's unsigned DLLs: warn BEFORE downloading anything (turning it off is irreversible)
  try { $v = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' -ErrorAction Stop).VerifiedAndReputablePolicyState } catch { return }
  if ($v -ne 1 -and $v -ne 2) { return }
  Write-Host ''
  Write-Host (T 'WARNING: Smart App Control is ON (or in evaluation) on this computer. Windows will block llama.cpp (its DLLs are unsigned) and DLLM will not be able to start its engine.') -ForegroundColor Yellow
  Write-Host (T 'To use this computer with DLLM, turn it off in Windows Security > App & browser control > Smart App Control settings > Off. CAUTION: it is irreversible (Windows cannot turn it on again without reinstalling; Defender and SmartScreen stay on). Otherwise use another computer or Linux.') -ForegroundColor Yellow
  if ($env:DLLM_YES) { return }
  $a = Read-Host (T 'Continue anyway? [y/N]')
  if ($a -notmatch '^(y|yes)$') { Fail 'Cancelled.' }
}

function Get-VCMissing {
  $sys = Join-Path $env:SystemRoot 'System32'
  return @('vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll') | Where-Object { -not (Test-Path (Join-Path $sys $_)) }
}

function Install-WithWinget([string]$id, [string[]]$extra) {
  # `winget` may exist and not work (freshly installed Windows: its sources are uninitialized, error 0x8a15000f). Only the
  # "winget" source is used (msstore asks to accept terms) and the exit code is checked: if it fails, the caller uses the direct download.
  try {
    winget install -e --id $id --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity @extra | Out-Host
    return ($LASTEXITCODE -eq 0)
  } catch { return $false }
}

function Check-VCRedist {
  # llama.cpp needs the Visual C++ Redistributable (x64); a freshly installed Windows lacks it (error 0xc0000135): it is installed on its own
  if (-not (Get-VCMissing)) { return }
  Say '==> Installing the Visual C++ Redistributable (needed by llama.cpp)'
  try {
    if (Get-Command winget -ErrorAction SilentlyContinue) { [void](Install-WithWinget 'Microsoft.VCRedist.2015+.x64' @()) }
    if (Get-VCMissing) {
      $exe = Join-Path ([IO.Path]::GetTempPath()) 'vc_redist.x64.exe'
      $ProgressPreference = 'SilentlyContinue'
      Invoke-WebRequest -UseBasicParsing -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile $exe
      $sig = Get-AuthenticodeSignature -LiteralPath $exe
      if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') { throw 'the downloaded installer is not signed by Microsoft' }
      Start-Process -FilePath $exe -ArgumentList '/install', '/quiet', '/norestart' -Verb RunAs -Wait
      Remove-Item $exe -Force -ErrorAction SilentlyContinue
    }
  } catch {
    Write-Host "WARNING: could not install the Visual C++ Redistributable ($_). Install it from https://aka.ms/vs/17/release/vc_redist.x64.exe and run this again." -ForegroundColor Yellow
  }
}

function Install-PythonDirect {
  # official python.org installer, for this user only and silent (checks the Python Software Foundation signature)
  Say '==> Installing Python 3.12 from python.org'
  $pyexe = Join-Path ([IO.Path]::GetTempPath()) 'python-3.12.8-amd64.exe'
  $ProgressPreference = 'SilentlyContinue'
  Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile $pyexe
  $sig = Get-AuthenticodeSignature -LiteralPath $pyexe
  if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
    Fail 'The downloaded Python installer is not signed by the Python Software Foundation.'
  }
  Start-Process -FilePath $pyexe -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_test=0' -Wait
  Remove-Item $pyexe -Force -ErrorAction SilentlyContinue
}

try {
  Check-SAC
  Check-VCRedist
  $py = Find-Python
  if (-not $py) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
      Say '==> Installing Python 3.12 with winget'
      [void](Install-WithWinget 'Python.Python.3.12' @('--scope', 'user'))
      $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
      $py = Find-Python
    }
    if (-not $py) { Install-PythonDirect }     # no winget or broken winget (freshly installed Windows)
    # pick up the new PATH without closing the window
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $py = Find-Python
    if (-not $py) { Fail 'Python was installed but is not visible yet: open a new PowerShell window and run the command again.' }
  }

  Say "==> Downloading $Repo ($Ref) into $Src"
  $tmp = Join-Path ([IO.Path]::GetTempPath()) ('dllm-' + [Guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $tmp | Out-Null
  $zip = Join-Path $tmp 'src.zip'
  $headers = @{}
  if ($env:GH_TOKEN) { $headers['Authorization'] = "token $($env:GH_TOKEN)" }
  $ProgressPreference = 'SilentlyContinue'  # PowerShell 5's progress bar makes the download very slow
  Invoke-WebRequest -UseBasicParsing -Headers $headers -Uri "https://codeload.github.com/$Repo/zip/$Ref" -OutFile $zip
  Expand-Archive -Path $zip -DestinationPath (Join-Path $tmp 'x') -Force
  $top = Get-ChildItem -Directory (Join-Path $tmp 'x') | Select-Object -First 1
  if (-not $top -or -not (Test-Path (Join-Path $top.FullName 'scripts\build_package.py'))) {
    Fail 'The download does not look like DLLM.'
  }
  if ((Test-Path $Src) -and -not (Test-Path (Join-Path $Src 'scripts\build_package.py')) -and (Get-ChildItem $Src -Force | Select-Object -First 1)) {
    Fail "$Src exists and is not a DLLM folder: choose another one with DLLM_SRC."
  }
  if (Test-Path $Src) { Remove-Item -Recurse -Force $Src }
  Move-Item $top.FullName $Src
  Remove-Item -Recurse -Force $tmp

  Say '==> Building the package'
  Push-Location $Src
  $pyArgs = @($py | Select-Object -Skip 1)
  & $py[0] @pyArgs 'scripts\build_package.py' '--out' 'dist' | Out-Null
  if ($LASTEXITCODE -ne 0) { Fail 'The package was not built.' }
  $pkg = Get-ChildItem -Directory 'dist' -Filter 'dllm-package-*' | Select-Object -First 1
  Pop-Location
  if (-not $pkg) { Fail 'The package was not built.' }

  Say "==> Starting the installer ($($pkg.FullName))"
  Push-Location $pkg.FullName
  & $py[0] @pyArgs 'dllm.pyz' 'setup' @args
  Pop-Location
} catch {
  if ($_.Exception.Message -ne 'DLLM') { Write-Host $_ -ForegroundColor Red }
  Write-Host (T 'Installation did not finish.') -ForegroundColor Red
}
