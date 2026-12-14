@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem Copyright (C) 2026 David Serrano Hernando and DLLM contributors
rem Windows: opens the DLLM panel (starts it if stopped). The console hides and reappears if you close
rem the browser while DLLM is running. Equivalent to the DLLM shortcut created by the wizard.
setlocal
cd /d "%~dp0"
title DLLM
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python not found: run Install-DLLM.bat first
  pause
  exit /b 1
)
set "PYZ=%USERPROFILE%\.dllm\dllm.pyz"
if not exist "%PYZ%" set "PYZ=dllm.pyz"
%PY% "%PYZ%" open --hide-console
if errorlevel 1 pause
endlocal
