"""Comprueba si hay una versión nueva del motor PDF (PyMuPDF) en PyPI.
Si la hay: actualiza requirements.txt, sube la versión de la app y lo indica a GitHub Actions."""
import json
import os
import re
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = os.path.join(ROOT, "requirements.txt")
VER = os.path.join(ROOT, "version.py")


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))


def output(**kw):
    path = os.environ.get("GITHUB_OUTPUT")
    lines = [f"{k}={v}" for k, v in kw.items()]
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


req = open(REQ, encoding="utf-8").read()
m = re.search(r"(?im)^pymupdf==([\d.]+)\s*$", req)
current = m.group(1)
with urllib.request.urlopen("https://pypi.org/pypi/pymupdf/json", timeout=30) as r:
    data = json.load(r)


def usable(v):
    """Versión estable con ruedas para Windows."""
    if re.search(r"[a-z]", v):  # rc, b, dev…
        return False
    return any("win_amd64" in f["filename"] and not f.get("yanked") for f in data["releases"].get(v, []))


cands = [v for v in data["releases"] if usable(v)]
major = vtuple(current)[0]
same_major = [v for v in cands if vtuple(v)[0] == major]
newer_major = [v for v in cands if vtuple(v)[0] > major]
latest = max(same_major, key=vtuple) if same_major else current
major_avail = max(newer_major, key=vtuple) if newer_major else ""

if vtuple(latest) <= vtuple(current):
    # Las versiones mayores pueden cambiar la API: se avisa, no se publican solas
    output(changed="false", engine=current, major_available=major_avail)
    raise SystemExit(0)

req = re.sub(r"(?im)^pymupdf==[\d.]+\s*$", f"pymupdf=={latest}", req)
open(REQ, "w", encoding="utf-8").write(req)

src = open(VER, encoding="utf-8").read()
app = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', src).group(1)
parts = [int(x) for x in app.split(".")]
while len(parts) < 3:
    parts.append(0)
parts[2] += 1
new = ".".join(map(str, parts))
src = re.sub(r'APP_VERSION\s*=\s*"[^"]+"', f'APP_VERSION = "{new}"', src)
open(VER, "w", encoding="utf-8").write(src)
output(changed="true", engine=latest, version=new, major_available=major_avail)
