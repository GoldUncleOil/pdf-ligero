"""Reconocimiento de texto (OCR) con el motor integrado de Windows 10/11.
Funciona sin conexión y no añade programas externos."""
from __future__ import annotations

import asyncio

import pymupdf as fitz


class OcrUnavailable(Exception):
    pass


def _engine(lang: str | None):
    try:
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.globalization import Language
    except Exception as ex:  # pragma: no cover
        raise OcrUnavailable("El OCR de Windows no está disponible en este equipo.") from ex
    eng = None
    if lang:
        try:
            eng = OcrEngine.try_create_from_language(Language(lang))
        except Exception:
            eng = None
    if eng is None:
        eng = OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise OcrUnavailable("No hay ningún idioma de OCR instalado en Windows.\n"
                             "Configuración → Hora e idioma → Idioma → añade el paquete de idioma.")
    return eng, OcrEngine.max_image_dimension


def languages() -> list[str]:
    try:
        from winrt.windows.media.ocr import OcrEngine
        return [l.language_tag for l in OcrEngine.available_recognizer_languages]
    except Exception:
        return []


async def _recognize(gray_bytes: bytes, w: int, h: int, lang):
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
    from winrt.windows.storage.streams import DataWriter
    eng, _ = _engine(lang)
    dw = DataWriter()
    dw.write_bytes(gray_bytes)
    sb = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.GRAY8, w, h)
    res = await eng.recognize_async(sb)
    out = []
    for line in res.lines:
        words = []
        for wd in line.words:
            r = wd.bounding_rect
            words.append((wd.text, (r.x, r.y, r.x + r.width, r.y + r.height)))
        out.append((line.text, words))
    return out


def ocr_region(page, clip: fitz.Rect | None = None, dpi: int = 300, lang: str | None = "es-ES"):
    """OCR de una zona (coordenadas de page.rect, es decir, ya giradas).
    Devuelve lista de líneas: (texto, rect_linea, [(palabra, rect)]) en coordenadas de page.rect."""
    clip = fitz.Rect(clip or page.rect) & page.rect
    if clip.is_empty:
        return []
    _, maxdim = _engine(lang)
    maxdim = maxdim or 10000
    scale = dpi / 72.0
    scale = min(scale, (maxdim - 10) / max(clip.width, clip.height))
    # pequeñas zonas: ampliar para mejorar el reconocimiento
    scale = max(scale, min(6.0, 1200 / max(1.0, max(clip.width, clip.height))))
    scale = min(scale, (maxdim - 10) / max(clip.width, clip.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csGRAY, alpha=False)
    data = pix.samples
    if pix.stride != pix.width:
        data = b"".join(data[y * pix.stride:y * pix.stride + pix.width] for y in range(pix.height))
    loop = asyncio.new_event_loop()
    try:
        lines = loop.run_until_complete(_recognize(bytes(data), pix.width, pix.height, lang))
    finally:
        loop.close()
    out = []
    for text, words in lines:
        wr = []
        for t, (x0, y0, x1, y1) in words:
            wr.append((t, fitz.Rect(clip.x0 + x0 / scale, clip.y0 + y0 / scale,
                                     clip.x0 + x1 / scale, clip.y0 + y1 / scale)))
        if not wr:
            continue
        lr = fitz.Rect(wr[0][1])
        for _, r in wr[1:]:
            lr |= r
        out.append((text, lr, wr))
    return out


def page_has_text(page) -> bool:
    return len(page.get_text("text").strip()) > 20
