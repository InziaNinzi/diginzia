@echo off
title DigInzia - close this window to stop
cd /d "%~dp0"
".venv\Scripts\python.exe" -m diginzia ui %*
