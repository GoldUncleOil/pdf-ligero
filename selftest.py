"""Autoprueba completa sin ventana: `PDFLigero.exe --selftest resultado.json`.
GitHub Actions la ejecuta antes de publicar cada versión; si algo falla, no se publica."""
from __future__ import annotations

import json
import os
import re
import tempfile
import traceback

import pymupdf as fitz
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication, QMessageBox


def _make_doc(path: str):
    d = fitz.open()
    for i in range(1, 6):
        w, h = (842, 595) if i == 4 else (595, 842)
        p = d.new_page(width=w, height=h)
        p.insert_text((50, 80), f"Pagina P{i}", fontsize=30, fontname="helv")
        p.insert_textbox(fitz.Rect(50, 120, 500, 220),
                         "Parrafo de prueba con varias palabras para el editor y la busqueda.",
                         fontsize=13, fontname="tiro")
    d[2].set_rotation(90)
    # página escaneada (solo imagen) para el OCR
    src = fitz.open()
    sp = src.new_page(width=400, height=120)
    sp.insert_text((20, 70), "Escaneo 2024", fontsize=34, fontname="helv")
    p = d.new_page()
    p.insert_image(fitz.Rect(50, 100, 450, 220), pixmap=sp.get_pixmap(dpi=150))
    d.save(path)


def run(out_path: str | None, M) -> int:
    """M: el módulo principal (main), que en el .exe no se puede importar por nombre."""
    from print_dialog import AdvancedPrintDialog
    from print_engine import PrintSettings, build_sheets, render_sheet_image, export_layout_pdf
    from PySide6.QtPrintSupport import QPrinter
    import ocr as ocr_mod
    import updater
    from pdf_edit import ocr_lines_to_text, make_searchable

    tmp = tempfile.mkdtemp(prefix="pdfligero_test_")
    os.environ["PDFLIGERO_DATA"] = os.path.join(tmp, "datos")   # no tocar las fuentes del usuario
    from pdf_edit import find_block, edit_lines
    res = {"version": M.APP_VERSION, "motor": fitz.VersionBind, "checks": {}}
    ok = True
    errors = []
    # los diálogos modales no deben bloquear la prueba
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: errors.append(("warning", a[2] if len(a) > 2 else "")) or QMessageBox.Ok)
    QMessageBox.critical = staticmethod(lambda *a, **k: errors.append(("critical", a[2] if len(a) > 2 else "")) or QMessageBox.Ok)

    def check(name, fn):
        nonlocal ok
        errors.clear()
        try:
            r = fn()
            crit = [e for e in errors if e[0] == "critical"]
            if crit:
                raise AssertionError(f"mensaje de error: {crit[0][1]}")
            res["checks"][name] = r or "ok"
        except Exception:
            ok = False
            res["checks"][name] = "FALLO: " + traceback.format_exc(limit=4)

    src = os.path.join(tmp, "prueba.pdf")
    _make_doc(src)
    app = QApplication.instance()
    w = M.MainWindow()
    w.resize(1200, 850)
    w.show()
    app.processEvents()

    def labels():
        return [(re.search(r"P\d", w.doc[i].get_text()) or [None])[0] for i in range(len(w.doc))]

    def t_open():
        w.open_file(src)
        app.processEvents()
        assert len(w.doc) == 6 and w.thumbs.count() == 6, "no se abrió bien"
        for pw in w.view.pages:
            pw._render()
        w._thumb_icon(0)
        w.view.set_zoom(1.5)
        w.view.fit_mode = "width"
        w.view.apply_fit()
        return f"ok ({len(w.doc)} páginas)"

    def t_annots():
        v = w.view
        v.add_rect(0, fitz.Rect(300, 300, 400, 400))
        v.add_highlight(0, fitz.Rect(45, 55, 250, 90))
        v.add_ink(0, [fitz.Point(100, 500), fitz.Point(150, 520), fitz.Point(200, 480)])
        w.snapshot()
        w.doc[0].add_freetext_annot(fitz.Rect(100, 600, 300, 640), "Comentario", fontsize=12).update()
        n = len(list(w.doc[0].annots()))
        assert n == 4, f"anotaciones: {n}"
        v.erase_annot_at(0, fitz.Point(350, 350))
        assert len(list(w.doc[0].annots())) == 3
        w.undo()
        assert len(list(w.doc[0].annots())) == 4, "deshacer"
        w.redo()
        assert len(list(w.doc[0].annots())) == 3, "rehacer"

    def t_pages():
        before = labels()
        w.on_thumbs_moved(None, 0, 0, None, 3)
        assert labels()[:3] == [before[1], before[2], before[0]], f"reordenar: {labels()}"
        w.view.current = 0
        w.move_page(1)
        w.rotate_pages(90)
        w.duplicate_page()
        w.insert_blank()
        n = len(w.doc)
        w.view.current = len(w.doc) - 1
        w.thumbs.clearSelection()
        w.delete_pages()
        assert len(w.doc) == n - 1, "eliminar"
        for _ in range(6):
            w.undo()
        assert labels() == before, f"deshacer todo: {labels()}"

    def t_search():
        w.ed_search.setText("busqueda")
        w.search_next()
        hits = sum(len(v) for v in w.view.search_hits.values())
        assert hits >= 5, f"resultados: {hits}"
        return f"ok ({hits} resultados)"

    def t_edit():
        w.tool_actions["edit"].trigger()
        pw = w.view.pages[1]
        z = w._z()
        w.edit_click(pw, QPointF(60 * z, 125 * z))
        assert w.editor is not None and w.editor_info, "no se abrió el editor"
        w.editor.setPlainText("Texto EDITADO por la autoprueba con ñ")
        w.commit_edit()
        txt = " ".join(w.doc[1].get_text().split())
        assert "EDITADO por la autoprueba" in txt, txt[:120]
        w.edit_click(pw, QPointF(60 * z, 700 * z))
        assert w.editor_info is None, "zona vacía detectada como párrafo"
        w.editor.setPlainText("Texto nuevo")
        w.commit_edit()
        assert "Texto" in w.doc[1].get_text() and "nuevo" in w.doc[1].get_text()
        # página girada
        pw = w.view.pages[2]
        w.edit_click(pw, QPointF(pw.width() / 2, pw.height() / 2))
        if w.editor:
            w.editor.setPlainText("Giro")
            w.commit_edit()
        w.tool_actions["hand"].trigger()
        return f"ok ({w.statusBar().currentMessage()})"

    def t_edit_format():
        d = fitz.open()
        p = d.new_page()
        p.insert_htmlbox(fitz.Rect(60, 60, 540, 400),
                         "<p style='text-align:justify;font-size:11pt'>Durante el tercer trimestre la empresa "
                         "alcanzó un crecimiento del <b>18 por ciento</b> respecto al mismo periodo del año "
                         "anterior, impulsado por la región <span style='color:#c00000'>Norte</span> y por el "
                         "lanzamiento de la nueva línea de productos y servicios de la compañía.</p>")

        def lines(dd):
            return [("".join(s["text"] for s in l["spans"]), tuple(round(x, 1) for x in l["spans"][0]["origin"]),
                     tuple(s["font"] for s in l["spans"])) for b in dd["blocks"] for l in b.get("lines", [])]
        before = lines(p.get_text("dict"))
        info = find_block(p, fitz.Point(150, 75))
        assert info and len(info["lines"]) >= 3, "párrafo"
        assert len(info["fonts"]) >= 2, f"no detectó la negrita: {info['fonts']}"
        edit_lines(p, info, info["text"].replace("alcanzó", "consiguió"), w.fm, d)
        after = lines(p.get_text("dict"))
        same = sum(1 for x in before if x in after)
        assert same == len(before) - 1, f"se movieron líneas: {same}/{len(before)}"
        changed = [x for x in after if x not in before][0]
        assert "consiguió" in changed[0].replace(" ", " "), "texto"
        assert changed[1] == before[0][1], f"la línea cambió de posición: {changed[1]} != {before[0][1]}"
        assert any("Bold" in f for f in changed[2]), "se perdió la negrita"
        return f"ok ({same}/{len(before)} líneas intactas, negrita conservada)"

    def t_fonts():
        import shutil
        fm = w.fm
        assert fm.availability("ArialMT")["status"] == "installed", "Arial"
        assert fm.availability("Helvetica")["status"] == "standard"
        src = os.path.join(tmp, "MiTipografia.ttf")
        shutil.copyfile(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "georgiab.ttf"), src)
        fams = fm.import_files([src])
        assert fams == ["Georgia"], fams
        assert any(f.source == "local" for f in fm.faces), "no se registró"
        return f"ok ({len(fm.faces)} tipografías)"

    def t_ocr():
        if not ocr_mod.languages():
            return "omitido: este Windows no tiene idiomas de OCR"
        page = w.doc[5]
        lines = ocr_mod.ocr_region(page, fitz.Rect(50, 100, 450, 220))
        txt = " ".join(l[0] for l in lines)
        assert "2024" in txt, f"OCR: {txt!r}"
        spec = w.fm.resolve(w.doc, page, "Arial", 0, txt, want_family="Arial")
        w.snapshot()
        ocr_lines_to_text(page, fitz.Rect(50, 100, 450, 220), lines, spec)
        assert "2024" in page.get_text()
        w.undo()
        n = make_searchable(w.doc, [5], spec)
        assert n == 1 and "2024" in w.doc[5].get_text(), "capa buscable"
        return f"ok ({txt})"

    def t_save():
        out = os.path.join(tmp, "guardado.pdf")
        w.path = None
        w._write(out)
        d = fitz.open(out)
        assert len(d) == len(w.doc)
        d.close()
        enc = os.path.join(tmp, "cifrado.pdf")
        w.doc.save(enc, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="abc", owner_pw="abc",
                   permissions=fitz.PDF_PERM_PRINT)
        d = fitz.open(enc)
        assert d.needs_pass and d.authenticate("abc"), "cifrado"
        d.close()
        t = fitz.open("pdf", w.doc.tobytes())
        t.subset_fonts()
        t.rewrite_images(dpi_threshold=200, dpi_target=150, quality=75)
        t.save(os.path.join(tmp, "optimizado.pdf"), garbage=4, deflate=True, use_objstms=1)
        t.close()
        w.doc[0].get_pixmap(dpi=50).save(os.path.join(tmp, "pagina.png"))

    def t_print():
        dlg = AdvancedPrintDialog(w.doc, "prueba.pdf", 0, w)
        layouts = []
        for st in (PrintSettings(), PrintSettings(layout="nup", nup_cols=2, nup_rows=2, color_mode="gray",
                                                  watermark="BORRADOR", footer="{hoja}/{total}"),
                   PrintSettings(layout="booklet", color_mode="bw"),
                   PrintSettings(layout="poster", range_mode="custom", range_text="1", color_mode="toner"),
                   PrintSettings(scale_mode="fill", invert=True, brightness=20, contrast=10)):
            sh = build_sheets(w.doc, st)
            assert sh, st.layout
            render_sheet_image(w.doc, sh[0], st, 30)
            export_layout_pdf(w.doc, sh, st, os.path.join(tmp, f"diseno_{st.layout}.pdf"))
            layouts.append(f"{st.layout}:{len(sh)}")
        dlg.apply_settings(PrintSettings(layout="nup", nup_cols=2, nup_rows=1, quality_dpi=150))
        st, sheets, err = dlg.compute_sheets()
        assert not err and sheets
        dlg.sheets = sheets
        st.printer = ""
        dlg.printer.setOutputFormat(QPrinter.PdfFormat)
        out = os.path.join(tmp, "impreso.pdf")
        dlg.printer.setOutputFileName(out)
        dlg._setup_printer(st, sheets[0].width, sheets[0].height)
        assert dlg._run_job(st, list(range(len(sheets))), "prueba"), "trabajo de impresión"
        d = fitz.open(out)
        assert len(d) == len(sheets), f"hojas impresas {len(d)} != {len(sheets)}"
        d.close()
        dlg.close()
        return "ok (" + ", ".join(layouts) + ")"

    def t_update():
        assert updater.parse_version("v1.10.0") > updater.parse_version("1.9.9")
        assert not updater.newer_available({"version": "0.0.1"})

    for name, fn in (("abrir_y_visor", t_open), ("anotaciones_deshacer", t_annots), ("paginas", t_pages),
                     ("busqueda", t_search), ("editar_texto", t_edit),
                     ("editar_conservando_formato", t_edit_format), ("tipografias", t_fonts), ("ocr", t_ocr),
                     ("guardar_cifrar_optimizar", t_save), ("impresion", t_print),
                     ("actualizador", t_update)):
        check(name, fn)
        app.processEvents()

    w.dirty = False
    w.close()
    res["ok"] = ok
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(txt)
    else:
        print(txt)
    return 0 if ok else 1
