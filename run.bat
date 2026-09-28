@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto use_venv
where py >nul 2>nul
if %errorlevel% neq 0 goto use_python
py -3.12 -m ov1.runtime
exit /b %errorlevel%
:use_venv
".venv\Scripts\python.exe" -m ov1.runtime
exit /b %errorlevel%
:use_python
python -m ov1.runtime
exit /b %errorlevel%
