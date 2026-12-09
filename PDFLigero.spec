# -*- mode: python ; coding: utf-8 -*-
# Compilación en un único PDFLigero.exe:  pyinstaller --noconfirm --clean PDFLigero.spec
from PyInstaller.utils.hooks import collect_all

datas = [("icon.ico", ".")]
binaries = []
hiddenimports = []
d, b, h = collect_all("winrt")          # OCR de Windows
datas += d
binaries += b
hiddenimports += h

EXCLUDES = ["tkinter", "numpy", "numba", "llvmlite", "PIL", "cryptography", "pandas", "scipy",
            "matplotlib", "IPython", "jupyter_client", "lxml", "fontTools", "pytest",
            "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtWebEngineCore",
            "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtNetwork", "PySide6.QtPdf",
            "PySide6.QtOpenGL", "PySide6.QtSvg"]

# Bibliotecas de Qt que la aplicación no usa (reducen el tamaño del .exe)
DROP = ("opengl32sw", "Qt6Quick", "Qt6Qml", "Qt6Pdf", "Qt6VirtualKeyboard", "qtvirtualkeyboard",
        "qpdf.dll", "Qt6Network", "Qt6OpenGL", "Qt6Svg", "qsvg", "qtuiotouch")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=EXCLUDES,
    noarchive=False,
)
a.binaries = [x for x in a.binaries if not any(k.lower() in x[0].lower() for k in DROP)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PDFLigero",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon="icon.ico",
    version="file_version.txt",
)
