@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
title VideoLib

rem ---------------------------------------------------------------
rem 解释器优先级：
rem   1. VLIB_PYTHON 环境变量（显式指定最稳）
rem   2. py -3 启动器
rem   3. 常见安装目录 %LOCALAPPDATA%\Programs\Python\Python3*
rem   4. 便携版 Python（存在才用）
rem   5. PATH 里的 python
rem 注意：应用商店的 python 别名会打开商店，所以不能只依赖 where python。
rem ---------------------------------------------------------------
set "PY="
if defined VLIB_PYTHON set "PY=%VLIB_PYTHON%"

if not defined PY (
  where py >nul 2>&1 && set "PY=py -3"
)

if not defined PY (
  for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%D\python.exe" set "PY=%%D\python.exe"
)

if not defined PY (
  for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do if exist "%%D\python.exe" set "PY=%%D\python.exe"
)

if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)

if not defined PY (
  echo.
  echo   找不到 Python，请先安装 Python 3.10 或更高版本：
  echo   https://www.python.org/downloads/
  echo.
  pause
  exit /b 1
)

echo.
echo   VideoLib - local video library
echo   http://127.0.0.1:8770
echo   关闭本窗口即停止服务
echo.

rem server.py 启动后会自动打开浏览器，这里不再重复 start
%PY% server.py
if errorlevel 1 (
  echo.
  echo   启动失败：%PY% server.py
  echo   需要 Python 3.10 或更高版本
  echo.
  pause
)
