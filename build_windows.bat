@echo off
chcp 65001 >nul
title 局域网双机协同工具 - Windows 打包
cd /d "%~dp0"

echo ============================================
echo   局域网双机协同工具 - Windows 一键打包
echo ============================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 Python。请先安装 Python 3.10 及以上版本：
    echo        https://www.python.org/downloads/
    echo        安装时务必勾选 "Add Python to PATH"
    pause
    exit /b 1
)

echo [1/5] 创建虚拟环境...
if not exist ".venv-win" (
    py -3 -m venv .venv-win
    if errorlevel 1 goto fail
)

echo [2/5] 安装打包工具...
call .venv-win\Scripts\python.exe -m pip install --quiet --upgrade pip
call .venv-win\Scripts\python.exe -m pip install --quiet pyinstaller pystray pillow pywin32
if errorlevel 1 goto fail

echo [3/5] 生成 64x64 图标...
call .venv-win\Scripts\python.exe make_icon.py
if errorlevel 1 goto fail

echo [4/5] 打包 exe...
if exist "dist" rmdir /s /q "dist"
if exist "build" rmdir /s /q "build"
call .venv-win\Scripts\pyinstaller.exe --clean --noconfirm --onefile --windowed ^
  --name "局域网双机协同" ^
  --icon "app.ico" ^
  --add-data "config.windows.example.json;." ^
  --hidden-import gui ^
  --hidden-import tkinter ^
  --hidden-import tkinter.ttk ^
  --hidden-import tkinter.messagebox ^
  --hidden-import tkinter.filedialog ^
  --hidden-import pystray._win32 ^
  --hidden-import PIL.Image ^
  --hidden-import PIL.ImageDraw ^
  --hidden-import PIL.ImageTk ^
  --exclude-module Quartz ^
  --exclude-module AppKit ^
  app.py
if errorlevel 1 goto fail

echo [5/5] 整理交付目录...
if not exist "交付包-Windows" mkdir "交付包-Windows"
copy /y "dist\局域网双机协同.exe" "交付包-Windows\" >nul
copy /y "config.windows.example.json" "交付包-Windows\" >nul
copy /y "README-Windows.txt" "交付包-Windows\" >nul

echo.
echo ============================================
echo   打包完成！
echo   交付目录: %cd%\交付包-Windows
echo ============================================
echo.
pause
exit /b 0

:fail
echo.
echo [错误] 打包失败，请查看上方错误信息。
pause
exit /b 1
