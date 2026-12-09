"""Registro de PDF Ligero como lector de PDF en Windows (solo para el usuario actual).
Windows no deja que un programa se ponga solo como predeterminado: esto lo hace aparecer
en Configuración → Aplicaciones predeterminadas para que el usuario lo elija."""
from __future__ import annotations

import sys

APP_NAME = "PDF Ligero"
PROG_ID = "PDFLigero.Document"
CAPS = r"Software\PDFLigero\Capabilities"


def _set(root, path, name, value, kind=None):
    import winreg
    with winreg.CreateKeyEx(root, path, 0, winreg.KEY_WRITE) as k:
        winreg.SetValueEx(k, name, 0, kind if kind is not None else winreg.REG_SZ, value)


def register(exe: str, prog_id: str = PROG_ID, app_name: str = APP_NAME, caps: str = CAPS):
    import winreg
    H = winreg.HKEY_CURRENT_USER
    cmd = f'"{exe}" "%1"'
    icon = f'"{exe}",0'
    base = rf"Software\Classes\{prog_id}"
    _set(H, base, "", "Documento PDF")
    _set(H, base + r"\DefaultIcon", "", icon)
    _set(H, base + r"\shell\open\command", "", cmd)
    _set(H, r"Software\Classes\.pdf\OpenWithProgids", prog_id, b"", winreg.REG_NONE)
    exe_name = exe.replace("/", "\\").rsplit("\\", 1)[-1]
    app = rf"Software\Classes\Applications\{exe_name}"
    _set(H, app, "FriendlyAppName", app_name)
    _set(H, app + r"\shell\open\command", "", cmd)
    _set(H, app + r"\SupportedTypes", ".pdf", "")
    _set(H, caps, "ApplicationName", app_name)
    _set(H, caps, "ApplicationDescription", "Visor y editor de PDF con impresión avanzada")
    _set(H, caps, "ApplicationIcon", icon)
    _set(H, caps + r"\FileAssociations", ".pdf", prog_id)
    _set(H, r"Software\RegisteredApplications", app_name, caps)
    notify()


def unregister(prog_id: str = PROG_ID, app_name: str = APP_NAME, caps: str = CAPS, exe_name="PDFLigero.exe"):
    import winreg
    H = winreg.HKEY_CURRENT_USER

    def delete_tree(path):
        try:
            with winreg.OpenKey(H, path, 0, winreg.KEY_ALL_ACCESS) as k:
                while True:
                    try:
                        sub = winreg.EnumKey(k, 0)
                    except OSError:
                        break
                    delete_tree(path + "\\" + sub)
            winreg.DeleteKey(H, path)
        except FileNotFoundError:
            pass

    delete_tree(rf"Software\Classes\{prog_id}")
    delete_tree(rf"Software\Classes\Applications\{exe_name}")
    delete_tree(caps.rsplit("\\", 1)[0] if caps.endswith("Capabilities") else caps)
    for path, name in ((r"Software\Classes\.pdf\OpenWithProgids", prog_id),
                       (r"Software\RegisteredApplications", app_name)):
        try:
            with winreg.OpenKey(H, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except FileNotFoundError:
            pass
    notify()


def is_registered(exe: str, prog_id: str = PROG_ID) -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{prog_id}\shell\open\command") as k:
            return winreg.QueryValueEx(k, "")[0].lower().startswith(f'"{exe.lower()}"')
    except OSError:
        return False


def notify():
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    except Exception:
        pass


def open_settings(app_name: str = APP_NAME):
    import os
    import urllib.parse
    try:
        os.startfile("ms-settings:defaultapps?registeredAppUser=" + urllib.parse.quote(app_name))
    except OSError:
        os.startfile("ms-settings:defaultapps")
