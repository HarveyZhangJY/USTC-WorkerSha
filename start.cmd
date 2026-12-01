@echo off
cd /d "%~dp0"
title 蜗壳杀 · 科大风云 v0.9
where py >nul 2>nul
if not errorlevel 1 (
  py -3 server.py --open %*
) else (
  python server.py --open %*
)
if errorlevel 1 pause
