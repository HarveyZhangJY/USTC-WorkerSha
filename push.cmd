@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 推送到两个仓库

set "BASH="
if exist "C:\Program Files\Git\bin\bash.exe" set "BASH=C:\Program Files\Git\bin\bash.exe"
if not defined BASH if exist "C:\Program Files (x86)\Git\bin\bash.exe" set "BASH=C:\Program Files (x86)\Git\bin\bash.exe"
if not defined BASH if exist "%LOCALAPPDATA%\Programs\Git\bin\bash.exe" set "BASH=%LOCALAPPDATA%\Programs\Git\bin\bash.exe"

if not defined BASH (
  echo 没找到 Git Bash，请在 Git Bash 窗口里执行：
  echo     bash push.sh
  pause
  exit /b 1
)

"%BASH%" push.sh %*
echo.
pause
