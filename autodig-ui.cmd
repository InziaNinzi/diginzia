@echo off
title autodig - close this window to stop
cd /d "%~dp0"
".venv\Scripts\python.exe" -m autodig ui %*
