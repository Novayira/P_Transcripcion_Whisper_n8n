@echo off
title Transcriptor - Parar
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\parar.ps1"
echo.
pause
