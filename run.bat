@echo off
setlocal
title FetchDock
cd /d "%~dp0"
set "FETCHDOCK_PYTHON="
where py >nul 2>nul
if not errorlevel 1 (
    for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "FETCHDOCK_PYTHON=%%i"
)
if not defined FETCHDOCK_PYTHON (
    for /f "delims=" %%i in ('where python 2^>nul') do (
        if not defined FETCHDOCK_PYTHON (
            echo %%i | findstr /i "WindowsApps" >nul
            if errorlevel 1 (
                "%%i" -c "import tkinter, sys; assert sys.version_info >= (3, 10)" >nul 2>nul
                if not errorlevel 1 set "FETCHDOCK_PYTHON=%%i"
            )
        )
    )
)
if not defined FETCHDOCK_PYTHON (
    echo Install Python 3.10 or later with tkinter and add it to PATH.
    pause
    exit /b 1
)
"%FETCHDOCK_PYTHON%" -c "import tkinter, sys; assert sys.version_info >= (3, 10)" >nul 2>nul
if errorlevel 1 (
    echo Python 3.10 or later with tkinter is required.
    pause
    exit /b 1
)
"%FETCHDOCK_PYTHON%" gui.py
if errorlevel 1 (
    echo FetchDock exited with an error. See the message above.
    pause
    exit /b 1
)
