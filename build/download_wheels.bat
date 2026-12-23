@echo off
REM Run on a PC WITH internet (same Python version as the offline PC). Copies every package into .\wheels
cd /d "%~dp0\.."
py -3 -m pip download -r requirements-dev.txt -d wheels
echo Copy the whole project folder (with "wheels") to the offline PC and run: build\build_windows.bat offline
