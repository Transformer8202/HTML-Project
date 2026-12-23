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
set "TOOL_EXIT_CODE=%ERRORLEVEL%"
if not "%TOOL_EXIT_CODE%"=="0" (
  echo.
  if "%TOOL_EXIT_CODE%"=="130" (
    echo NUGE was stopped by Ctrl+C. Completed checkpoints remain saved.
  ) else (
    echo The tool exited with error code %TOOL_EXIT_CODE%.
  )
  pause
)
endlocal & exit /b %TOOL_EXIT_CODE%
