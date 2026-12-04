@echo off
if exist "C:\Program Files\Python310\python.exe" (
    "C:\Program Files\Python310\python.exe" "%~dp0edm\native_host.py"
) else (
    python "%~dp0edm\native_host.py"
)
