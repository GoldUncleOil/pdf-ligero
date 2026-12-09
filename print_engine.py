"""Motor de impresión: imposición de páginas (normal, N-up, folleto, póster),
procesado de color y renderizado a cualquier QPainter (impresora, vista previa)."""
from __future__ import annotations

import datetime
import json
import math
import os
from dataclasses import dataclass, field, asdict, fields

import pymupdf as fitz
from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QImage, QPainter, QPen, QColor, QFont, QTransform

MM = 72.0 / 25.4  # puntos por milímetro

PAPER_SIZES = {  # nombre: (ancho, alto) en puntos
    "A4": (595.28, 841.89),
    "A3": (841.89, 1190.55),
    "A5": (419.53, 595.28),
    "Carta (Letter)": (612.0, 792.0),
    "Oficio (Legal)": (612.0, 1008.0),
    "Tabloide": (792.0, 1224.0),
    "Ejecutivo": (522.0, 756.0),
    "B5": (498.9, 708.66),
}


@dataclass
class PrintSettings:
    # Impresora / salida
    printer: str = ""
    copies: int = 1
    collate: bool = True
    duplex: str = "none"          # none | long | short | manual
    manual_reverse_backs: bool = True
    quality_dpi: int = 300
    # Páginas
    range_mode: str = "all"       # all | current | custom
    range_text: str = ""
    subset: str = "all"           # all | odd | even  (sobre hojas)
    reverse: bool = False
    # Papel
    paper: str = "A4"
    orientation: str = "auto"     # auto | portrait | landscape
    margin_mm: float = 5.0
    # Diseño
    layout: str = "normal"        # normal | nup | booklet | poster
    scale_mode: str = "fit"       # fit | shrink | actual | custom | fill
    custom_scale: float = 100.0
    auto_rotate: bool = True
    center: bool = True
    nup_cols: int = 2
    nup_rows: int = 1
    nup_order: str = "h"          # h | hr | v | vr
    nup_gap_mm: float = 3.0
    nup_borders: bool = False
    nup_repeat: bool = False
    booklet_binding: str = "left"  # left | right
    booklet_signature: int = 0     # hojas por cuadernillo (0 = todas)
    booklet_gutter_mm: float = 0.0
    poster_mode: str = "scale"     # scale | sheets
    poster_scale: float = 200.0
    poster_sheets_wide: int = 2
    poster_overlap_mm: float = 10.0
    poster_cutmarks: bool = True
    poster_labels: bool = True
    # Color
    color_mode: str = "color"     # color | gray | bw | toner
    brightness: int = 0           # -100..100
    contrast: int = 0             # -100..100
    gamma: float = 1.0
    bw_threshold: int = 160
    toner_saving: int = 40        # % de aclarado en modo ahorro
    remove_background: bool = False
    invert: bool = False
    # Extras
    print_annots: bool = True
    mirror: bool = False
    page_border: bool = False
    watermark: str = ""
    watermark_opacity: int = 15
    header: str = ""
    footer: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    @classmethod
    def from_dict(cls, d: dict) -> "PrintSettings":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class Placement:
    page: int | None              # índice de página (None = en blanco)
    src: fitz.Rect                # zona de la página (coords. de page.rect)
    dst: QRectF                   # destino en la hoja (puntos)
    rot: int = 0                  # rotación adicional 0/90/180/270
    cell: QRectF | None = None    # celda completa (para bordes)


@dataclass
class Sheet:
    width: float
    height: float
    placements: list = field(default_factory=list)
    label: str = ""               # etiqueta (póster)
    cut_lines: list = field(default_factory=list)  # [(x1,y1,x2,y2)]
    pages: list = field(default_factory=list)       # nº de página para cabecera


# ---------------------------------------------------------------- utilidades
def parse_range(text: str, n: int) -> list[int]:
    """'1-3, 5, 8-' -> índices 0-based. Admite rangos inversos '5-1'."""
    out: list[int] = []
    text = (text or "").replace(";", ",").replace(" ", "")
    if not text:
        return list(range(n))
    for part in text.split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a = int(a) if a else 1
            b = int(b) if b else n
            a, b = max(1, min(a, n)), max(1, min(b, n))
            step = 1 if b >= a else -1
            out.extend(i - 1 for i in range(a, b + step, step))
        else:
            v = int(part)
            if 1 <= v <= n:
                out.append(v - 1)
    return out


def page_size(doc, idx) -> tuple[float, float]:
    r = doc[idx].rect
    return r.width, r.height


def fit_rect(w: float, h: float, cell: QRectF, mode: str, custom: float,
             center: bool) -> tuple[QRectF, float]:
    """Calcula el destino de un contenido w×h dentro de la celda."""
    fit = min(cell.width() / w, cell.height() / h)
    if mode == "fit":
        s = fit
    elif mode == "shrink":
        s = min(1.0, fit)
    elif mode == "actual":
        s = 1.0
    elif mode == "custom":
        s = custom / 100.0
    else:  # fill
        s = max(cell.width() / w, cell.height() / h)
    dw, dh = w * s, h * s
    if center or mode == "fill":
        x = cell.x() + (cell.width() - dw) / 2
        y = cell.y() + (cell.height() - dh) / 2
    else:
        x, y = cell.x(), cell.y()
    return QRectF(x, y, dw, dh), s


def place_page(doc, idx, cell: QRectF, st: PrintSettings, mode=None) -> Placement:
    mode = mode or st.scale_mode
    page_rect = doc[idx].rect
    w, h = page_rect.width, page_rect.height
    rot = 0
    if st.auto_rotate and (w > h) != (cell.width() > cell.height()) and abs(w - h) > 1:
        rot = 270  # giro antihorario (como Acrobat)
        w, h = h, w
    dst, s = fit_rect(w, h, cell, mode, st.custom_scale, st.center)
    src = fitz.Rect(page_rect)
    if mode in ("fill", "actual", "custom"):
        # Recortar lo que se salga de la celda
        inter = dst.intersected(cell)
        if inter.width() < dst.width() - 0.01 or inter.height() < dst.height() - 0.01:
            # fracción visible en coordenadas del contenido (ya rotado)
            fx0 = (inter.x() - dst.x()) / dst.width()
            fy0 = (inter.y() - dst.y()) / dst.height()
            fx1 = (inter.right() - dst.x()) / dst.width()
            fy1 = (inter.bottom() - dst.y()) / dst.height()
            if rot == 270:
                # contenido rotado 90° antihorario: x' = y, y' = W - x
                pw, ph = page_rect.width, page_rect.height
                src = fitz.Rect((1 - fy1) * pw, fx0 * ph, (1 - fy0) * pw, fx1 * ph)
            else:
                pw, ph = page_rect.width, page_rect.height
                src = fitz.Rect(fx0 * pw, fy0 * ph, fx1 * pw, fy1 * ph)
            dst = inter
    return Placement(idx, src, dst, rot, cell)


# ---------------------------------------------------------------- imposición
def resolve_paper(st: PrintSettings, doc, pages: list[int]) -> tuple[float, float]:
    pw, ph = PAPER_SIZES.get(st.paper, PAPER_SIZES["A4"])
    landscape: bool
    if st.orientation == "portrait":
        landscape = False
    elif st.orientation == "landscape":
        landscape = True
    else:  # automática
        first_land = False
        if pages:
            w, h = page_size(doc, pages[0])
            first_land = w > h
        if st.layout == "normal":
            landscape = first_land
        elif st.layout == "booklet":
            landscape = not first_land
        elif st.layout == "nup":
            c, r = max(1, st.nup_cols), max(1, st.nup_rows)
            # ¿qué orientación aprovecha mejor la hoja?
            w, h = page_size(doc, pages[0]) if pages else (pw, ph)
            best = None
            for land in (False, True):
                sw, sh = (ph, pw) if land else (pw, ph)
                cw, chh = sw / c, sh / r
                s = max(min(cw / w, chh / h), min(cw / h, chh / w)) if st.auto_rotate else min(cw / w, chh / h)
                if best is None or s > best[0] + 1e-6:
                    best = (s, land)
            landscape = best[1]
        else:
            landscape = first_land
    return (ph, pw) if landscape else (pw, ph)


def build_sheets(doc, st: PrintSettings, current_page: int = 0) -> list[Sheet]:
    n = len(doc)
    if n == 0:
        return []
    if st.range_mode == "current":
        pages = [max(0, min(current_page, n - 1))]
    elif st.range_mode == "custom":
        pages = parse_range(st.range_text, n)
    else:
        pages = list(range(n))
    if not pages:
        return []

    sw, sh = resolve_paper(st, doc, pages)
    m = max(0.0, st.margin_mm) * MM
    area = QRectF(m, m, sw - 2 * m, sh - 2 * m)
    hdr = 12.0 if (st.header or st.footer) else 0.0
    if st.header:
        area.setTop(area.top() + hdr)
    if st.footer:
        area.setBottom(area.bottom() - hdr)
    sheets: list[Sheet] = []

    if st.layout == "normal":
        for p in pages:
            sh_ = Sheet(sw, sh, pages=[p])
            sh_.placements.append(place_page(doc, p, area, st))
            sheets.append(sh_)

    elif st.layout == "nup":
        cols, rows = max(1, st.nup_cols), max(1, st.nup_rows)
        per = cols * rows
        gap = st.nup_gap_mm * MM
        cw = (area.width() - gap * (cols - 1)) / cols
        ch = (area.height() - gap * (rows - 1)) / rows
        cells = []
        for k in range(per):
            if st.nup_order in ("h", "hr"):
                r, c = divmod(k, cols)
            else:
                c, r = divmod(k, rows)
            if st.nup_order in ("hr", "vr"):
                c = cols - 1 - c
            cells.append(QRectF(area.x() + c * (cw + gap), area.y() + r * (ch + gap), cw, ch))
        if st.nup_repeat:
            groups = [[p] * per for p in pages]
        else:
            groups = [pages[i:i + per] for i in range(0, len(pages), per)]
        for g in groups:
            sh_ = Sheet(sw, sh, pages=sorted(set(g)))
            for p, cell in zip(g, cells):
                sh_.placements.append(place_page(doc, p, cell, st, mode="fit" if st.scale_mode in ("actual", "custom") else st.scale_mode))
            if st.nup_borders:
                for cell in cells[len(g):]:
                    sh_.placements.append(Placement(None, fitz.Rect(), cell, 0, cell))
            sheets.append(sh_)

    elif st.layout == "booklet":
        seq: list[int | None] = list(pages)
        sig_sheets = st.booklet_signature if st.booklet_signature > 0 else math.ceil(len(seq) / 4)
        sig_pages = max(1, sig_sheets) * 4
        g = st.booklet_gutter_mm * MM
        half = (area.width() - g) / 2
        left = QRectF(area.x(), area.y(), half, area.height())
        right = QRectF(area.x() + half + g, area.y(), half, area.height())
        for start in range(0, len(seq), sig_pages):
            chunk = seq[start:start + sig_pages]
            total = math.ceil(len(chunk) / 4) * 4
            chunk = chunk + [None] * (total - len(chunk))
            for s in range(total // 4):
                front = (chunk[total - 1 - 2 * s], chunk[2 * s])
                back = (chunk[2 * s + 1], chunk[total - 2 - 2 * s])
                for pair in (front, back):
                    a, b = pair
                    if st.booklet_binding == "right":
                        a, b = b, a
                    sh_ = Sheet(sw, sh, pages=[p for p in (a, b) if p is not None])
                    for p, cell, align in ((a, left, "r"), (b, right, "l")):
                        if p is None:
                            continue
                        pl = place_page(doc, p, cell, st, mode="fit")
                        # pegar la página al lomo (centro de la hoja)
                        if st.center:
                            dx = (cell.right() - pl.dst.right()) if align == "r" else (cell.left() - pl.dst.left())
                            pl.dst.translate(dx, 0)
                        sh_.placements.append(pl)
                    sheets.append(sh_)

    elif st.layout == "poster":
        ov = st.poster_overlap_mm * MM
        tw, th = area.width(), area.height()
        for p in pages:
            pr = doc[p].rect
            if st.poster_mode == "sheets":
                cols_wanted = max(1, st.poster_sheets_wide)
                total_w = cols_wanted * tw - (cols_wanted - 1) * ov
                scale = total_w / pr.width
            else:
                scale = st.poster_scale / 100.0
            W, H = pr.width * scale, pr.height * scale
            step_x, step_y = max(1.0, tw - ov), max(1.0, th - ov)
            ncols = max(1, math.ceil((W - ov) / step_x)) if W > tw else 1
            nrows = max(1, math.ceil((H - ov) / step_y)) if H > th else 1
            for r in range(nrows):
                for c in range(ncols):
                    x0, y0 = c * step_x, r * step_y
                    x1, y1 = min(W, x0 + tw), min(H, y0 + th)
                    src = fitz.Rect(x0 / scale, y0 / scale, x1 / scale, y1 / scale)
                    dst = QRectF(area.x(), area.y(), x1 - x0, y1 - y0)
                    sh_ = Sheet(sw, sh, pages=[p])
                    sh_.placements.append(Placement(p, src, dst, 0, None))
                    if ncols * nrows > 1:
                        sh_.label = f"{chr(65 + r % 26)}{c + 1}  ·  pág. {p + 1}  ·  fila {r + 1}/{nrows}, col {c + 1}/{ncols}"
                    if st.poster_cutmarks and ov > 0:
                        if c > 0:
                            x = area.x() + ov
                            sh_.cut_lines.append((x, area.y(), x, area.y() + (y1 - y0)))
                        if r > 0:
                            y = area.y() + ov
                            sh_.cut_lines.append((area.x(), y, area.x() + (x1 - x0), y))
                    sheets.append(sh_)

    return sheets


def select_sheets(sheets: list[Sheet], st: PrintSettings) -> list[Sheet]:
    """Aplica subconjunto impares/pares e inversión."""
    out = sheets
    if st.subset == "odd":
        out = out[0::2]
    elif st.subset == "even":
        out = out[1::2]
    if st.reverse:
        out = list(reversed(out))
    return out


# ---------------------------------------------------------------- color
def build_lut(st: PrintSettings, mode: str | None = None) -> bytes | None:
    mode = mode or st.color_mode
    neutral = (st.brightness == 0 and st.contrast == 0 and abs(st.gamma - 1.0) < 1e-3
               and not st.invert and not st.remove_background and mode in ("color", "gray"))
    if neutral:
        return None
    c = st.contrast / 100.0
    cf = (1 + c) / (1 - c) if c < 1 else 255.0
    lut = bytearray(256)
    for v in range(256):
        x = v / 255.0
        if st.invert:
            x = 1 - x
        x = x + st.brightness / 200.0
        x = (x - 0.5) * cf + 0.5
        x = min(1.0, max(0.0, x))
        if abs(st.gamma - 1.0) > 1e-3:
            x = x ** (1.0 / st.gamma)
        if st.remove_background and x > 0.88:
            x = 1.0
        if mode == "toner":
            x = 1 - (1 - x) * (1 - st.toner_saving / 100.0)
        if mode == "bw":
            x = 1.0 if x * 255 >= st.bw_threshold else 0.0
        lut[v] = int(round(min(1.0, max(0.0, x)) * 255))
    return bytes(lut)


MAX_BAND_PIXELS = 24_000_000


def _pix_to_qimage(pix: fitz.Pixmap, lut: bytes | None, bw: bool) -> QImage:
    data = pix.samples
    if lut is not None:
        data = data.translate(lut)
    fmt = QImage.Format_Grayscale8 if pix.n == 1 else QImage.Format_RGB888
    img = QImage(data, pix.width, pix.height, pix.stride, fmt).copy()
    if bw:
        img = img.convertToFormat(QImage.Format_Mono, Qt.ThresholdDither | Qt.MonoOnly)
    return img


def draw_placement(painter: QPainter, doc, pl: Placement, dpi: float, st: PrintSettings,
                   lut: bytes | None, cancel=None):
    if pl.page is None:
        return
    page = doc[pl.page]
    src = fitz.Rect(pl.src) & page.rect
    if src.is_empty:
        return
    # escala de puntos de página a píxeles de salida
    if pl.rot in (90, 270):
        z = (pl.dst.width() / src.height) * dpi / 72.0
    else:
        z = (pl.dst.width() / src.width) * dpi / 72.0
    z = max(z, 0.05)
    mat = fitz.Matrix(z, z).prerotate(pl.rot)
    gray = st.color_mode in ("gray", "bw", "toner")
    cs = fitz.csGRAY if gray else fitz.csRGB
    full = src * mat
    total_px = full.width * full.height
    nbands = max(1, math.ceil(total_px / MAX_BAND_PIXELS))
    # se divide en franjas a lo largo del eje Y de la página (origen)
    band_h = src.height / nbands
    eps = 2.0 / z  # solape de 2 px para evitar costuras
    painter.save()
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    painter.setClipRect(pl.dst)
    for b in range(nbands):
        if cancel and cancel():
            break
        y0 = src.y0 + b * band_h
        y1 = min(src.y1, y0 + band_h + (eps if b < nbands - 1 else 0))
        strip = fitz.Rect(src.x0, y0, src.x1, y1)
        pix = page.get_pixmap(matrix=mat, clip=strip, colorspace=cs, alpha=False,
                              annots=st.print_annots)
        img = _pix_to_qimage(pix, lut, st.color_mode == "bw")
        sr = strip * mat
        k = 72.0 / dpi
        tgt = QRectF(pl.dst.x() + (sr.x0 - full.x0) * k, pl.dst.y() + (sr.y0 - full.y0) * k,
                     sr.width * k, sr.height * k)
        painter.drawImage(tgt, img)
        del pix, img
    painter.restore()


def _tokens(text: str, sheet_no: int, total: int, sheet: Sheet, doc_name: str, npages: int) -> str:
    pg = ", ".join(str(p + 1) for p in sheet.pages[:4]) if sheet.pages else ""
    return (text.replace("{hoja}", str(sheet_no)).replace("{total}", str(total))
            .replace("{pagina}", pg).replace("{paginas}", str(npages))
            .replace("{fecha}", datetime.date.today().strftime("%d/%m/%Y"))
            .replace("{hora}", datetime.datetime.now().strftime("%H:%M"))
            .replace("{archivo}", doc_name))


def render_sheet(painter: QPainter, doc, sheet: Sheet, st: PrintSettings, dpi: float,
                 sheet_no: int = 1, total: int = 1, doc_name: str = "", cancel=None,
                 lut: bytes | None = None):
    """Dibuja una hoja. El painter debe estar en unidades de puntos (1/72")."""
    painter.save()
    if st.mirror:
        painter.translate(sheet.width, 0)
        painter.scale(-1, 1)
    for pl in sheet.placements:
        draw_placement(painter, doc, pl, dpi, st, lut, cancel)
    # bordes
    pen = QPen(QColor(0, 0, 0))
    pen.setWidthF(0.6)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    for pl in sheet.placements:
        if st.layout == "nup" and st.nup_borders and pl.cell is not None:
            painter.drawRect(pl.cell)
        elif st.page_border and pl.page is not None:
            painter.drawRect(pl.dst)
    # líneas de corte (póster)
    if sheet.cut_lines:
        dash = QPen(QColor(90, 90, 90))
        dash.setWidthF(0.5)
        dash.setStyle(Qt.DashLine)
        painter.setPen(dash)
        for x1, y1, x2, y2 in sheet.cut_lines:
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    m = st.margin_mm * MM
    if sheet.label and st.poster_labels:
        painter.setPen(QColor(80, 80, 80))
        f = QFont("Segoe UI")
        f.setPointSizeF(7)
        painter.setFont(f)
        painter.drawText(QRectF(m, sheet.height - m + 1, sheet.width - 2 * m, max(8.0, m)),
                         Qt.AlignLeft | Qt.AlignTop, sheet.label)
    # cabecera / pie
    f = QFont("Segoe UI")
    f.setPointSizeF(8)
    painter.setFont(f)
    painter.setPen(QColor(0, 0, 0))
    if st.header:
        painter.drawText(QRectF(m, m, sheet.width - 2 * m, 11), Qt.AlignHCenter | Qt.AlignVCenter,
                         _tokens(st.header, sheet_no, total, sheet, doc_name, len(doc)))
    if st.footer:
        painter.drawText(QRectF(m, sheet.height - m - 11, sheet.width - 2 * m, 11),
                         Qt.AlignHCenter | Qt.AlignVCenter,
                         _tokens(st.footer, sheet_no, total, sheet, doc_name, len(doc)))
    # marca de agua
    if st.watermark:
        painter.save()
        painter.setOpacity(max(0.02, min(1.0, st.watermark_opacity / 100.0)))
        wf = QFont("Segoe UI", 10, QFont.Bold)
        size = min(sheet.width, sheet.height) / max(4, len(st.watermark)) * 1.6
        wf.setPointSizeF(max(10.0, size))
        painter.setFont(wf)
        painter.setPen(QColor(0, 0, 0) if st.color_mode != "color" else QColor(180, 0, 0))
        painter.translate(sheet.width / 2, sheet.height / 2)
        painter.rotate(-math.degrees(math.atan2(sheet.height, sheet.width)))
        painter.drawText(QRectF(-sheet.width, -size, 2 * sheet.width, 2 * size), Qt.AlignCenter, st.watermark)
        painter.restore()
    painter.restore()


def render_sheet_image(doc, sheet: Sheet, st: PrintSettings, dpi: float, sheet_no=1, total=1,
                       doc_name="") -> QImage:
    w = max(1, int(sheet.width * dpi / 72))
    h = max(1, int(sheet.height * dpi / 72))
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(Qt.white)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    p.scale(dpi / 72.0, dpi / 72.0)
    render_sheet(p, doc, sheet, st, dpi, sheet_no, total, doc_name, lut=build_lut(st))
    p.end()
    return img


# ---------------------------------------------------------------- exportar vectorial
def export_layout_pdf(doc, sheets: list[Sheet], st: PrintSettings, path: str, doc_name: str = ""):
    """Guarda la imposición como PDF vectorial (sin procesado de color)."""
    out = fitz.open()
    total = len(sheets)
    # Copia sin /Rotate: show_pdf_page desplaza el contenido de páginas giradas
    flat = fitz.open()
    flat.insert_pdf(doc, annots=st.print_annots)
    rotations = [p.rotation for p in doc]
    derot = [p.derotation_matrix for p in doc]
    for p in flat:
        p.set_rotation(0)
    for i, sheet in enumerate(sheets, 1):
        page = out.new_page(width=sheet.width, height=sheet.height)
        for pl in sheet.placements:
            if pl.page is None:
                continue
            r = fitz.Rect(pl.dst.x(), pl.dst.y(), pl.dst.right(), pl.dst.bottom())
            if st.mirror:
                r = fitz.Rect(sheet.width - r.x1, r.y0, sheet.width - r.x0, r.y1)
            # show_pdf_page: clip en coords. sin rotar; convertimos
            clip = fitz.Rect(pl.src) * derot[pl.page]
            clip.normalize()
            page.show_pdf_page(r, flat, pl.page, clip=clip,
                               rotate=-((rotations[pl.page] + pl.rot) % 360), keep_proportion=False)
            if (st.page_border) or (st.layout == "nup" and st.nup_borders and pl.cell is not None):
                c = pl.cell if (st.layout == "nup" and pl.cell is not None) else pl.dst
                page.draw_rect(fitz.Rect(c.x(), c.y(), c.right(), c.bottom()), color=(0, 0, 0), width=0.6)
        for x1, y1, x2, y2 in sheet.cut_lines:
            page.draw_line((x1, y1), (x2, y2), color=(0.35, 0.35, 0.35), width=0.5, dashes="[3 3] 0")
        m = st.margin_mm * MM
        if st.header:
            t = _tokens(st.header, i, total, sheet, doc_name, len(doc))
            page.insert_textbox(fitz.Rect(m, m, sheet.width - m, m + 12), t, fontsize=8, align=1)
        if st.footer:
            t = _tokens(st.footer, i, total, sheet, doc_name, len(doc))
            page.insert_textbox(fitz.Rect(m, sheet.height - m - 12, sheet.width - m, sheet.height - m), t,
                                fontsize=8, align=1)
        if sheet.label and st.poster_labels:
            page.insert_text((m, sheet.height - max(2, m / 3)), sheet.label, fontsize=6, color=(0.3, 0.3, 0.3))
        if st.watermark:
            size = min(sheet.width, sheet.height) / max(4, len(st.watermark)) * 1.6
            tw = fitz.get_text_length(st.watermark, fontname="helv", fontsize=size)
            ang = math.degrees(math.atan2(sheet.height, sheet.width))
            center = fitz.Point(sheet.width / 2, sheet.height / 2)
            mat = fitz.Matrix(ang)
            start = fitz.Point(center.x - tw / 2, center.y + size / 3)
            page.insert_text(start, st.watermark, fontsize=size, fontname="helv",
                             color=(0.7, 0, 0), fill_opacity=st.watermark_opacity / 100.0,
                             morph=(center, mat))
    out.save(path, garbage=3, deflate=True)
    out.close()
    flat.close()


# ---------------------------------------------------------------- presets
def presets_path() -> str:
    base = os.environ.get("APPDATA", os.path.expanduser("~"))
    d = os.path.join(base, "PDFLigero")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "presets_impresion.json")


def load_presets() -> dict:
    try:
        with open(presets_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_presets(data: dict):
    with open(presets_path(), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
