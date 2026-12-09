"""Edición real del contenido del PDF: localizar párrafos, sustituir texto conservando
la tipografía, insertar texto nuevo y convertir texto reconocido por OCR."""
from __future__ import annotations

import math
import statistics

import pymupdf as fitz

from fonts import FontManager, style_of


def int_to_rgb(c: int) -> tuple[float, float, float]:
    return ((c >> 16) & 255) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0


def dir_to_rotate(d) -> int:
    ang = math.degrees(math.atan2(-d[1], d[0]))
    return int(round(ang / 90.0)) * 90 % 360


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
    spans = [s for l in lines for s in l["spans"] if s["text"].strip()]
    main = max(spans, key=lambda s: len(s["text"]))
    rect = fitz.Rect(lines[0]["bbox"])
    for l in lines[1:]:
        rect |= fitz.Rect(l["bbox"])
    # unir líneas partidas por el ajuste automático; conservar saltos intencionados
    texts = ["".join(s["text"] for s in l["spans"]).replace("\xa0", " ").rstrip() for l in lines]
    text = texts[0] if texts else ""
    for i in range(1, len(texts)):
        prev_w = lines[i - 1]["bbox"][2] - lines[i - 1]["bbox"][0]
        wrapped = prev_w >= 0.72 * rect.width and not texts[i - 1].endswith((".", ":", ";"))
        if texts[i - 1].endswith("-") and wrapped:
            text = text[:-1] + texts[i].lstrip()
        else:
            text += (" " if wrapped else "\n") + texts[i].lstrip()
    # interlineado
    size = main["size"]
    lh = None
    if len(lines) > 1:
        gaps = [lines[i + 1]["spans"][0]["origin"][1] - lines[i]["spans"][0]["origin"][1]
                for i in range(len(lines) - 1)]
        gaps = [g for g in gaps if g > 0]
        if gaps:
            lh = statistics.median(gaps) / size
    # alineación
    align = 0
    if len(lines) > 1:
        x0s = [l["bbox"][0] for l in lines]
        x1s = [l["bbox"][2] for l in lines]
        cs = [(a + c) / 2 for a, c in zip(x0s, x1s)]
        if max(x0s) - min(x0s) < 2:
            align = 3 if max(x1s[:-1]) - min(x1s[:-1]) < 2 and len(lines) > 2 else 0
        elif max(cs) - min(cs) < 3:
            align = 1
        elif max(x1s) - min(x1s) < 2:
            align = 2
    bold, italic = style_of(main["font"], main["flags"])
    return {
        "rect": rect, "text": text, "font": main["font"], "size": size, "flags": main["flags"],
        "color": int_to_rgb(main["color"]), "bold": bold, "italic": italic,
        "rotate": dir_to_rotate(lines[0]["dir"]), "lineheight": lh, "align": align,
        "line_rects": [fitz.Rect(l["bbox"]) for l in lines], "multiline": len(lines) > 1,
        "ascender": main.get("ascender", 0.9), "descender": main.get("descender", -0.2),
    }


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
