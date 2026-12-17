@echo off
cd /d "%~dp0"
title CharmToolbox - launcher self-check

rem The exe MUST sit next to the "_internal" folder.
set EXE=
for %%f in ("*.exe") do set EXE=%%~nxf

if not defined EXE goto noexe
if not exist "_internal" goto nointernal
if not exist "_internal\python313.dll" goto nopython

start "" "%EXE%"
exit /b 0

:noexe
echo [ERROR] No .exe found in this folder.
pause
exit /b 1

:nointernal
echo [ERROR] Folder "_internal" not found. Keep exe and _internal together.
pause
exit /b 1

:nopython
echo [ERROR] _internal\python313.dll is missing (antivirus removed it?).
pause
exit /b 1
