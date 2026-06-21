@echo off
setlocal
cd /d "%~dp0"
set "SUBTITLE_STUDIO_PYTHON=%CD%\.venv-phase1\Scripts\python.exe"
set "PYTHONIOENCODING=utf-8"
npm.cmd run tauri dev
