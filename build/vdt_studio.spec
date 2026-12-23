# PyInstaller spec: one-folder Windows build (fast start, no unpacking to temp).
# Run from the project root:  pyinstaller build\vdt_studio.spec --noconfirm
import os
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
datas = [
    (os.path.join(ROOT, "vdt_studio", "profiles", "builtin"), os.path.join("vdt_studio", "profiles", "builtin")),
    (os.path.join(ROOT, "vdt_studio", "resources"), os.path.join("vdt_studio", "resources")),
]
# Qt WebEngine (about 150 MB) is left out on purpose to keep the installer small.  The "Tool motion (2D / 3D)" tab then has no
# embedded view and opens the same replay page (resources/motion, included above) in the web browser instead.  To embed it, remove
# the two PySide6.QtWebEngine* entries from `excludes` below and rebuild.
a = Analysis([os.path.join(ROOT, "run_studio.py")], pathex=[ROOT], datas=datas,
             hiddenimports=["pyarrow.vendored.version", "reportlab.graphics.barcode.common"],
             excludes=["tkinter", "matplotlib", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
                       "PySide6.Qt3DCore", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia"],
             noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VDT_ILI_Data_Studio", console=False,
          icon=os.path.join(ROOT, "build", "vdt.ico") if os.path.exists(os.path.join(ROOT, "build", "vdt.ico")) else None)
# console twin for batch / command line use (same files, prints to the console)
exe_cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VDT_ILI_Studio_CLI", console=True)
coll = COLLECT(exe, exe_cli, a.binaries, a.datas, strip=False, upx=False, name="VDT_ILI_Data_Studio")
