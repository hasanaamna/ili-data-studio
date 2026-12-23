@echo off
REM ==================================================================
REM  Build VDT ILI Data Studio for Windows (run on a Windows PC once).
REM  Needs Python 3.11 or 3.12 (64-bit) from python.org.
REM  Online PC : build_windows.bat
REM  Offline PC: first run  build\download_wheels.bat  on an online PC,
REM              copy the "wheels" folder, then  build_windows.bat offline
REM  Output: dist\VDT_ILI_Data_Studio\   (portable folder, copy anywhere)
REM          dist\VDT_ILI_Data_Studio_Setup_1.0.0.exe  (if Inno Setup 6 is installed)
REM ==================================================================
setlocal
cd /d "%~dp0\.."
set PY=py -3
%PY% --version || (echo Python not found. Install Python 3.11/3.12 64-bit from python.org & exit /b 1)
if not exist .venv ( %PY% -m venv .venv || exit /b 1 )
call .venv\Scripts\activate.bat
if /I "%1"=="offline" (
  python -m pip install --no-index --find-links wheels -r requirements-dev.txt || exit /b 1
) else (
  python -m pip install --upgrade pip
  python -m pip install -r requirements-dev.txt || exit /b 1
)
echo ---- unit tests ----
python -m pytest -q || (echo TESTS FAILED & exit /b 1)
echo ---- manual ----
python tools\build_manual.py || exit /b 1
echo ---- PyInstaller ----
pyinstaller build\vdt_studio.spec --noconfirm --distpath dist --workpath build\work || exit /b 1
copy /y docs\VDT_ILI_Data_Studio_User_Manual.pdf dist\VDT_ILI_Data_Studio\ >nul
set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if exist %ISCC% (
  %ISCC% build\installer.iss || exit /b 1
  echo Installer: dist\VDT_ILI_Data_Studio_Setup_1.0.0.exe
) else (
  echo Inno Setup 6 not found: skipped the installer. The portable folder dist\VDT_ILI_Data_Studio works on its own.
)
echo DONE.
