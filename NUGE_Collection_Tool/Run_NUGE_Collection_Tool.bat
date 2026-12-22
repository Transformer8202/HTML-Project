@echo off
setlocal
cd /d "%~dp0"
title NUGE Collection Tool
where py >nul 2>nul
if not errorlevel 1 (
  py -3 nuge_free_runner.py
) else (
  where python >nul 2>nul
  if not errorlevel 1 (
    python nuge_free_runner.py
  ) else (
    echo Python 3 was not found. Install Python 3.11 or newer, then run this file again.
    echo https://www.python.org/downloads/windows/
    pause
    exit /b 1
  )
)
if errorlevel 1 (
  echo.
  echo The tool exited with an error.
  pause
)
endlocal
