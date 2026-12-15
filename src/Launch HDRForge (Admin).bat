@echo off
title HDRForge (development)

:: Check for Administrator privileges
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator privileges...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

cd /d "%~dp0"
echo Starting HDRForge from source (Administrator)...
echo.
python app.py
if %errorlevel% neq 0 (
    echo.
    echo App exited with an error. Press any key to close.
    pause >nul
)
