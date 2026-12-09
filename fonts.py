"""Gestión de tipografías: fuentes de Windows, fuentes descargadas (Google Fonts),
fuentes incrustadas en el PDF y equivalencias para editar texto."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

import pymupdf as fitz

USER_AGENT = "PDFLigero/1.0"   # con este agente Google Fonts sirve archivos .ttf
FONT_DIRS_SYS = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")]

STYLE_WORDS = {"bold", "italic", "oblique", "regular", "normal", "book", "roman", "semibold", "demibold",
               "light", "medium", "black", "heavy", "thin", "extralight", "extrabold", "ultrabold",
               "condensed", "narrow", "semilight", "it", "bd", "bi", "bolditalic", "boldoblique",
               "mt", "ps", "psmt", "std", "pro", "lt", "semi", "demi", "extra", "ultra", "variable", "vf"}


def data_dir() -> str:
    # PDFLIGERO_DATA permite a la autoprueba usar una carpeta temporal
    d = os.environ.get("PDFLIGERO_DATA") or os.path.join(
        os.environ.get("APPDATA", os.path.expanduser("~")), "PDFLigero")
    os.makedirs(d, exist_ok=True)
    return d


def fonts_dir() -> str:
    d = os.path.join(data_dir(), "fonts")
    os.makedirs(d, exist_ok=True)
    return d


EXACT_DROP = {"bold", "italic", "oblique", "regular", "normal", "mt", "ps", "psmt", "bolditalic",
              "boldoblique", "it", "bd", "bi", "negrita", "cursiva"}


def norm(name: str, loose: bool = False) -> str:
    """'ABCDEF+Arial-BoldItalicMT' -> 'arial'. loose=True quita también pesos (light, black…)."""
    name = name.split("+", 1)[-1]
    name = re.sub(r"[,\-_ ]+", " ", name)
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    drop = STYLE_WORDS if loose else EXACT_DROP
    words = [w for w in name.lower().split() if w not in drop]
    s = "".join(words)
    for suf in ("psmt", "mt", "ps"):
        if s.endswith(suf) and len(s) > len(suf) + 2:
            s = s[: -len(suf)]
    return s


def style_of(name: str, flags: int = 0) -> tuple[bool, bool]:
    n = name.lower()
    bold = bool(flags & 16) or any(k in n for k in ("bold", "black", "heavy", "semibold", "demi")) \
        or bool(re.search(r"(^|[^a-z])bd($|[^a-z])", n))
    italic = bool(flags & 2) or "italic" in n or "oblique" in n or n.endswith("-it") or n.endswith(",italic")
    return bold, italic


def read_font_names(path: str) -> list[dict]:
    """Lee familia, estilo y nombre PostScript de un .ttf/.otf/.ttc (tabla 'name')."""
    import struct
    data = open(path, "rb").read()
    offsets = [0]
    if data[:4] == b"ttcf":
        n = struct.unpack(">I", data[8:12])[0]
        offsets = list(struct.unpack(f">{n}I", data[12:12 + 4 * n]))
    out = []
    for off in offsets:
        num = struct.unpack(">H", data[off + 4:off + 6])[0]
        name_off = None
        for t in range(num):
            rec = data[off + 12 + 16 * t: off + 28 + 16 * t]
            if rec[:4] == b"name":
                name_off = struct.unpack(">I", rec[8:12])[0]
        if name_off is None:
            continue
        _, count, str_off = struct.unpack(">HHH", data[name_off:name_off + 6])
        names = {}
        for r in range(count):
            pid, eid, lid, nid, ln, o = struct.unpack(">6H", data[name_off + 6 + 12 * r: name_off + 18 + 12 * r])
            raw = data[name_off + str_off + o: name_off + str_off + o + ln]
            if pid == 3 or pid == 0:
                txt = raw.decode("utf-16-be", "ignore")
            else:
                txt = raw.decode("latin-1", "ignore")
            # preferir inglés (0x409) en Windows
            if nid not in names or (pid == 3 and lid == 0x409):
                names[nid] = txt
        family = names.get(16) or names.get(1) or os.path.splitext(os.path.basename(path))[0]
        sub = names.get(17) or names.get(2) or "Regular"
        bold, italic = style_of(sub)
        out.append({"family": family.strip(), "style": sub.strip(), "bold": bold, "italic": italic,
                    "postscript": names.get(6, ""), "full": names.get(4, "")})
    return out


class FontFace:
    __slots__ = ("family", "bold", "italic", "path", "index", "source")

    def __init__(self, family, bold, italic, path, index=0, source="system"):
        self.family, self.bold, self.italic = family, bold, italic
        self.path, self.index, self.source = path, index, source

    def __repr__(self):
        return f"<{self.family} b={self.bold} i={self.italic} {os.path.basename(self.path)}>"


class FontManager:
    """Índice de fuentes disponibles para escribir en el PDF."""

    def __init__(self):
        self.faces: list[FontFace] = []
        self.by_family: dict[str, list[FontFace]] = {}
        self._gf_list = None
        self.reload()

    # ------------------------------------------------------------- índice
    def reload(self):
        self.faces = []
        self._scan_registry()
        self._scan_downloaded()
        self.by_family = {}
        self.by_loose = {}
        for f in self.faces:
            self.by_family.setdefault(norm(f.family), []).append(f)
            self.by_loose.setdefault(norm(f.family, True), []).append(f)

    def _scan_registry(self):
        if sys.platform != "win32":
            return
        import winreg
        keys = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")]
        for hive, path in keys:
            try:
                k = winreg.OpenKey(hive, path)
            except OSError:
                continue
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if not isinstance(value, str):
                    continue
                low = value.lower()
                if not low.endswith((".ttf", ".otf", ".ttc")):
                    continue
                file = value if os.path.isabs(value) else os.path.join(FONT_DIRS_SYS[0], value)
                if not os.path.exists(file):
                    continue
                clean = re.sub(r"\s*\((TrueType|OpenType|All res)\)\s*$", "", name, flags=re.I)
                parts = [p.strip() for p in clean.split("&")]
                for idx, part in enumerate(parts):
                    if idx > 0:  # en .ttc solo se puede usar la primera cara
                        break
                    bold, italic = style_of(part)
                    fam = re.sub(r"\b(Bold|Italic|Oblique|Regular|Negrita|Cursiva)\b", "", part, flags=re.I).strip()
                    fam = re.sub(r"\s+", " ", fam)
                    self.faces.append(FontFace(fam or part, bold, italic, file,
                                               idx if low.endswith(".ttc") else 0, "system"))

    def _scan_downloaded(self):
        meta_path = os.path.join(fonts_dir(), "index.json")
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
        except Exception:
            meta = []
        for m in meta:
            p = os.path.join(fonts_dir(), m["file"])
            if os.path.exists(p):
                self.faces.append(FontFace(m["family"], m["bold"], m["italic"], p, 0, m.get("source", "google")))

    def families(self) -> list[str]:
        seen = {}
        for f in self.faces:
            seen.setdefault(f.family, None)
        return sorted(seen, key=str.lower)

    def find(self, family: str, bold=False, italic=False) -> FontFace | None:
        cands = self.by_family.get(norm(family)) or self.by_loose.get(norm(family, True))
        if not cands:
            return None
        def score(f):
            return (f.bold == bold) * 2 + (f.italic == italic)
        return max(cands, key=score)

    # ------------------------------------------------------------- PDF
    @staticmethod
    def base14_for(flags: int, name: str, bold: bool, italic: bool) -> str:
        n = name.lower()
        mono = bool(flags & 8) or "courier" in n or "mono" in n or "consol" in n
        serif = bool(flags & 4) or any(k in n for k in ("times", "roman", "serif", "georgia", "garamond",
                                                        "book", "cambria", "palatino"))
        if "sans" in n:
            serif = False
        if mono:
            base = {(0, 0): "cour", (1, 0): "cobo", (0, 1): "coit", (1, 1): "cobi"}
        elif serif:
            base = {(0, 0): "tiro", (1, 0): "tibo", (0, 1): "tiit", (1, 1): "tibi"}
        else:
            base = {(0, 0): "helv", (1, 0): "hebo", (0, 1): "heit", (1, 1): "hebi"}
        return base[(int(bold), int(italic))]

    @staticmethod
    def embedded_font(doc, page, font_name: str):
        """Devuelve (buffer, es_subconjunto) de la fuente incrustada que usa ese nombre."""
        target = font_name.split("+", 1)[-1]
        for xref, ext, ftype, basefont, refname, enc in page.get_fonts(full=False):
            bf = basefont.split("+", 1)[-1]
            if bf == target or norm(bf) == norm(target) and style_of(bf) == style_of(target):
                if ext in ("n/a", "", None) or ftype == "Type3":
                    return None, False
                try:
                    _, ext2, _, buf = doc.extract_font(xref)
                except Exception:
                    return None, False
                if not buf:
                    return None, False
                return buf, "+" in basefont
        return None, False

    def resolve(self, doc, page, font_name: str, flags: int, text: str,
                want_family: str | None = None, bold=None, italic=None) -> dict:
        """Decide con qué fuente escribir 'text'. Devuelve dict con
        kind: embedded|system|google|base14, label, y datos para insert_font."""
        b0, i0 = style_of(font_name, flags)
        bold = b0 if bold is None else bold
        italic = i0 if italic is None else italic
        chars = {ord(c) for c in text if not c.isspace()}

        def covers(font: fitz.Font) -> bool:
            try:
                return all(font.has_glyph(c) for c in chars)
            except Exception:
                return False

        if want_family is None or want_family == "__original__":
            # 1) la fuente incrustada, si tiene todos los caracteres y el estilo no cambió
            if (bold, italic) == (b0, i0):
                buf, subset = self.embedded_font(doc, page, font_name)
                if buf:
                    try:
                        f = fitz.Font(fontbuffer=buf)
                        if covers(f):
                            return {"kind": "embedded", "buffer": buf,
                                    "label": f"{font_name.split('+', 1)[-1]} (incrustada)"}
                    except Exception:
                        pass
            want_family = font_name
        # 2) fuente instalada o descargada con el mismo nombre
        face = self.find(want_family, bold, italic)
        if face:
            try:
                if covers(fitz.Font(fontfile=face.path)):
                    return {"kind": face.source, "file": face.path, "index": face.index,
                            "label": f"{face.family}{' negrita' if face.bold else ''}{' cursiva' if face.italic else ''}"}
            except Exception:
                pass
        # 3) estándar del PDF con aspecto parecido
        b14 = self.base14_for(flags, want_family, bold, italic)
        missing = [chr(c) for c in chars if not fitz.Font(b14).has_glyph(c)]
        if missing:
            # Helvetica no cubre algunos símbolos: usar Arial/Segoe del sistema si existe
            for fam in ("Arial", "Segoe UI", "Calibri"):
                face = self.find(fam, bold, italic)
                if face:
                    return {"kind": "system", "file": face.path, "index": face.index,
                            "label": f"{face.family} (sustituta)"}
        std = {"helv": "helvetica", "hebo": "helvetica", "heit": "helvetica", "hebi": "helvetica",
               "tiro": "times", "tibo": "times", "tiit": "times", "tibi": "times",
               "cour": "courier", "cobo": "courier", "coit": "courier", "cobi": "courier"}[b14]
        if norm(want_family, True).startswith(std):
            return {"kind": "base14", "name": b14, "label": f"{want_family.split('+')[-1]} (estándar PDF)"}
        return {"kind": "base14", "name": b14, "label": f"{b14} (estándar PDF, sustituta)"}

    @staticmethod
    def install_in_page(page, spec: dict) -> str:
        """Registra la fuente en la página y devuelve el nombre de recurso a usar."""
        if spec["kind"] == "base14":
            return spec["name"]
        key = "PL" + format(abs(hash(spec.get("file") or spec.get("buffer", b"")[:4096])) % 10 ** 8, "x")
        if spec["kind"] == "embedded":
            page.insert_font(fontname=key, fontbuffer=spec["buffer"])
        else:
            page.insert_font(fontname=key, fontfile=spec["file"])
        return key

    # ------------------------------------------------------------- Google Fonts
    def google_list(self, force=False) -> list[dict]:
        """Lista de familias de Google Fonts (cacheada 7 días)."""
        cache = os.path.join(data_dir(), "google_fonts.json")
        if not force and self._gf_list is not None:
            return self._gf_list
        if not force and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 7 * 86400:
            try:
                self._gf_list = json.load(open(cache, encoding="utf-8"))
                return self._gf_list
            except Exception:
                pass
        req = urllib.request.Request("https://fonts.google.com/metadata/fonts", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as r:
            txt = r.read().decode("utf-8")
        data = json.loads(txt[txt.index("{"):])
        out = [{"family": f["family"], "category": f.get("category", ""), "popularity": f.get("popularity", 0),
                "styles": sorted(f.get("fonts", {}).keys())} for f in data["familyMetadataList"]]
        json.dump(out, open(cache, "w", encoding="utf-8"))
        self._gf_list = out
        return out

    def google_download(self, family: str) -> list[str]:
        """Descarga regular, negrita, cursiva y negrita cursiva (las que existan)."""
        q = urllib.parse.quote_plus(family)
        url = f"https://fonts.googleapis.com/css?family={q}:400,700,400italic,700italic"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as r:
            css = r.read().decode("utf-8")
        blocks = re.findall(r"@font-face\s*{(.*?)}", css, re.S)
        meta_path = os.path.join(fonts_dir(), "index.json")
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
        except Exception:
            meta = []
        meta = [m for m in meta if m["family"] != family]
        saved = []
        safe = re.sub(r"[^A-Za-z0-9]+", "", family)
        for b in blocks:
            m = re.search(r"url\((https://fonts\.gstatic\.com/[^)]+\.ttf)\)", b)
            if not m:
                continue
            weight = int(re.search(r"font-weight:\s*(\d+)", b).group(1))
            italic = "italic" in re.search(r"font-style:\s*(\w+)", b).group(1)
            bold = weight >= 600
            fname = f"{safe}-{'B' if bold else 'R'}{'I' if italic else ''}.ttf"
            if fname in [s["file"] for s in meta]:
                continue
            req = urllib.request.Request(m.group(1), headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            fitz.Font(fontbuffer=data)  # valida que es una fuente
            with open(os.path.join(fonts_dir(), fname), "wb") as f:
                f.write(data)
            meta.append({"family": family, "bold": bold, "italic": italic, "file": fname})
            saved.append(os.path.join(fonts_dir(), fname))
        json.dump(meta, open(meta_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        self.reload()
        return saved

    # ------------------------------------------------------------- fuentes propias
    def import_files(self, paths: list[str]) -> list[str]:
        """Copia .ttf/.otf a la carpeta de la app y los registra. Devuelve las familias añadidas."""
        import shutil
        meta_path = os.path.join(fonts_dir(), "index.json")
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
        except Exception:
            meta = []
        added = []
        for p in paths:
            if not p.lower().endswith((".ttf", ".otf")):
                raise ValueError(f"{os.path.basename(p)}: solo se admiten archivos .ttf u .otf")
            fitz.Font(fontfile=p)  # valida
            info = read_font_names(p)[0]
            fname = os.path.basename(p)
            dest = os.path.join(fonts_dir(), fname)
            if os.path.abspath(dest) != os.path.abspath(p):
                shutil.copyfile(p, dest)
            meta = [m for m in meta if m["file"] != fname]
            meta.append({"family": info["family"], "bold": info["bold"], "italic": info["italic"],
                         "file": fname, "source": "local", "postscript": info["postscript"]})
            added.append(info["family"])
        json.dump(meta, open(meta_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        self.reload()
        return sorted(set(added))

    def availability(self, pdf_font: str, flags: int = 0, doc=None, page=None) -> dict:
        """¿Tenemos la tipografía que usa el PDF?
        status: installed|downloaded|local|embedded|standard|google|missing"""
        bold, italic = style_of(pdf_font, flags)
        clean = pdf_font.split("+", 1)[-1]
        face = self.find(clean, bold, italic)
        if face:
            st = {"system": "installed", "google": "downloaded"}.get(face.source, face.source)
            return {"status": st, "face": face, "name": clean}
        n = norm(clean, True)
        if n.startswith(("helvetica", "times", "courier", "symbol", "zapfdingbats")):
            return {"status": "standard", "name": clean}
        if doc is not None and page is not None:
            buf, subset = self.embedded_font(doc, page, pdf_font)
            if buf and not subset:
                try:
                    if fitz.Font(fontbuffer=buf).has_glyph(ord("a")):
                        return {"status": "embedded", "name": clean,
                                "google": self.google_name(clean, network=False)}
                except Exception:
                    pass
        g = self.google_name(clean, network=False)
        if g:
            return {"status": "google", "google": g, "name": clean}
        return {"status": "missing", "name": clean}

    def google_has(self, family: str) -> bool:
        try:
            lst = self.google_list()
        except Exception:
            return False
        n = norm(family)
        return any(norm(f["family"]) == n for f in lst)

    def google_name(self, family: str, network: bool = True) -> str | None:
        if not network and self._gf_list is None:
            cache = os.path.join(data_dir(), "google_fonts.json")
            if not os.path.exists(cache):
                return None
        try:
            lst = self.google_list()
        except Exception:
            return None
        n = norm(family)
        for f in lst:
            if norm(f["family"]) == n:
                return f["family"]
        nl = norm(family, True)   # «Montserrat-SemiBold» -> Montserrat
        for f in lst:
            if norm(f["family"], True) == nl:
                return f["family"]
        return None


def document_fonts(doc) -> list[dict]:
    """Fuentes usadas en el documento con su estado."""
    seen = {}
    for pno in range(len(doc)):
        for xref, ext, ftype, basefont, refname, enc in doc.get_page_fonts(pno):
            key = basefont or refname
            if key in seen:
                seen[key]["pages"].add(pno + 1)
                continue
            seen[key] = {"name": basefont.split("+", 1)[-1] if basefont else refname,
                         "subset": "+" in (basefont or ""), "type": ftype,
                         "embedded": ext not in ("n/a", "", None), "pages": {pno + 1}, "xref": xref}
    return sorted(seen.values(), key=lambda d: d["name"].lower())
