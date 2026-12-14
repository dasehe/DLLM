@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem Copyright (C) 2026 David Serrano Hernando and DLLM contributors
rem Windows: double-click to open the DLLM installation wizard.
setlocal enabledelayedexpansion
cd /d "%~dp0"
title DLLM installer

set "PY="
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY=python"
  )
)

if not defined PY (
  echo DLLM needs Python 3.9 or newer and it was not found.
  where winget >nul 2>nul
  if errorlevel 1 (
    echo Install it from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
  )
  set "ANS="
  set /p ANS="Install Python now with winget? [Y/n] "
  if /i "!ANS!"=="n" exit /b 1
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  echo.
  echo Python installed. Close this window and run Install-DLLM.bat again
  pause
  exit /b 0
)

%PY% dllm.pyz setup --hide-console %*
if errorlevel 1 pause
endlocal
