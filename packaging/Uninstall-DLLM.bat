@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem Copyright (C) 2026 David Serrano Hernando and DLLM contributors
rem Windows: double-click to uninstall DLLM from this computer (agent, orchestrator or both).
setlocal
cd /d "%~dp0"
title Uninstall DLLM
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python not found: DLLM cannot be running on this computer.
  pause
  exit /b 1
)
%PY% dllm.pyz uninstall --gui --hide-console
pause
endlocal
