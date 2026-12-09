"""Genera file_version.txt (propiedades del .exe en Windows) a partir de version.py."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(ROOT, "version.py"), encoding="utf-8").read()
ver = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', src).group(1)
nums = [int(n) for n in re.findall(r"\d+", ver)][:4]
nums += [0] * (4 - len(nums))
t = tuple(nums)

TEMPLATE = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('0C0A04B0', [
      StringStruct('CompanyName', 'PDF Ligero'),
      StringStruct('FileDescription', 'PDF Ligero - visor, editor e impresion avanzada de PDF'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'PDFLigero'),
      StringStruct('OriginalFilename', 'PDFLigero.exe'),
      StringStruct('ProductName', 'PDF Ligero'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [0x0C0A, 1200])])
  ]
)
"""
with open(os.path.join(ROOT, "file_version.txt"), "w", encoding="utf-8") as f:
    f.write(TEMPLATE)
print(ver)
sys.exit(0)
