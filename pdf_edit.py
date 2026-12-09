"""Edición real del contenido del PDF: localizar párrafos, sustituir texto conservando
la tipografía, insertar texto nuevo y convertir texto reconocido por OCR."""
from __future__ import annotations

import difflib
import math
import re
import statistics

import pymupdf as fitz

from fonts import FontManager, style_of


def int_to_rgb(c: int) -> tuple[float, float, float]:
    return ((c >> 16) & 255) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0


def dir_to_rotate(d) -> int:
    ang = math.degrees(math.atan2(-d[1], d[0]))
    return int(round(ang / 90.0)) * 90 % 360


def _is_garbled(text: str) -> bool:
    """Texto sin mapa de caracteres (fuentes Type3 o sin ToUnicode): no se puede editar bien."""
    if not text:
        return False
    bad = sum(1 for c in text if c == "\ufffd" or 0xE000 <= ord(c) <= 0xF8FF or (ord(c) < 32 and c not in "\t\n"))
    return bad / max(1, len(text)) > 0.2


def _line_data(l) -> dict:
    """Texto de una línea con el estilo de cada carácter."""
    spans = [s for s in l["spans"] if s["text"]]
    text = ""
    styles = []          # índice de estilo por carácter
    style_list = []      # (font, flags, size, color)
    for s in spans:
        st = (s["font"], s["flags"], round(s["size"], 2), s["color"])
        if st not in style_list:
            style_list.append(st)
        k = style_list.index(st)
        t = s["text"].replace("\xa0", " ")
        text += t
        styles += [k] * len(t)
    # quitar espacios finales
    while text.endswith(" "):
        text = text[:-1]
        styles.pop()
    o = spans[0]["origin"] if spans else (l["bbox"][0], l["bbox"][3])
    return {"text": text, "styles": styles, "style_list": style_list, "origin": fitz.Point(o),
            "bbox": fitz.Rect(l["bbox"]), "dir": tuple(l["dir"]), "spans": spans}


def find_block(page, pt: fitz.Point, mode: str = "block") -> dict | None:
    """Busca el párrafo (o línea) bajo el punto. pt en coordenadas sin rotar."""
    d = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_PRESERVE_LIGATURES)
    best = None
    for b in d["blocks"]:
        if b.get("type", 0) != 0:
            continue
        lines = [l for l in b["lines"] if any(s["text"].strip() for s in l["spans"])]
        if not lines:
            continue
        for l in lines:
            if (fitz.Rect(l["bbox"]) + (-2, -2, 2, 2)).contains(pt):
                if mode == "line" or len(lines) > 25:
                    best = (b, [l])
                else:
                    best = (b, lines)
                break
        if best:
            break
    if not best:
        return None
    b, lines = best
    ld = [_line_data(l) for l in lines]
    spans = [s for l in lines for s in l["spans"] if s["text"].strip()]
    main = max(spans, key=lambda s: len(s["text"]))
    rect = fitz.Rect(lines[0]["bbox"])
    for l in lines[1:]:
        rect |= fitz.Rect(l["bbox"])
    text = "\n".join(x["text"] for x in ld)
    size = main["size"]
    gap = None
    if len(ld) > 1:
        dx, dy = ld[0]["dir"]
        perp = (-dy, dx)
        gaps = [(ld[i + 1]["origin"].x - ld[i]["origin"].x) * perp[0] + (ld[i + 1]["origin"].y - ld[i]["origin"].y) * perp[1]
                for i in range(len(ld) - 1)]
        gaps = [g for g in gaps if g > 0.5]
        if gaps:
            gap = statistics.median(gaps)
    # alineación
    align = 0
    if len(lines) > 1:
        x0s = [l["bbox"][0] for l in lines]
        x1s = [l["bbox"][2] for l in lines]
        cs = [(a + c) / 2 for a, c in zip(x0s, x1s)]
        if max(x0s) - min(x0s) < 2:
            align = 3 if len(lines) > 2 and max(x1s[:-1]) - min(x1s[:-1]) < 2 else 0
        elif max(cs) - min(cs) < 3:
            align = 1
        elif max(x1s) - min(x1s) < 2:
            align = 2
    bold, italic = style_of(main["font"], main["flags"])
    fonts = []
    for x in ld:
        for st in x["style_list"]:
            if st[0] not in [f[0] for f in fonts]:
                fonts.append((st[0], st[1]))
    return {
        "rect": rect, "text": text, "lines": ld, "font": main["font"], "size": size, "flags": main["flags"],
        "color": int_to_rgb(main["color"]), "bold": bold, "italic": italic,
        "rotate": dir_to_rotate(lines[0]["dir"]), "gap": gap or size * 1.2,
        "lineheight": (gap / size) if gap else None, "align": align,
        "line_rects": [x["bbox"] for x in ld], "multiline": len(lines) > 1,
        "fonts": fonts, "garbled": _is_garbled(text),
    }


def join_wrapped(info: dict) -> str:
    """Une líneas partidas por el ajuste automático (para el modo «reajustar párrafo»)."""
    ld = info["lines"]
    texts = [x["text"] for x in ld]
    text = texts[0] if texts else ""
    for i in range(1, len(texts)):
        prev_w = ld[i - 1]["bbox"].width
        wrapped = prev_w >= 0.72 * info["rect"].width and not texts[i - 1].endswith((".", ":", ";"))
        if texts[i - 1].endswith("-") and wrapped:
            text = text[:-1] + texts[i].lstrip()
        else:
            text += (" " if wrapped else "\n") + texts[i].lstrip()
    return text


def _font_obj(spec: dict) -> fitz.Font:
    if spec["kind"] == "base14":
        return fitz.Font(spec["name"])
    if spec["kind"] == "embedded":
        return fitz.Font(fontbuffer=spec["buffer"])
    return fitz.Font(fontfile=spec["file"])


def remove_text(page, rects):
    for r in rects:
        h = r.height
        page.add_redact_annot(fitz.Rect(r.x0 - 0.5, r.y0 + h * 0.18, r.x1 + 0.5, r.y1 - h * 0.18), fill=False)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                          graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                          text=fitz.PDF_REDACT_TEXT_REMOVE)


def write_text(page, rect: fitz.Rect, text: str, spec: dict, size: float, color, align: int = 0,
               rotate: int = 0, lineheight: float | None = None, render_mode: int = 0,
               allow_widen: bool = True) -> fitz.Rect:
    """Escribe texto con ajuste automático del recuadro. Devuelve el recuadro usado."""
    fontname = FontManager.install_in_page(page, spec)
    font = _font_obj(spec)
    rect = fitz.Rect(rect)
    pr = page.mediabox if page.rotation else page.rect
    # ensanchar si hay una línea más larga que el recuadro (solo texto horizontal)
    if allow_widen and rotate in (0, 180):
        need = max((font.text_length(l, fontsize=size) for l in text.split("\n")), default=0) + size * 0.3
        if need > rect.width:
            if align == 1:
                grow = (need - rect.width) / 2
                rect.x0 = max(pr.x0 + 2, rect.x0 - grow)
                rect.x1 = min(pr.x1 - 2, rect.x1 + grow)
            elif align == 2:
                rect.x0 = max(pr.x0 + 2, rect.x1 - need)
            else:
                rect.x1 = min(pr.x1 - 2, rect.x0 + need)
    kw = dict(fontname=fontname, fontsize=size, color=color, align=align, rotate=rotate,
              render_mode=render_mode)
    if lineheight:
        kw["lineheight"] = lineheight
    for _ in range(40):
        shape = page.new_shape()
        rc = shape.insert_textbox(rect, text, **kw)
        if rc >= 0:
            shape.commit()
            return rect
        grow = -rc + 1
        if rotate == 0:
            rect.y1 += grow
        elif rotate == 180:
            rect.y0 -= grow
        elif rotate == 90:
            rect.x1 += grow
        else:
            rect.x0 -= grow
    # último recurso: reducir tamaño
    kw["fontsize"] = size * 0.8
    shape = page.new_shape()
    shape.insert_textbox(rect, text, **kw)
    shape.commit()
    return rect


def replace_block(page, info: dict, new_text: str, spec: dict, size: float, color, align: int):
    remove_text(page, info["line_rects"])
    if not new_text.strip():
        return None
    rect = fitz.Rect(info["rect"])
    return write_text(page, rect + (0, 0, 0, size * 0.25), new_text, spec, size, color, align,
                      info["rotate"], info.get("lineheight"), allow_widen=not info.get("multiline"))


class FontCache:
    """Resuelve e instala una vez por página cada tipografía necesaria."""

    def __init__(self, fm: FontManager, doc, page):
        self.fm, self.doc, self.page = fm, doc, page
        self.cache = {}
        self.substitutes = []

    def get(self, font_name, flags, text, want=None, bold=None, italic=None):
        key = (font_name, flags, want, bold, italic)
        if key not in self.cache:
            spec = self.fm.resolve(self.doc, self.page, font_name, flags, text, want_family=want,
                                   bold=bold, italic=italic)
            if "sustituta" in spec["label"]:
                self.substitutes.append((font_name.split("+", 1)[-1], spec["label"]))
            ref = FontManager.install_in_page(self.page, spec)
            self.cache[key] = (spec, ref, _font_obj(spec))
        return self.cache[key]

    def cache_font(self, ref):
        for spec, r, fobj in self.cache.values():
            if r == ref:
                return fobj
        return fitz.Font("helv")


def _char_styles(orig: dict, new_text: str) -> list[int]:
    """Asigna a cada carácter nuevo el estilo del carácter original del que procede."""
    if not orig["styles"]:
        return [0] * len(new_text)
    sm = difflib.SequenceMatcher(None, orig["text"], new_text, autojunk=False)
    out = [0] * len(new_text)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        for k in range(j1, j2):
            if tag == "equal":
                out[k] = orig["styles"][i1 + (k - j1)]
            elif tag == "replace":
                out[k] = orig["styles"][min(i1 + (k - j1), i2 - 1)]
            else:  # insert: hereda el estilo del carácter anterior
                idx = i1 - 1 if i1 > 0 else 0
                out[k] = orig["styles"][min(idx, len(orig["styles"]) - 1)]
    return out


def edit_lines(page, info: dict, new_text: str, fm: FontManager, doc, override: dict | None = None):
    """Edita un bloque línea a línea sin mover lo que no cambia.
    override: {"family","bold","italic","size","color"} si el usuario cambió el formato.
    Devuelve la lista de tipografías sustituidas."""
    orig = info["lines"]
    new = new_text.split("\n")
    dx, dy = orig[0]["dir"]
    perp = (-dy, dx)
    rot = info["rotate"]
    fc = FontCache(fm, doc, page)
    # qué líneas hay que reescribir
    todo = []
    for i in range(max(len(orig), len(new))):
        o = orig[i] if i < len(orig) else None
        n = new[i] if i < len(new) else None
        if override is None and o is not None and n is not None and n == o["text"]:
            continue
        todo.append((i, o, n))
    if not todo:
        return []
    remove_text(page, [o["bbox"] for _, o, _ in todo if o is not None])
    last = orig[-1]
    for i, o, n in todo:
        if not n or not n.strip():
            continue
        ref_line = o or last
        if o is not None:
            origin = fitz.Point(o["origin"])
        else:
            k = i - (len(orig) - 1)
            origin = fitz.Point(last["origin"].x + perp[0] * info["gap"] * k,
                                last["origin"].y + perp[1] * info["gap"] * k)
        # tramos de estilo
        runs = []
        if override is not None:
            runs = [(n, None)]
        else:
            st = _char_styles(ref_line, n) if o is not None else [ref_line["styles"][-1] if ref_line["styles"] else 0] * len(n)
            cur, buf = None, ""
            for ch, k in zip(n, st):
                if k != cur and buf:
                    runs.append((buf, cur))
                    buf = ""
                cur = k
                buf += ch
            if buf:
                runs.append((buf, cur))
        # preparar fuentes y medir
        prepared = []
        total = 0.0
        for text, k in runs:
            if override is not None:
                fam = override["family"]
                base = info["font"] if fam is None else fam
                spec, ref, fobj = fc.get(base, info["flags"], n, want=fam, bold=override["bold"],
                                         italic=override["italic"])
                size, color = override["size"], override["color"]
            else:
                fname, flags, size, col = ref_line["style_list"][k]
                spec, ref, fobj = fc.get(fname, flags, "".join(t for t, kk in runs if kk == k))
                color = int_to_rgb(col)
            w = fobj.text_length(text, fontsize=size)
            prepared.append((text, ref, size, color, w))
            total += w
        # alineación: conservar el anclaje del original
        per_space = 0.0
        if o is not None:
            ow = o["bbox"].width if rot in (0, 180) else o["bbox"].height
            align = info["align"]
            shift = (ow - total) / 2 if align == 1 else (ow - total) if align == 2 else 0
            origin = fitz.Point(origin.x + dx * shift, origin.y + dy * shift)
            # párrafo justificado: repartir el espacio sobrante entre palabras (salvo la última línea)
            if align == 3 and i < len(orig) - 1:
                n_sp = n.strip().count(" ")
                extra = ow - total
                if n_sp and -0.35 * ow < extra < 0.35 * ow:
                    per_space = extra / n_sp
        p = fitz.Point(origin)
        lead = len(n) - len(n.lstrip(" "))
        pos = 0
        for text, ref, size, color, w in prepared:
            if per_space == 0.0:
                page.insert_text(p, text, fontname=ref, fontsize=size, color=color, rotate=rot)
                p = fitz.Point(p.x + dx * w, p.y + dy * w)
                pos += len(text)
                continue
            fobj = fc.cache_font(ref)
            for piece in re.split(r"( )", text):
                if not piece:
                    continue
                pw = fobj.text_length(piece, fontsize=size)
                if piece == " ":
                    if pos >= lead:
                        pw += per_space
                else:
                    page.insert_text(p, piece, fontname=ref, fontsize=size, color=color, rotate=rot)
                p = fitz.Point(p.x + dx * pw, p.y + dy * pw)
                pos += len(piece)
    return fc.substitutes


def fonts_needed(info: dict) -> list[tuple[str, int]]:
    return list(info.get("fonts", []))


def background_color(page, clip: fitz.Rect) -> tuple[float, float, float]:
    """Color dominante del borde de una zona (para tapar texto de imágenes)."""
    pix = page.get_pixmap(matrix=fitz.Matrix(0.5, 0.5), clip=clip, colorspace=fitz.csRGB, alpha=False)
    w, h, n = pix.width, pix.height, pix.n
    s = pix.samples
    pts = []
    for x in range(0, w, max(1, w // 40)):
        for y in (0, h - 1):
            i = (y * pix.stride) + x * n
            pts.append(tuple(s[i:i + 3]))
    for y in range(0, h, max(1, h // 40)):
        for x in (0, w - 1):
            i = (y * pix.stride) + x * n
            pts.append(tuple(s[i:i + 3]))
    if not pts:
        return (1, 1, 1)
    # cuantizar y tomar el más frecuente
    buckets = {}
    for p in pts:
        k = tuple(v // 16 for v in p)
        buckets.setdefault(k, []).append(p)
    top = max(buckets.values(), key=len)
    return tuple(sum(c[i] for c in top) / len(top) / 255.0 for i in range(3))


def fit_size(font: fitz.Font, text: str, w: float, h: float) -> float:
    size = h * 0.82
    tl = font.text_length(text, fontsize=size)
    if tl > w and tl > 0:
        size *= w / tl
    return max(3.0, size)


def ocr_lines_to_text(page, clip_rot: fitz.Rect, lines, spec: dict, color=(0, 0, 0),
                      cover: bool = True, invisible: bool = False):
    """Convierte líneas OCR (coords de page.rect) en texto real del PDF."""
    derot = page.derotation_matrix
    rot = page.rotation
    font = _font_obj(spec)
    if cover and not invisible:
        bg = background_color(page, clip_rot)
        ur = fitz.Rect(clip_rot) * derot
        ur.normalize()
        page.draw_rect(ur, color=None, fill=bg, overlay=True)
    fontname = FontManager.install_in_page(page, spec)
    for text, lrect, words in lines:
        if invisible:
            items = words
        else:
            items = [(text, lrect)]
        for t, r in items:
            if not t.strip():
                continue
            size = fit_size(font, t, r.width, r.height)
            ur = fitz.Rect(r) * derot
            ur.normalize()
            box = ur + (-1, -size * 0.35, size * 2, size * 0.6) if rot in (0, 180) else ur + (-size * 0.6, -1, size * 0.6, size * 2)
            shape = page.new_shape()
            rc = shape.insert_textbox(box, t, fontname=fontname, fontsize=size, color=color, rotate=rot,
                                      render_mode=3 if invisible else 0)
            if rc < 0:
                shape = page.new_shape()
                shape.insert_textbox(box + (0, 0, size * 4, size), t, fontname=fontname, fontsize=size * 0.9,
                                     color=color, rotate=rot, render_mode=3 if invisible else 0)
            shape.commit()


def make_searchable(doc, page_indexes, spec, progress=None, lang="es-ES"):
    """Añade una capa de texto invisible (OCR) a las páginas sin texto."""
    from ocr import ocr_region, page_has_text
    done = 0
    for k, i in enumerate(page_indexes):
        if progress and not progress(k, len(page_indexes)):
            break
        page = doc[i]
        if page_has_text(page):
            continue
        lines = ocr_region(page, None, 300, lang)
        if lines:
            ocr_lines_to_text(page, page.rect, lines, spec, cover=False, invisible=True)
            done += 1
    return done
