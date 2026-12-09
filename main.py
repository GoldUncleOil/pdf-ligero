"""PDF Ligero — visor y editor de PDF con impresión avanzada.
Sin cuentas ni telemetría; las actualizaciones solo se instalan si el usuario acepta."""
from __future__ import annotations

import json
import os
import sys
import tempfile

import pymupdf as fitz
from PySide6.QtCore import Qt, QRect, QRectF, QPoint, QPointF, QSize, QTimer, Signal, QSettings
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen,
    QPixmap, QGuiApplication, QPalette,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QScrollArea, QVBoxLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QSplitter, QToolBar, QFileDialog, QMessageBox, QInputDialog,
    QComboBox, QSpinBox, QLineEdit, QColorDialog, QDialog, QFormLayout, QDialogButtonBox,
    QPlainTextEdit, QAbstractItemView, QMenu, QToolButton, QStatusBar, QCheckBox, QStyle,
)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)
from print_dialog import AdvancedPrintDialog  # noqa: E402
from fonts import FontManager  # noqa: E402
from editor_ui import (InlineEditor, TextFormatBar, FontsDialog, OcrDialog,  # noqa: E402
                       register_app_fonts, qt_family_for)
from pdf_edit import (find_block, replace_block, write_text, ocr_lines_to_text,  # noqa: E402
                      make_searchable, edit_lines)
import ocr as ocr_mod  # noqa: E402
import winassoc  # noqa: E402,F401  (incluido en el .exe)
import updater  # noqa: E402
from version import APP_VERSION, UPDATE_REPO  # noqa: E402

APP_NAME = "PDF Ligero"
BASE_SCALE = 96.0 / 72.0  # 100 % = tamaño real en pantalla


def resource(name):
    base = getattr(sys, "_MEIPASS", APP_DIR)
    return os.path.join(base, name)


# ===================================================================== página
class PageWidget(QWidget):
    """Muestra una página; se renderiza bajo demanda y gestiona las herramientas."""

    def __init__(self, viewer: "DocView", index: int):
        super().__init__()
        self.viewer = viewer
        self.index = index
        self._pix: QPixmap | None = None
        self._pix_zoom = None
        self._drag_start: QPointF | None = None
        self._drag_now: QPointF | None = None
        self._ink: list[QPointF] = []
        self.setMouseTracking(True)
        self.update_size()

    @property
    def page(self):
        return self.viewer.doc[self.index]

    def update_size(self):
        r = self.viewer.doc[self.index].rect
        z = self.viewer.zoom * BASE_SCALE
        self.setFixedSize(int(r.width * z), int(r.height * z))

    def invalidate(self):
        self._pix = None
        self.update()

    def _render(self):
        z = self.viewer.zoom * BASE_SCALE
        dpr = self.devicePixelRatioF()
        pix = self.page.get_pixmap(matrix=fitz.Matrix(z * dpr, z * dpr), alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(dpr)
        self._pix = pm
        self._pix_zoom = self.viewer.zoom

    # coordenadas -------------------------------------------------------
    def to_pdf(self, p: QPointF) -> fitz.Point:
        """Widget -> coordenadas sin rotar de la página (para anotaciones/texto)."""
        z = self.viewer.zoom * BASE_SCALE
        return fitz.Point(p.x() / z, p.y() / z) * self.page.derotation_matrix

    def rect_to_pdf(self, a: QPointF, b: QPointF) -> fitz.Rect:
        r = fitz.Rect(self.to_pdf(a), self.to_pdf(b))
        r.normalize()
        return r

    def pdf_rect_to_widget(self, r: fitz.Rect) -> QRectF:
        z = self.viewer.zoom * BASE_SCALE
        rr = r * self.page.rotation_matrix
        rr.normalize()
        return QRectF(rr.x0 * z, rr.y0 * z, rr.width * z, rr.height * z)

    # pintado ------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        if self._pix is None or self._pix_zoom != self.viewer.zoom:
            p.fillRect(self.rect(), Qt.white)
            QTimer.singleShot(0, self._lazy_render)
        else:
            p.drawPixmap(0, 0, self._pix)
        # resultados de búsqueda
        hits = self.viewer.search_hits.get(self.index, [])
        for k, r in enumerate(hits):
            cur = self.viewer.current_hit == (self.index, k)
            p.fillRect(self.pdf_rect_to_widget(r), QColor(255, 140, 0, 130) if cur else QColor(255, 230, 0, 90))
        # rectángulo en curso
        if self._drag_start is not None and self._drag_now is not None:
            pen = QPen(QColor(0, 120, 215), 1, Qt.DashLine)
            p.setPen(pen)
            p.setBrush(QColor(0, 120, 215, 35))
            p.drawRect(QRectF(self._drag_start, self._drag_now).normalized())
        if len(self._ink) > 1:
            pen = QPen(self.viewer.annot_color, max(1.0, self.viewer.zoom * BASE_SCALE * 2))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            path = QPainterPath(self._ink[0])
            for q in self._ink[1:]:
                path.lineTo(q)
            p.drawPath(path)
        p.end()

    def _lazy_render(self):
        if self.viewer.doc is None or self.index >= len(self.viewer.doc) or self not in self.viewer.pages:
            return  # página eliminada mientras esperaba
        if self._pix is not None and self._pix_zoom == self.viewer.zoom:
            return
        # solo renderizar si está visible
        vis = self.visibleRegion()
        if vis.isEmpty():
            return
        self._render()
        self.update()

    # ratón --------------------------------------------------------------
    def mousePressEvent(self, e):
        tool = self.viewer.tool
        pos = e.position()
        self.viewer.set_current_page(self.index, scroll=False)
        if e.button() != Qt.LeftButton:
            return
        if tool == "hand":
            self.viewer.start_pan(e.globalPosition())
            return
        if tool == "edit":
            self.viewer.window().edit_click(self, pos)
            return
        if tool == "erase":
            self.viewer.erase_annot_at(self.index, self.to_pdf(pos))
            return
        if tool == "ink":
            self._ink = [pos]
            return
        self._drag_start = pos
        self._drag_now = pos

    def mouseMoveEvent(self, e):
        tool = self.viewer.tool
        if tool == "hand" and e.buttons() & Qt.LeftButton:
            self.viewer.do_pan(e.globalPosition())
            return
        if tool == "ink" and self._ink:
            self._ink.append(e.position())
            self.update()
            return
        if self._drag_start is not None:
            self._drag_now = e.position()
            self.update()
        # cursor
        if tool in ("select", "edit"):
            self.setCursor(Qt.IBeamCursor)
        elif tool == "hand":
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.CrossCursor)

    def mouseReleaseEvent(self, e):
        tool = self.viewer.tool
        if tool == "hand":
            self.viewer.end_pan()
            return
        if tool == "ink" and self._ink:
            pts = [self.to_pdf(q) for q in self._ink]
            self._ink = []
            if len(pts) > 1:
                self.viewer.add_ink(self.index, pts)
            self.update()
            return
        if self._drag_start is None:
            return
        a, b = self._drag_start, e.position()
        self._drag_start = self._drag_now = None
        self.update()
        small = abs(a.x() - b.x()) < 4 and abs(a.y() - b.y()) < 4
        rect = self.rect_to_pdf(a, b)
        if tool == "select":
            if not small:
                self.viewer.copy_text(self.index, rect)
        elif tool == "highlight":
            if not small:
                self.viewer.add_highlight(self.index, rect)
        elif tool == "text":
            self.viewer.add_text(self.index, self.to_pdf(a), None if small else rect)
        elif tool == "rect":
            if not small:
                self.viewer.add_rect(self.index, rect)
        elif tool == "note":
            self.viewer.add_note(self.index, self.to_pdf(b))
        elif tool == "ocr":
            if not small:
                z = self.viewer.zoom * BASE_SCALE
                rr = fitz.Rect(a.x() / z, a.y() / z, b.x() / z, b.y() / z)
                rr.normalize()
                self.viewer.window().ocr_zone(self.index, rr)

    def contextMenuEvent(self, e):
        self.viewer.set_current_page(self.index, scroll=False)
        self.viewer.window().page_menu().exec(e.globalPos())


# ===================================================================== vista
class DocView(QScrollArea):
    pageChanged = Signal(int)
    zoomChanged = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc = None
        self.zoom = 1.0
        self.fit_mode = "width"    # width | page | None
        self.tool = "hand"
        self.annot_color = QColor(220, 30, 30)
        self.current = 0
        self.pages: list[PageWidget] = []
        self.search_hits: dict[int, list] = {}
        self.current_hit = None
        self._pan_from = None
        self.setWidgetResizable(True)
        self.setAlignment(Qt.AlignHCenter)
        self.container = QWidget()
        self.container.setStyleSheet("background:#6b7078;")
        self.vbox = QVBoxLayout(self.container)
        self.vbox.setSpacing(12)
        self.vbox.setContentsMargins(16, 16, 16, 16)
        self.vbox.setAlignment(Qt.AlignHCenter)
        self.setWidget(self.container)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.window_ref = None

    def window(self):
        return self.window_ref or super().window()

    def set_document(self, doc, keep_page=None):
        self.doc = doc
        for w in self.pages:
            w.setParent(None)
            w.deleteLater()
        self.pages = []
        self.search_hits = {}
        self.current_hit = None
        if doc is None:
            self.current = 0
            return
        self.current = max(0, min(self.current, len(doc) - 1))
        for i in range(len(doc)):
            w = PageWidget(self, i)
            self.pages.append(w)
            self.vbox.addWidget(w, 0, Qt.AlignHCenter)
        self.apply_fit()
        target = 0 if keep_page is None else max(0, min(keep_page, len(doc) - 1))
        QTimer.singleShot(30, lambda: self.set_current_page(target))

    def refresh_page(self, i):
        if 0 <= i < len(self.pages):
            self.pages[i].update_size()
            self.pages[i].invalidate()

    def refresh_all(self):
        for w in self.pages:
            w.update_size()
            w.invalidate()

    # zoom ---------------------------------------------------------------
    def set_zoom(self, z, fit=None):
        z = max(0.1, min(8.0, z))
        if abs(z - self.zoom) < 1e-3 and self.pages and self.pages[0].width() > 0:
            self.fit_mode = fit
            return  # nada que cambiar (p. ej. al mostrarse una barra de herramientas)
        w = self.window()
        if getattr(w, "editor", None) is not None:
            w.commit_edit()
        anchor = self.current
        self.fit_mode = fit
        self.zoom = max(0.1, min(8.0, z))
        for w in self.pages:
            w.update_size()
            w.update()
        self.zoomChanged.emit(self.zoom)
        QTimer.singleShot(0, lambda: self.scroll_to_page(anchor))

    def apply_fit(self):
        if not self.doc or not len(self.doc):
            return
        # el ancho máximo evita scroll horizontal en documentos con páginas mixtas
        maxw = max(w.width() for w in self.pages) / (self.zoom * BASE_SCALE) if self.pages else 595
        r = self.doc[self.current].rect
        vw = self.viewport().width() - 40
        if self.verticalScrollBar().isHidden():
            vw -= self.style().pixelMetric(self.style().PixelMetric.PM_ScrollBarExtent)
        vh = self.viewport().height() - 30
        if self.fit_mode == "width":
            self.set_zoom(vw / (maxw * BASE_SCALE), "width")
        elif self.fit_mode == "page":
            self.set_zoom(min(vw / (max(maxw, r.width) * BASE_SCALE), vh / (r.height * BASE_SCALE)), "page")
        else:
            self.set_zoom(self.zoom)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit_mode:
            QTimer.singleShot(0, self.apply_fit)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            f = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
            self.set_zoom(self.zoom * f)
            e.accept()
            return
        super().wheelEvent(e)

    # navegación ---------------------------------------------------------
    def scroll_to_page(self, i):
        if not self.pages:
            return
        i = max(0, min(i, len(self.pages) - 1))
        self.verticalScrollBar().setValue(self.pages[i].y() - 8)

    def set_current_page(self, i, scroll=True):
        if not self.pages:
            return
        i = max(0, min(i, len(self.pages) - 1))
        if scroll:
            self.scroll_to_page(i)
        if i != self.current:
            self.current = i
            self.pageChanged.emit(i)

    def _on_scroll(self, v):
        if not self.pages:
            return
        mid = v + self.viewport().height() * 0.35
        for i, w in enumerate(self.pages):
            if w.y() <= mid <= w.y() + w.height() + self.vbox.spacing():
                if i != self.current:
                    self.current = i
                    self.pageChanged.emit(i)
                break
        for w in self.pages:
            if w._pix is None or w._pix_zoom != self.zoom:
                if not w.visibleRegion().isEmpty():
                    w.update()
            elif abs(w.y() - v) > 6000:  # liberar memoria de páginas lejanas
                w._pix = None

    # paneo --------------------------------------------------------------
    def start_pan(self, gp):
        self._pan_from = gp
        QApplication.setOverrideCursor(Qt.ClosedHandCursor)

    def do_pan(self, gp):
        if self._pan_from is None:
            return
        d = gp - self._pan_from
        self._pan_from = gp
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))

    def end_pan(self):
        if self._pan_from is not None:
            QApplication.restoreOverrideCursor()
        self._pan_from = None

    # acciones delegadas a la ventana ---------------------------------
    def _w(self):
        return self.window()

    def copy_text(self, i, rect):
        txt = self.doc[i].get_text("text", clip=rect).replace(" ", " ").strip()
        if txt:
            QGuiApplication.clipboard().setText(txt)
            self._w().statusBar().showMessage(f"Copiado: {len(txt)} caracteres", 3000)
        else:
            self._w().statusBar().showMessage("No hay texto en la zona seleccionada (¿PDF escaneado?)", 4000)

    def _rgb(self):
        c = self.annot_color
        return (c.redF(), c.greenF(), c.blueF())

    def add_highlight(self, i, rect):
        page = self.doc[i]
        words = [fitz.Rect(w[:4]) for w in page.get_text("words") if fitz.Rect(w[:4]).intersects(rect)]
        self._w().snapshot()
        if words:
            a = page.add_highlight_annot(words)
        else:  # sin texto: resaltado de zona
            a = page.add_rect_annot(rect)
            a.set_colors(stroke=None, fill=(1, 1, 0))
            a.set_opacity(0.35)
            a.set_border(width=0)
        if words:
            a.set_colors(stroke=(1, 0.9, 0) if self.annot_color == QColor(220, 30, 30) else self._rgb())
        a.update()
        self._w().modified(i)

    def add_text(self, i, pt, rect):
        dlg = TextAnnotDialog(self._w())
        if dlg.exec() != QDialog.Accepted or not dlg.text().strip():
            return
        text, size = dlg.text(), dlg.size()
        page = self.doc[i]
        if rect is None:
            lines = text.split("\n")
            w = max(fitz.get_text_length(l, fontname="helv", fontsize=size) for l in lines) + size
            h = len(lines) * size * 1.35 + size * 0.6
            rect = fitz.Rect(pt.x, pt.y, pt.x + w, pt.y + h)
        self._w().snapshot()
        a = page.add_freetext_annot(rect, text, fontsize=size, fontname="helv",
                                    text_color=self._rgb(), rotate=page.rotation)
        a.update()
        self._w().modified(i)

    def add_note(self, i, pt):
        text, ok = QInputDialog.getMultiLineText(self._w(), "Nota", "Texto del comentario:")
        if ok and text.strip():
            self._w().snapshot()
            a = self.doc[i].add_text_annot(pt, text, icon="Comment")
            a.set_colors(stroke=self._rgb())
            a.update()
            self._w().modified(i)

    def add_rect(self, i, rect):
        self._w().snapshot()
        a = self.doc[i].add_rect_annot(rect)
        a.set_colors(stroke=self._rgb())
        a.set_border(width=2)
        a.update()
        self._w().modified(i)

    def add_ink(self, i, pts):
        self._w().snapshot()
        a = self.doc[i].add_ink_annot([[(p.x, p.y) for p in pts]])
        a.set_colors(stroke=self._rgb())
        a.set_border(width=2)
        a.update()
        self._w().modified(i)

    def erase_annot_at(self, i, pt):
        page = self.doc[i]
        for a in page.annots() or []:
            if fitz.Rect(a.rect).contains(pt):
                self._w().snapshot()
                page.delete_annot(a)
                self._w().modified(i)
                return
        self._w().statusBar().showMessage("No hay ninguna anotación ahí", 2000)


# ===================================================================== diálogos
class TextAnnotDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Añadir texto")
        f = QFormLayout(self)
        self.ed = QPlainTextEdit()
        self.ed.setMinimumSize(360, 120)
        self.sp = QSpinBox()
        self.sp.setRange(4, 96)
        self.sp.setValue(12)
        f.addRow("Texto:", self.ed)
        f.addRow("Tamaño:", self.sp)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def text(self):
        return self.ed.toPlainText()

    def size(self):
        return self.sp.value()


class MetadataDialog(QDialog):
    FIELDS = [("title", "Título"), ("author", "Autor"), ("subject", "Asunto"), ("keywords", "Palabras clave")]

    def __init__(self, doc, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Propiedades del documento")
        f = QFormLayout(self)
        md = doc.metadata or {}
        self.eds = {}
        for k, label in self.FIELDS:
            e = QLineEdit(md.get(k, "") or "")
            self.eds[k] = e
            f.addRow(label + ":", e)
        info = (f"Páginas: {len(doc)}   ·   Versión: {md.get('format', '')}\n"
                f"Creador: {md.get('creator', '')}   ·   Productor: {md.get('producer', '')}\n"
                f"Cifrado: {md.get('encryption') or 'no'}")
        lb = QLabel(info)
        lb.setStyleSheet("color:#888")
        f.addRow(lb)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def values(self):
        return {k: e.text() for k, e in self.eds.items()}


class PasswordProtectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Proteger con contraseña")
        f = QFormLayout(self)
        self.user = QLineEdit()
        self.user.setEchoMode(QLineEdit.Password)
        self.owner = QLineEdit()
        self.owner.setEchoMode(QLineEdit.Password)
        self.no_print = QCheckBox("Impedir imprimir")
        self.no_copy = QCheckBox("Impedir copiar texto")
        self.no_edit = QCheckBox("Impedir modificar")
        f.addRow("Contraseña para abrir:", self.user)
        f.addRow("Contraseña de propietario:", self.owner)
        f.addRow(self.no_print)
        f.addRow(self.no_copy)
        f.addRow(self.no_edit)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)


# ===================================================================== ventana
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.doc = None
        self.path = None
        self.dirty = False
        self.undo_stack: list[bytes] = []
        self.redo_stack: list[bytes] = []
        self.settings = QSettings("PDFLigero", "PDFLigero")
        self.fm = FontManager()
        register_app_fonts(self.fm)
        self.editor = None
        self.editor_page = None
        self.editor_info = None
        self.editor_origin = None
        self.last_text_fmt = {"family": "Arial", "size": 12.0, "color": (0, 0, 0), "bold": False,
                              "italic": False, "align": 0}
        self.setWindowTitle(APP_NAME)
        self.resize(1300, 900)
        self.setAcceptDrops(True)
        ico = resource("icon.ico")
        if os.path.exists(ico):
            self.setWindowIcon(QIcon(ico))

        self.view = DocView()
        self.view.window_ref = self
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListWidget.ListMode)
        self.thumbs.setIconSize(QSize(140, 178))
        self.thumbs.setSpacing(3)
        self.thumbs.setDragEnabled(True)
        self.thumbs.setDragDropMode(QAbstractItemView.InternalMove)
        self.thumbs.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.thumbs.setMinimumWidth(175)
        self.thumbs.setMaximumWidth(260)
        self.thumbs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.thumbs.customContextMenuRequested.connect(lambda p: self.page_menu().exec(self.thumbs.mapToGlobal(p)))
        self.thumbs.itemClicked.connect(lambda it: self.view.set_current_page(self.thumbs.row(it)))
        self.thumbs.model().rowsMoved.connect(self.on_thumbs_moved)

        split = QSplitter()
        split.addWidget(self.thumbs)
        split.addWidget(self.view)
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)
        self.setStatusBar(QStatusBar())
        self.lbl_info = QLabel()
        self.statusBar().addPermanentWidget(self.lbl_info)

        self._build_actions()
        self._build_menus()
        self._build_toolbars()
        self.fmt_bar = TextFormatBar(self.fm, self)
        self.addToolBarBreak()
        self.addToolBar(self.fmt_bar)
        self.fmt_bar.hide()
        self.fmt_bar.changed.connect(self._restyle_editor)
        self.fmt_bar.apply.connect(self.commit_edit)
        self.fmt_bar.discard.connect(self.cancel_edit)
        self.fmt_bar.manage_fonts.connect(self.open_fonts)
        self.fmt_bar.download_font.connect(self.download_google_font)
        self.fmt_bar.add_font_file.connect(self.add_font_files)
        self.fmt_bar.chk_reflow.toggled.connect(lambda *_: self._restyle_editor())
        self.view.pageChanged.connect(self.on_page_changed)
        self.view.zoomChanged.connect(self.on_zoom_changed)
        self.update_ui()
        g = self.settings.value("geometry")
        if g:
            self.restoreGeometry(g)
        updater.cleanup_old()
        self._update_checker = None
        if UPDATE_REPO and "--selftest" not in sys.argv and self.settings.value("check_updates", True, type=bool):
            QTimer.singleShot(4000, lambda: self.check_updates(silent=True))

    # ------------------------------------------------------------ acciones
    def _act(self, text, slot, shortcut=None, icon=None, tip=None, checkable=False):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if icon is not None:
            a.setIcon(self.style().standardIcon(icon))
        if tip:
            a.setToolTip(tip)
            a.setStatusTip(tip)
        a.setCheckable(checkable)
        if slot:
            a.triggered.connect(slot)
        return a

    def _build_actions(self):
        S = QStyle
        self.a_open = self._act("&Abrir…", self.open_dialog, QKeySequence.Open, S.SP_DialogOpenButton)
        self.a_save = self._act("&Guardar", self.save, QKeySequence.Save, S.SP_DialogSaveButton)
        self.a_saveas = self._act("Guardar &como…", self.save_as, "Ctrl+Shift+S")
        self.a_compress = self._act("Guardar optimizado (reducir tamaño)…", self.save_compressed)
        self.a_protect = self._act("Proteger con contraseña…", self.protect)
        self.a_export_img = self._act("Exportar páginas como imágenes…", self.export_images)
        self.a_merge = self._act("Combinar varios PDF…", self.merge_pdfs)
        self.a_props = self._act("Propiedades del documento…", self.edit_metadata, "Ctrl+D")
        self.a_print = self._act("&Imprimir…", self.print_doc, QKeySequence.Print, None, "Impresión avanzada")
        self.a_close = self._act("Cerrar documento", self.close_doc, "Ctrl+W")
        self.a_quit = self._act("Salir", self.close, "Ctrl+Q")

        self.a_undo = self._act("Deshacer", self.undo, QKeySequence.Undo)
        self.a_redo = self._act("Rehacer", self.redo, QKeySequence.Redo)
        self.a_find = self._act("Buscar…", lambda: (self.ed_search.setFocus(), self.ed_search.selectAll()),
                                QKeySequence.Find)

        self.a_zin = self._act("Acercar", lambda: self.view.set_zoom(self.view.zoom * 1.2), QKeySequence.ZoomIn)
        self.a_zout = self._act("Alejar", lambda: self.view.set_zoom(self.view.zoom / 1.2), QKeySequence.ZoomOut)
        self.a_fitw = self._act("Ajustar al ancho", lambda: (setattr(self.view, "fit_mode", "width"),
                                                              self.view.apply_fit()), "Ctrl+2")
        self.a_fitp = self._act("Página completa", lambda: (setattr(self.view, "fit_mode", "page"),
                                                             self.view.apply_fit()), "Ctrl+1")
        self.a_z100 = self._act("Tamaño real", lambda: self.view.set_zoom(1.0), "Ctrl+0")
        self.a_thumbs = self._act("Panel de miniaturas", lambda v: self.thumbs.setVisible(v), "F4",
                                  checkable=True)
        self.a_thumbs.setChecked(True)
        self.a_full = self._act("Pantalla completa", self.toggle_full, "F11")
        self.a_first = self._act("Primera página", lambda: self.view.set_current_page(0), "Home")
        self.a_last = self._act("Última página", lambda: self.view.set_current_page(len(self.doc) - 1), "End")
        self.a_prev = self._act("Página anterior", lambda: self.view.set_current_page(self.view.current - 1),
                                "Ctrl+PgUp", S.SP_ArrowUp)
        self.a_next = self._act("Página siguiente", lambda: self.view.set_current_page(self.view.current + 1),
                                "Ctrl+PgDown", S.SP_ArrowDown)

        self.a_rotl = self._act("Girar a la izquierda", lambda: self.rotate_pages(-90), "Ctrl+Shift+-")
        self.a_rotr = self._act("Girar a la derecha", lambda: self.rotate_pages(90), "Ctrl+Shift++")
        self.a_del = self._act("Eliminar página(s)", self.delete_pages, "Delete")
        self.a_dup = self._act("Duplicar página", self.duplicate_page)
        self.a_blank = self._act("Insertar página en blanco", self.insert_blank)
        self.a_insert = self._act("Insertar páginas de otro PDF…", self.insert_pdf)
        self.a_insert_img = self._act("Insertar imagen como página…", self.insert_image_page)
        self.a_extract = self._act("Extraer página(s) a nuevo PDF…", self.extract_pages)
        self.a_split = self._act("Dividir PDF en archivos de N páginas…", self.split_pdf)
        self.a_mvup = self._act("Mover página arriba", lambda: self.move_page(-1), "Ctrl+Up")
        self.a_mvdn = self._act("Mover página abajo", lambda: self.move_page(1), "Ctrl+Down")
        self.a_stamp = self._act("Insertar imagen/firma en la página…", self.stamp_image)
        self.a_numbers = self._act("Añadir números de página…", self.add_page_numbers)

        self.tool_group = QActionGroup(self)
        self.tool_actions = {}
        for key, label, sc, tip in [
            ("hand", "✋ Mano", "H", "Desplazar arrastrando"),
            ("select", "𝐈 Seleccionar texto", "V", "Arrastra para copiar texto al portapapeles"),
            ("highlight", "🖍 Resaltar", "U", "Arrastra sobre el texto para resaltarlo"),
            ("edit", "✎ Editar texto", "X", "Clic en un párrafo para editarlo como en Word; clic en zona vacía "
                                            "para escribir texto nuevo"),
            ("ocr", "🔍 OCR", "O", "Arrastra un recuadro sobre una imagen o escaneo para reconocer su texto"),
            ("text", "T Comentario de texto", "T", "Clic (o arrastra un recuadro) para añadir un cuadro de texto "
                                                   "como anotación"),
            ("note", "💬 Nota", "N", "Añade un comentario emergente"),
            ("ink", "✍ Dibujo", "D", "Dibujo a mano alzada / firma"),
            ("rect", "▭ Rectángulo", "R", "Dibuja un rectángulo"),
            ("erase", "⌫ Borrar anotación", "E", "Clic sobre una anotación para eliminarla"),
        ]:
            a = self._act(label, None, sc, tip=tip + f"  ({sc})", checkable=True)
            a.triggered.connect(lambda _=False, k=key: self.set_tool(k))
            self.tool_group.addAction(a)
            self.tool_actions[key] = a
        self.tool_actions["hand"].setChecked(True)
        self.a_color = self._act("● Color", self.pick_color, tip="Color de las anotaciones")
        self._update_color_icon()

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&Archivo")
        m.addAction(self.a_open)
        self.recent_menu = m.addMenu("Abrir reciente")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        for a in (self.a_save, self.a_saveas, self.a_compress, self.a_protect):
            m.addAction(a)
        m.addSeparator()
        for a in (self.a_merge, self.a_split, self.a_export_img, self.a_props):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.a_print)
        m.addSeparator()
        m.addAction(self.a_close)
        m.addAction(self.a_quit)

        m = mb.addMenu("&Editar")
        for a in (self.a_undo, self.a_redo):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.a_find)
        m.addSeparator()
        for a in self.tool_group.actions():
            m.addAction(a)
        m.addAction(self.a_color)

        m = mb.addMenu("&Páginas")
        for a in (self.a_rotl, self.a_rotr, None, self.a_mvup, self.a_mvdn, None, self.a_dup, self.a_blank,
                  self.a_insert, self.a_insert_img, None, self.a_extract, self.a_del, None, self.a_stamp,
                  self.a_numbers):
            m.addSeparator() if a is None else m.addAction(a)

        m = mb.addMenu("&Ver")
        for a in (self.a_zin, self.a_zout, self.a_z100, self.a_fitw, self.a_fitp, None, self.a_first,
                  self.a_prev, self.a_next, self.a_last, None, self.a_thumbs, self.a_full):
            m.addSeparator() if a is None else m.addAction(a)

        m = mb.addMenu("&Herramientas")
        m.addAction(self._act("Editar texto del PDF", lambda: self.tool_actions["edit"].trigger(), None,
                              tip="Edita párrafos existentes conservando la tipografía"))
        m.addAction(self._act("Reconocer texto de una zona (OCR)", lambda: self.tool_actions["ocr"].trigger()))
        self.a_ocr_doc = self._act("Reconocer texto en todo el documento (hacer buscable)…", self.ocr_document)
        m.addAction(self.a_ocr_doc)
        m.addSeparator()
        m.addAction(self._act("Tipografías y Google Fonts…", self.open_fonts, "Ctrl+Shift+F"))

        m = mb.addMenu("A&yuda")
        m.addAction(self._act("Atajos y ayuda", self.show_help, "F1"))
        m.addAction(self._act("Registrar como lector de PDF predeterminado…", self.default_app_help))
        m.addAction(self._act("Quitar registro como lector de PDF", self.default_app_remove))
        m.addSeparator()
        self.a_upd = self._act("Buscar actualizaciones…", lambda: self.check_updates(silent=False))
        self.a_upd_auto = self._act("Avisarme al iniciar si hay una versión nueva", None, checkable=True)
        self.a_upd_auto.setChecked(self.settings.value("check_updates", True, type=bool))
        self.a_upd_auto.toggled.connect(lambda v: self.settings.setValue("check_updates", v))
        self.a_upd.setEnabled(bool(UPDATE_REPO))
        self.a_upd_auto.setEnabled(bool(UPDATE_REPO))
        m.addAction(self.a_upd)
        m.addAction(self.a_upd_auto)
        m.addSeparator()
        m.addAction(self._act("Acerca de", lambda: QMessageBox.about(
            self, APP_NAME, f"<b>{APP_NAME} {APP_VERSION}</b><br>Visor y editor de PDF con impresión avanzada.<br>"
                            "Sin cuentas, sin anuncios, sin telemetría. Las actualizaciones solo se "
                            "instalan si tú lo aceptas y se verifica su huella SHA-256.<br><br>"
                            f"Motor: PyMuPDF {fitz.VersionBind} · Qt · OCR de Windows")))

    def _build_toolbars(self):
        tb = QToolBar("Principal")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        self.addToolBar(tb)
        tb.addAction(self.a_open)
        tb.addAction(self.a_save)
        pa = tb.addAction("🖨 Imprimir")
        pa.triggered.connect(self.print_doc)
        pa.setToolTip("Impresión avanzada (Ctrl+P)")
        tb.addSeparator()
        tb.addAction(self.a_prev)
        self.sp_page = QSpinBox()
        self.sp_page.setMinimum(1)
        self.sp_page.setKeyboardTracking(False)
        self.sp_page.valueChanged.connect(lambda v: self.view.set_current_page(v - 1))
        tb.addWidget(self.sp_page)
        self.lbl_pages = QLabel(" / 0 ")
        tb.addWidget(self.lbl_pages)
        tb.addAction(self.a_next)
        tb.addSeparator()
        b = QToolButton(text="−")
        b.clicked.connect(self.a_zout.trigger)
        tb.addWidget(b)
        self.cb_zoom = QComboBox()
        self.cb_zoom.setEditable(True)
        self.cb_zoom.setMinimumWidth(110)
        for t in ("Ajustar ancho", "Página completa", "50%", "75%", "100%", "125%", "150%", "200%", "300%", "400%"):
            self.cb_zoom.addItem(t)
        self.cb_zoom.activated.connect(self.on_zoom_combo)
        self.cb_zoom.lineEdit().returnPressed.connect(self.on_zoom_combo)
        tb.addWidget(self.cb_zoom)
        b = QToolButton(text="+")
        b.clicked.connect(self.a_zin.trigger)
        tb.addWidget(b)
        tb.addSeparator()
        tb.addAction(self.a_rotl)
        tb.addAction(self.a_rotr)
        self.a_rotl.setText("⟲")
        self.a_rotr.setText("⟳")
        self.a_rotl.setToolTip("Girar página a la izquierda")
        self.a_rotr.setToolTip("Girar página a la derecha")
        tb.addSeparator()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Buscar (Ctrl+F)…")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.setMaximumWidth(220)
        self.ed_search.returnPressed.connect(self.search_next)
        self.ed_search.textChanged.connect(lambda: setattr(self, "_search_dirty", True))
        tb.addWidget(self.ed_search)
        self.lbl_search = QLabel()
        tb.addWidget(self.lbl_search)

        tb2 = QToolBar("Herramientas")
        tb2.setMovable(False)
        tb2.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBarBreak()
        self.addToolBar(tb2)
        for a in self.tool_group.actions():
            tb2.addAction(a)
        tb2.addAction(self.a_color)
        tb2.addSeparator()
        tb2.addAction(self.a_undo)
        tb2.addAction(self.a_redo)
        self._search_dirty = True

    # ------------------------------------------------------------ estado
    def update_ui(self):
        has = self.doc is not None
        for a in (self.a_save, self.a_saveas, self.a_compress, self.a_protect, self.a_export_img, self.a_props,
                  self.a_print, self.a_close, self.a_rotl, self.a_rotr, self.a_del, self.a_dup, self.a_blank,
                  self.a_insert, self.a_insert_img, self.a_extract, self.a_split, self.a_mvup, self.a_mvdn,
                  self.a_stamp, self.a_numbers, self.a_first, self.a_last, self.a_prev, self.a_next):
            a.setEnabled(has)
        self.a_undo.setEnabled(bool(self.undo_stack))
        self.a_redo.setEnabled(bool(self.redo_stack))
        name = os.path.basename(self.path) if self.path else ("Sin título" if has else "")
        self.setWindowTitle((f"{'● ' if self.dirty else ''}{name} — " if has else "") + APP_NAME)
        if has:
            self.sp_page.blockSignals(True)
            self.sp_page.setMaximum(max(1, len(self.doc)))
            self.sp_page.setValue(self.view.current + 1)
            self.sp_page.blockSignals(False)
            self.lbl_pages.setText(f" / {len(self.doc)} ")
            r = self.doc[self.view.current].rect
            self.lbl_info.setText(f"{r.width / 72 * 25.4:.0f} × {r.height / 72 * 25.4:.0f} mm")
        else:
            self.lbl_pages.setText(" / 0 ")
            self.lbl_info.setText("")

    def on_page_changed(self, i):
        self.update_ui()
        if 0 <= i < self.thumbs.count():
            self.thumbs.blockSignals(True)
            self.thumbs.setCurrentRow(i)
            self.thumbs.blockSignals(False)
            self.thumbs.scrollToItem(self.thumbs.item(i))

    def on_zoom_changed(self, z):
        if self.view.fit_mode == "width":
            t = "Ajustar ancho"
        elif self.view.fit_mode == "page":
            t = "Página completa"
        else:
            t = f"{z * 100:.0f}%"
        self.cb_zoom.setEditText(t)

    def on_zoom_combo(self, *a):
        t = self.cb_zoom.currentText().strip()
        if t.startswith("Ajustar"):
            self.view.fit_mode = "width"
            self.view.apply_fit()
        elif t.startswith("Página"):
            self.view.fit_mode = "page"
            self.view.apply_fit()
        else:
            try:
                self.view.set_zoom(float(t.replace("%", "").replace(",", ".")) / 100)
            except ValueError:
                pass

    def set_tool(self, k):
        if k != "edit" and self.editor is not None:
            self.commit_edit()
        self.view.tool = k
        self.fmt_bar.setVisible(k == "edit")
        self.statusBar().showMessage(self.tool_actions[k].statusTip(), 4000)

    def pick_color(self):
        c = QColorDialog.getColor(self.view.annot_color, self, "Color de anotación")
        if c.isValid():
            self.view.annot_color = c
            self._update_color_icon()

    def _update_color_icon(self):
        pm = QPixmap(16, 16)
        pm.fill(self.view.annot_color if hasattr(self, "view") else Qt.red)
        self.a_color.setIcon(QIcon(pm))

    # ------------------------------------------------------------ miniaturas
    def build_thumbs(self):
        self.thumbs.clear()
        if not self.doc:
            return
        for i in range(len(self.doc)):
            it = QListWidgetItem()
            it.setToolTip(f"Página {i + 1}")
            it.setSizeHint(QSize(150, 184))
            self.thumbs.addItem(it)
        self._thumb_next = 0
        QTimer.singleShot(0, self._render_thumbs_batch)

    def _thumb_icon(self, i):
        page = self.doc[i]
        z = min(138 / page.rect.width, 155 / page.rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888)
        canvas = QPixmap(140, 178)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        x = (140 - img.width()) // 2
        p.drawImage(x, 0, img)
        p.setPen(QColor(150, 150, 150))
        p.drawRect(x, 0, img.width() - 1, img.height() - 1)
        p.setPen(self.palette().color(QPalette.Text))
        p.drawText(QRect(0, 158, 140, 20), Qt.AlignCenter, str(i + 1))
        p.end()
        return QIcon(canvas)

    def _render_thumbs_batch(self):
        if not self.doc:
            return
        end = min(len(self.doc), self._thumb_next + 8)
        for i in range(self._thumb_next, end):
            if i < self.thumbs.count():
                self.thumbs.item(i).setIcon(self._thumb_icon(i))
        self._thumb_next = end
        if end < len(self.doc):
            QTimer.singleShot(10, self._render_thumbs_batch)

    def refresh_thumb(self, i):
        if 0 <= i < self.thumbs.count():
            self.thumbs.item(i).setIcon(self._thumb_icon(i))

    def on_thumbs_moved(self, parent, start, end, dest, row):
        if not self.doc:
            return
        self.snapshot()
        # mover el bloque start..end antes de 'row' (índices previos al movimiento)
        n = end - start + 1
        order = list(range(len(self.doc)))
        block = order[start:end + 1]
        rest = order[:start] + order[end + 1:]
        ins = row if row <= start else row - n
        new = rest[:ins] + block + rest[ins:]
        self.doc.select(new)
        self.modified(None, structure=True, keep=ins)

    def selected_pages(self):
        rows = sorted({self.thumbs.row(it) for it in self.thumbs.selectedItems()})
        if not rows or (self.view.current not in rows and self.thumbs.hasFocus() is False):
            return [self.view.current]
        return rows

    def page_menu(self):
        m = QMenu(self)
        for a in (self.a_rotl, self.a_rotr, None, self.a_mvup, self.a_mvdn, None, self.a_dup, self.a_blank,
                  self.a_insert, self.a_insert_img, None, self.a_extract, self.a_del, None, self.a_print):
            m.addSeparator() if a is None else m.addAction(a)
        return m

    # ------------------------------------------------------------ deshacer
    def snapshot(self):
        if not self.doc:
            return
        try:
            self.undo_stack.append(self.doc.tobytes(garbage=0))
        except Exception:
            return
        if len(self.undo_stack) > 25:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.update_ui()

    def _restore(self, data: bytes):
        self._close_editor()
        page = self.view.current
        self.doc = fitz.open("pdf", data)
        self.view.set_document(self.doc, keep_page=page)
        self.build_thumbs()
        self.dirty = True
        self.update_ui()

    def undo(self):
        if self.undo_stack and self.doc:
            self.redo_stack.append(self.doc.tobytes(garbage=0))
            self._restore(self.undo_stack.pop())

    def redo(self):
        if self.redo_stack and self.doc:
            self.undo_stack.append(self.doc.tobytes(garbage=0))
            self._restore(self.redo_stack.pop())

    def modified(self, page_index, structure=False, keep=None):
        if structure and self.editor is not None:
            self.cancel_edit()
        self.dirty = True
        if structure:
            cur = self.view.current if keep is None else keep
            self.view.set_document(self.doc, keep_page=cur)
            self.build_thumbs()
            self._search_dirty = True
        elif page_index is not None:
            self.view.refresh_page(page_index)
            self.refresh_thumb(page_index)
        self.update_ui()

    # ------------------------------------------------------------ archivo
    def open_dialog(self):
        last = self.settings.value("last_dir", os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(self, "Abrir PDF", last,
                                              "Documentos (*.pdf *.xps *.epub *.cbz *.fb2);;PDF (*.pdf);;Todos (*.*)")
        if path:
            self.open_file(path)

    def open_file(self, path):
        if not self.maybe_save():
            return
        try:
            doc = fitz.open(path)
        except Exception as ex:
            QMessageBox.critical(self, "Error", f"No se pudo abrir el archivo:\n{ex}")
            return
        if doc.needs_pass:
            for _ in range(3):
                pw, ok = QInputDialog.getText(self, "Documento protegido",
                                              f"«{os.path.basename(path)}» está protegido.\nContraseña:",
                                              QLineEdit.Password)
                if not ok:
                    return
                if doc.authenticate(pw):
                    break
            else:
                QMessageBox.warning(self, "Contraseña", "Contraseña incorrecta.")
                return
        if not doc.is_pdf:
            # convertir a PDF para poder editar
            doc = fitz.open("pdf", doc.convert_to_pdf())
            path = os.path.splitext(path)[0] + ".pdf"
            self.path = None
        else:
            self.path = path
        self.doc = doc
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.dirty = False
        self.view.fit_mode = "width"
        self.view.current = 0
        self.view.set_document(doc)
        self.build_thumbs()
        self._search_dirty = True
        self.settings.setValue("last_dir", os.path.dirname(path))
        self._add_recent(path)
        self.update_ui()

    def _add_recent(self, path):
        rec = [p for p in (self.settings.value("recent", []) or []) if p != path]
        rec.insert(0, path)
        self.settings.setValue("recent", rec[:12])

    def _fill_recent(self):
        self.recent_menu.clear()
        rec = self.settings.value("recent", []) or []
        if isinstance(rec, str):
            rec = [rec]
        for p in rec:
            if os.path.exists(p):
                a = self.recent_menu.addAction(os.path.basename(p) + "   —   " + os.path.dirname(p))
                a.triggered.connect(lambda _=False, x=p: self.open_file(x))
        if not self.recent_menu.actions():
            self.recent_menu.addAction("(vacío)").setEnabled(False)

    def _write(self, path, **kw):
        """Guarda de forma segura (archivo temporal + reemplazo)."""
        same = self.path and os.path.abspath(path) == os.path.abspath(self.path)
        opts = dict(garbage=3, deflate=True)
        opts.update(kw)
        if same:
            fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=os.path.dirname(path))
            os.close(fd)
            self.doc.save(tmp, **opts)
            data = None
            page = self.view.current
            self.doc.close()
            try:
                os.replace(tmp, path)
            except PermissionError:
                data = open(tmp, "rb").read()
                os.remove(tmp)
                QMessageBox.critical(self, "Error", "El archivo está abierto en otro programa; "
                                                    "usa «Guardar como».")
            if data is not None:
                self.doc = fitz.open("pdf", data)
            else:
                self.doc = fitz.open(path)
            self.view.set_document(self.doc, keep_page=page)
            self.build_thumbs()
            return data is None
        self.doc.save(path, **opts)
        return True

    def save(self):
        if not self.doc:
            return False
        if not self.path:
            return self.save_as()
        try:
            ok = self._write(self.path)
        except Exception as ex:
            QMessageBox.critical(self, "Error", f"No se pudo guardar:\n{ex}")
            return False
        if ok:
            self.dirty = False
            self.statusBar().showMessage("Guardado", 2500)
        self.update_ui()
        return ok

    def save_as(self):
        if not self.doc:
            return False
        start = self.path or os.path.join(self.settings.value("last_dir", ""), "documento.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Guardar como", start, "PDF (*.pdf)")
        if not path:
            return False
        try:
            self._write(path)
        except Exception as ex:
            QMessageBox.critical(self, "Error", f"No se pudo guardar:\n{ex}")
            return False
        if not (self.path and os.path.abspath(path) == os.path.abspath(self.path)):
            page = self.view.current
            self.doc.close()
            self.doc = fitz.open(path)
            self.view.set_document(self.doc, keep_page=page)
            self.build_thumbs()
        self.path = path
        self.dirty = False
        self._add_recent(path)
        self.update_ui()
        return True

    def save_compressed(self):
        if not self.doc:
            return
        base = os.path.splitext(self.path or "documento.pdf")[0] + "_optimizado.pdf"
        path, _ = QFileDialog.getSaveFileName(self, "Guardar optimizado", base, "PDF (*.pdf)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            tmp = fitz.open("pdf", self.doc.tobytes())
            try:
                tmp.subset_fonts()
            except Exception:
                pass
            try:
                tmp.rewrite_images(dpi_threshold=200, dpi_target=150, quality=75)
            except Exception:
                pass
            tmp.save(path, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True,
                     use_objstms=1)
            tmp.close()
        except Exception as ex:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Error", str(ex))
            return
        QApplication.restoreOverrideCursor()
        before = len(self.doc.tobytes())
        after = os.path.getsize(path)
        QMessageBox.information(self, "Optimizado",
                                f"Tamaño: {before / 1e6:.2f} MB → {after / 1e6:.2f} MB "
                                f"({(1 - after / max(1, before)) * 100:.0f} % menos)")

    def protect(self):
        dlg = PasswordProtectDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        user, owner = dlg.user.text(), dlg.owner.text() or dlg.user.text()
        if not user and not owner:
            QMessageBox.warning(self, "Contraseña", "Indica al menos una contraseña.")
            return
        perm = fitz.PDF_PERM_ACCESSIBILITY
        if not dlg.no_print.isChecked():
            perm |= fitz.PDF_PERM_PRINT | fitz.PDF_PERM_PRINT_HQ
        if not dlg.no_copy.isChecked():
            perm |= fitz.PDF_PERM_COPY
        if not dlg.no_edit.isChecked():
            perm |= fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ANNOTATE | fitz.PDF_PERM_FORM | fitz.PDF_PERM_ASSEMBLE
        base = os.path.splitext(self.path or "documento.pdf")[0] + "_protegido.pdf"
        path, _ = QFileDialog.getSaveFileName(self, "Guardar PDF protegido", base, "PDF (*.pdf)")
        if not path:
            return
        try:
            self.doc.save(path, garbage=3, deflate=True, encryption=fitz.PDF_ENCRYPT_AES_256,
                          user_pw=user, owner_pw=owner, permissions=perm)
            QMessageBox.information(self, "Protegido", f"Guardado en:\n{path}")
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex))

    def export_images(self):
        if not self.doc:
            return
        d = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if not d:
            return
        dpi, ok = QInputDialog.getInt(self, "Resolución", "Puntos por pulgada:", 150, 50, 600)
        if not ok:
            return
        fmt, ok = QInputDialog.getItem(self, "Formato", "Formato de imagen:", ["png", "jpg"], 0, False)
        if not ok:
            return
        base = os.path.splitext(os.path.basename(self.path or "pagina"))[0]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        for i, page in enumerate(self.doc):
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            out = os.path.join(d, f"{base}_{i + 1:03d}.{fmt}")
            if fmt == "jpg":
                pix.save(out, jpg_quality=90)
            else:
                pix.save(out)
        QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(f"{len(self.doc)} imágenes exportadas a {d}", 5000)

    def merge_pdfs(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Elige los PDF a combinar (en orden)",
                                                self.settings.value("last_dir", ""), "PDF (*.pdf)")
        if not files:
            return
        if len(files) == 1 and not self.doc:
            self.open_file(files[0])
            return
        out = fitz.open()
        if self.doc:
            r = QMessageBox.question(self, "Combinar", "¿Incluir primero el documento abierto?")
            if r == QMessageBox.Yes:
                out.insert_pdf(self.doc)
        for f in files:
            try:
                src = fitz.open(f)
                out.insert_pdf(src)
                src.close()
            except Exception as ex:
                QMessageBox.warning(self, "Combinar", f"Se omitió {os.path.basename(f)}:\n{ex}")
        path, _ = QFileDialog.getSaveFileName(self, "Guardar PDF combinado", "combinado.pdf", "PDF (*.pdf)")
        if path:
            out.save(path, garbage=3, deflate=True)
            out.close()
            self.open_file(path)

    def split_pdf(self):
        if not self.doc:
            return
        n, ok = QInputDialog.getInt(self, "Dividir", "Páginas por archivo:", 1, 1, len(self.doc))
        if not ok:
            return
        d = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if not d:
            return
        base = os.path.splitext(os.path.basename(self.path or "documento"))[0]
        k = 0
        for s in range(0, len(self.doc), n):
            out = fitz.open()
            out.insert_pdf(self.doc, from_page=s, to_page=min(s + n, len(self.doc)) - 1)
            k += 1
            out.save(os.path.join(d, f"{base}_parte{k:03d}.pdf"), garbage=3, deflate=True)
            out.close()
        self.statusBar().showMessage(f"Se crearon {k} archivos en {d}", 5000)

    def edit_metadata(self):
        if not self.doc:
            return
        dlg = MetadataDialog(self.doc, self)
        if dlg.exec() == QDialog.Accepted:
            md = dict(self.doc.metadata or {})
            md.update(dlg.values())
            self.snapshot()
            self.doc.set_metadata({k: v for k, v in md.items() if k in (
                "title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate")})
            self.modified(None)

    def close_doc(self):
        if not self.maybe_save():
            return
        self.doc = None
        self.path = None
        self.dirty = False
        self.view.set_document(None)
        self.thumbs.clear()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.update_ui()

    def maybe_save(self):
        if not (self.doc and self.dirty):
            return True
        r = QMessageBox.question(self, "Cambios sin guardar", "¿Guardar los cambios del documento?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Save:
            return self.save()
        return r == QMessageBox.Discard

    # ------------------------------------------------------------ edición de texto
    def _z(self):
        return self.view.zoom * BASE_SCALE

    def edit_click(self, pw, pos):
        if self.editor is not None:
            if self.editor_page is pw and self.editor.geometry().contains(pos.toPoint()):
                return
            self.commit_edit()
            return
        info = find_block(pw.page, pw.to_pdf(pos))
        if info and info["garbled"]:
            QMessageBox.warning(
                self, "Editar texto",
                "Este texto usa una tipografía sin tabla de caracteres (habitual en PDF generados por "
                "algunos programas), así que no se puede leer ni editar con fiabilidad.\n\n"
                "Alternativa: usa la herramienta OCR sobre esa zona para convertirlo en texto editable.")
            return
        self.open_editor(pw, info, pos)

    def open_editor(self, pw, info, pos):
        z = self._z()
        if info:
            r = pw.pdf_rect_to_widget(info["rect"])
            fmt = {"size": info["size"], "color": info["color"], "bold": info["bold"],
                   "italic": info["italic"], "align": info["align"]}
            label = info["font"].split("+", 1)[-1]
            text = info["text"]
        else:
            fmt = dict(self.last_text_fmt)
            w = max(120.0, min(pw.width() - pos.x() - 8, 340 * z / BASE_SCALE))
            r = QRectF(pos.x(), pos.y() - fmt["size"] * z * 0.6, w, fmt["size"] * z * 1.6)
            label = None
            text = ""
        ed = InlineEditor(pw)
        pad = 4
        ed.setGeometry(int(r.x()) - pad, int(r.y()) - pad, int(r.width()) + 2 * pad + 6, int(r.height()) + 2 * pad)
        ed.min_h = int(r.height()) + 2 * pad
        ed.min_w = int(r.width()) + 2 * pad + 6
        self.editor, self.editor_page, self.editor_info, self.editor_origin = ed, pw, info, r
        self.fmt_bar.load(label or "(texto nuevo)", fmt["size"], fmt["color"], fmt["bold"], fmt["italic"],
                          fmt["align"])
        self.fmt_bar.chk_reflow.blockSignals(True)
        self.fmt_bar.chk_reflow.setChecked(False)
        self.fmt_bar.chk_reflow.setEnabled(bool(info))
        self.fmt_bar.chk_reflow.blockSignals(False)
        if not info:
            i = self.fmt_bar.cb_font.findData(self.last_text_fmt["family"])
            if i >= 0:
                self.fmt_bar.cb_font.setCurrentIndex(i)
        self._refresh_detection()
        self.fmt_bar.show()
        ed.setPlainText(text)
        self._restyle_editor()
        ed.commit.connect(self.commit_edit)
        ed.cancel.connect(self.cancel_edit)
        ed.show()
        ed.setFocus()
        ed.moveCursor(ed.textCursor().MoveOperation.End)
        self.statusBar().showMessage(
            ("Editando texto en «%s». Cada línea se queda en su sitio. " % label if label else "Texto nuevo. ")
            + "Ctrl+Intro o clic fuera para aplicar · Esc para cancelar", 10000)

    def _detect(self, info, page):
        return [self.fm.availability(f, fl, self.doc, page) for f, fl in info["fonts"][:4]]

    def _refresh_detection(self):
        if self.editor is None:
            return
        info = self.editor_info
        self.fmt_bar.set_detection(self._detect(info, self.editor_page.page) if info else None)

    def _restyle_editor(self):
        if self.editor is None:
            return
        fam = self.fmt_bar.family_choice()
        info = self.editor_info
        if fam == TextFormatBar.ORIGINAL:
            fam = qt_family_for(self.fm, info["font"], info["flags"]) if info else self.last_text_fmt["family"]
        self.editor.set_wrap(self.fmt_bar.chk_reflow.isChecked() or info is None)
        self.editor.apply_style(fam, self.fmt_bar.sp_size.value() * self._z(), self.fmt_bar.color,
                                self.fmt_bar.b_bold.isChecked(), self.fmt_bar.b_italic.isChecked(),
                                self.fmt_bar.cb_align.currentIndex())

    def _close_editor(self):
        if self.editor is not None:
            self.editor.hide()
            self.editor.deleteLater()
        self.editor = self.editor_page = self.editor_info = self.editor_origin = None
        if hasattr(self, "fmt_bar"):
            self.fmt_bar.set_detection(None)

    def cancel_edit(self):
        self._close_editor()
        self.statusBar().showMessage("Edición cancelada", 2000)

    def download_google_font(self, family):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.fm.google_download(family)
        except Exception as ex:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Google Fonts", f"No se pudo descargar «{family}»:\n{ex}")
            return False
        QApplication.restoreOverrideCursor()
        register_app_fonts(self.fm)
        self.fmt_bar.reload_fonts(self.editor_info["font"].split("+", 1)[-1] if self.editor_info else None)
        self._refresh_detection()
        self._restyle_editor()
        self.statusBar().showMessage(f"Tipografía «{family}» descargada", 4000)
        return True

    def add_font_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Añadir tipografías (.ttf / .otf)",
                                                self.settings.value("font_dir", os.path.expanduser("~")),
                                                "Tipografías (*.ttf *.otf)")
        if not files:
            return False
        self.settings.setValue("font_dir", os.path.dirname(files[0]))
        try:
            fams = self.fm.import_files(files)
        except Exception as ex:
            QMessageBox.warning(self, "Tipografías", f"No se pudo añadir:\n{ex}")
            return False
        register_app_fonts(self.fm)
        self.fmt_bar.reload_fonts(self.editor_info["font"].split("+", 1)[-1] if self.editor_info else None)
        self._refresh_detection()
        self._restyle_editor()
        self.statusBar().showMessage("Tipografía añadida: " + ", ".join(fams), 5000)
        return True

    def _ensure_fonts(self, page, fonts) -> bool:
        """Antes de escribir: ofrece descargar o añadir las tipografías que falten.
        Devuelve False si el usuario cancela."""
        for f, fl in fonts:
            a = self.fm.availability(f, fl, self.doc, page)
            if a["status"] == "google":
                r = QMessageBox.question(
                    self, "Tipografía no instalada",
                    f"El texto usa «{a['name']}», que no está en tu equipo pero es gratuita en Google Fonts "
                    f"(«{a['google']}»).\n\n¿Descargarla para que quede igual que el original?",
                    QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
                if r == QMessageBox.Cancel:
                    return False
                if r == QMessageBox.Yes:
                    self.download_google_font(a["google"])
            elif a["status"] == "missing":
                box = QMessageBox(self)
                box.setWindowTitle("Tipografía no instalada")
                box.setIcon(QMessageBox.Warning)
                box.setText(f"El texto usa «{a['name']}», que no está en tu equipo ni en Google Fonts.")
                box.setInformativeText("Si tienes el archivo de la tipografía (.ttf u .otf) añádelo y el texto "
                                       "quedará igual. Si no, se usará una parecida y podría notarse la diferencia.")
                b_file = box.addButton("Tengo el archivo…", QMessageBox.ActionRole)
                b_sub = box.addButton("Usar una parecida", QMessageBox.AcceptRole)
                box.addButton("Cancelar", QMessageBox.RejectRole)
                box.exec()
                if box.clickedButton() is b_file:
                    self.add_font_files()
                elif box.clickedButton() is not b_sub:
                    return False
        return True

    def commit_edit(self):
        if self.editor is None:
            return
        ed, pw, info, r = self.editor, self.editor_page, self.editor_info, self.editor_origin
        text = ed.toPlainText().rstrip()
        bar = self.fmt_bar
        fam = bar.family_choice()
        size = bar.sp_size.value()
        color = bar.rgb()
        bold, italic, align = bar.b_bold.isChecked(), bar.b_italic.isChecked(), bar.cb_align.currentIndex()
        reflow = bar.chk_reflow.isChecked()
        unchanged_fmt = info is not None and fam == TextFormatBar.ORIGINAL and abs(size - info["size"]) < 0.05 \
            and (bold, italic, align) == (info["bold"], info["italic"], info["align"]) \
            and all(abs(a - b) < 0.01 for a, b in zip(color, info["color"]))
        if (info is None and not text) or (info is not None and text == info["text"] and unchanged_fmt and not reflow):
            self._close_editor()
            return
        page = pw.page
        # comprobar tipografías antes de tocar nada (se puede cancelar sin perder lo escrito)
        if info and fam == TextFormatBar.ORIGINAL:
            needed = info["fonts"]
        else:
            needed = [(fam if fam != TextFormatBar.ORIGINAL else self.last_text_fmt["family"], 0)]
        ed.hide()
        if not self._ensure_fonts(page, needed):
            ed.show()
            ed.setFocus()
            return
        self._close_editor()
        subs = []
        try:
            self.snapshot()
            if info and not reflow:
                override = None if unchanged_fmt else {
                    "family": None if fam == TextFormatBar.ORIGINAL else fam,
                    "bold": bold, "italic": italic, "size": size, "color": color}
                if override is None or not unchanged_fmt:
                    info = dict(info)
                    info["align"] = align
                subs = edit_lines(page, info, text, self.fm, self.doc, override)
                label = "tipografía original conservada" if not subs else \
                    "sustituida: " + ", ".join(f"{a} → {b}" for a, b in subs[:3])
            elif info:
                paras = [" ".join(l.strip() for l in p.split("\n")) for p in text.split("\n\n")]
                spec = self.fm.resolve(self.doc, page, info["font"], info["flags"], text or "x",
                                       want_family=None if fam == TextFormatBar.ORIGINAL else fam,
                                       bold=bold, italic=italic)
                replace_block(page, info, "\n".join(paras), spec, size, color, align)
                label = spec["label"]
            else:
                base = fam if fam != TextFormatBar.ORIGINAL else self.last_text_fmt["family"]
                spec = self.fm.resolve(self.doc, page, base, 0, text, want_family=base, bold=bold, italic=italic)
                z = self._z()
                rr = fitz.Rect(r.x() / z, r.y() / z, r.right() / z, r.bottom() / z) * page.derotation_matrix
                rr.normalize()
                write_text(page, rr, text, spec, size, color, align, rotate=page.rotation)
                self.last_text_fmt = {"family": base, "size": size, "color": color, "bold": bold,
                                      "italic": italic, "align": align}
                label = spec["label"]
        except Exception as ex:
            QMessageBox.critical(self, "Editar texto", f"No se pudo aplicar el cambio:\n{ex}")
            if self.undo_stack:
                self._restore(self.undo_stack.pop())
            return
        self.modified(pw.index)
        self.statusBar().showMessage(f"Texto aplicado · {label}" if text else "Texto eliminado", 7000)

    # ------------------------------------------------------------ OCR
    def ocr_zone(self, index, rect_rot):
        page = self.doc[index]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            lines = ocr_mod.ocr_region(page, rect_rot)
        except ocr_mod.OcrUnavailable as ex:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "OCR", str(ex))
            return
        except Exception as ex:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "OCR", f"Error en el reconocimiento:\n{ex}")
            return
        QApplication.restoreOverrideCursor()
        if not lines:
            QMessageBox.information(self, "OCR", "No se ha reconocido texto en esa zona.")
            return
        dlg = OcrDialog(lines, self.fm, self)
        if dlg.exec() != QDialog.Accepted or dlg.action not in ("convert", "searchable"):
            if dlg.action == "copy":
                self.statusBar().showMessage("Texto copiado al portapapeles", 3000)
            return
        edited = dlg.text().split("\n")
        fam = dlg.cb_font.currentText()
        color = (dlg.color.redF(), dlg.color.greenF(), dlg.color.blueF())
        self.snapshot()
        try:
            spec = self._resolve_font(page, fam, 0, dlg.text(), fam, False, False)
            if len(edited) == len(lines):
                new_lines = []
                for t, (orig, lr, words) in zip(edited, lines):
                    new_lines.append((t, lr, words if t == orig else [(t, lr)]))
                ocr_lines_to_text(page, rect_rot, new_lines, spec, color, cover=True,
                                  invisible=dlg.action == "searchable")
            else:
                ur = fitz.Rect(rect_rot) * page.derotation_matrix
                ur.normalize()
                if dlg.action == "convert":
                    from pdf_edit import background_color
                    page.draw_rect(ur, color=None, fill=background_color(page, rect_rot), overlay=True)
                size = max(6.0, min(lines[0][1].height * 0.8, 24))
                write_text(page, ur, dlg.text(), spec, size, color, 0, rotate=page.rotation,
                           render_mode=3 if dlg.action == "searchable" else 0, allow_widen=False)
        except Exception as ex:
            QMessageBox.critical(self, "OCR", f"No se pudo insertar el texto:\n{ex}")
            return
        self.modified(index)
        self.statusBar().showMessage(
            "Texto convertido: usa «Editar texto» para modificarlo" if dlg.action == "convert"
            else "Capa de texto añadida: ya puedes buscar y seleccionar", 6000)

    def ocr_document(self):
        if not self.doc:
            return
        pending = [i for i in range(len(self.doc)) if not ocr_mod.page_has_text(self.doc[i])]
        if not pending:
            QMessageBox.information(self, "OCR", "Todas las páginas ya tienen texto seleccionable.")
            return
        if QMessageBox.question(self, "OCR", f"{len(pending)} página(s) no tienen texto (probablemente escaneadas).\n"
                                "¿Reconocer su texto para poder buscar y copiar?") != QMessageBox.Yes:
            return
        from PySide6.QtWidgets import QProgressDialog
        prog = QProgressDialog("Reconociendo texto…", "Cancelar", 0, len(pending), self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)

        def cb(k, n):
            prog.setValue(k)
            prog.setLabelText(f"Reconociendo página {pending[k] + 1} ({k + 1} de {n})…")
            QApplication.processEvents()
            return not prog.wasCanceled()
        self.snapshot()
        try:
            spec = self.fm.resolve(self.doc, self.doc[pending[0]], "Arial", 0, "abc", want_family="Arial")
            n = make_searchable(self.doc, pending, spec, cb)
        except ocr_mod.OcrUnavailable as ex:
            prog.close()
            QMessageBox.warning(self, "OCR", str(ex))
            return
        prog.setValue(len(pending))
        self.modified(None, structure=True)
        QMessageBox.information(self, "OCR", f"Se añadió texto buscable a {n} página(s).")

    def open_fonts(self):
        dlg = FontsDialog(self.fm, self.doc, self)
        dlg.exec()
        self.fm.reload()
        register_app_fonts(self.fm)
        self.fmt_bar.reload_fonts()

    # ------------------------------------------------------------ actualizaciones
    def check_updates(self, silent=True):
        if not UPDATE_REPO or self._update_checker is not None:
            return
        import time
        if silent:
            last = float(self.settings.value("last_update_check", 0) or 0)
            if time.time() - last < 20 * 3600:
                return
        self.settings.setValue("last_update_check", time.time())
        c = updater.UpdateChecker()
        self._update_checker = c

        def found(info):
            self._update_checker = None
            if silent and self.settings.value("skip_version", "") == info["version"]:
                return
            self.offer_update(info)

        def nothing():
            self._update_checker = None
            if not silent:
                QMessageBox.information(self, "Actualizaciones", f"Tienes la última versión ({APP_VERSION}).")

        def failed(msg):
            self._update_checker = None
            if not silent:
                QMessageBox.warning(self, "Actualizaciones", f"No se pudo comprobar:\n{msg}")
        c.found.connect(found)
        c.nothing.connect(nothing)
        c.failed.connect(failed)
        c.start()

    def offer_update(self, info):
        notes = info["notes"].strip()
        if len(notes) > 900:
            notes = notes[:900] + "…"
        box = QMessageBox(self)
        box.setWindowTitle("Actualización disponible")
        box.setIcon(QMessageBox.Information)
        box.setText(f"<b>Hay una versión nueva de {APP_NAME}: {info['version']}</b><br>"
                    f"Tienes la {APP_VERSION}.")
        box.setInformativeText(notes or "Correcciones y mejoras.")
        b_now = box.addButton("Actualizar ahora", QMessageBox.AcceptRole)
        box.addButton("Más tarde", QMessageBox.RejectRole)
        b_skip = box.addButton("Omitir esta versión", QMessageBox.DestructiveRole)
        box.exec()
        if box.clickedButton() is b_skip:
            self.settings.setValue("skip_version", info["version"])
            return
        if box.clickedButton() is not b_now:
            return
        if not updater.is_frozen():
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl(info["page"]))
            return
        if not self.maybe_save():
            return
        from PySide6.QtWidgets import QProgressDialog
        prog = QProgressDialog("Descargando actualización…", "Cancelar", 0, 100, self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)

        def cb(done, total):
            prog.setValue(int(done * 100 / total) if total else 0)
            QApplication.processEvents()
            return not prog.wasCanceled()
        try:
            new_exe = updater.download(info, cb)
        except InterruptedError:
            return
        except Exception as ex:
            prog.close()
            QMessageBox.critical(self, "Actualización", str(ex))
            return
        prog.close()
        try:
            updater.install_and_restart(new_exe, [self.path] if self.path else [])
        except Exception as ex:
            QMessageBox.critical(self, "Actualización", f"No se pudo instalar:\n{ex}")
            return
        self.dirty = False
        self.close()

    def closeEvent(self, e):
        if self.maybe_save():
            self.settings.setValue("geometry", self.saveGeometry())
            e.accept()
        else:
            e.ignore()

    # ------------------------------------------------------------ imprimir
    def print_doc(self):
        if not self.doc:
            return
        name = os.path.basename(self.path) if self.path else "Documento"
        dlg = AdvancedPrintDialog(self.doc, name, self.view.current, self)
        dlg.exec()

    # ------------------------------------------------------------ páginas
    def rotate_pages(self, deg):
        if not self.doc:
            return
        self.snapshot()
        pages = self.selected_pages()
        for i in pages:
            p = self.doc[i]
            p.set_rotation((p.rotation + deg) % 360)
        for i in pages:
            self.view.refresh_page(i)
            self.refresh_thumb(i)
        self.dirty = True
        self.update_ui()

    def delete_pages(self):
        if not self.doc:
            return
        pages = self.selected_pages()
        if len(pages) >= len(self.doc):
            QMessageBox.warning(self, "Eliminar", "No se pueden eliminar todas las páginas.")
            return
        txt = f"la página {pages[0] + 1}" if len(pages) == 1 else f"{len(pages)} páginas"
        if QMessageBox.question(self, "Eliminar", f"¿Eliminar {txt}?") != QMessageBox.Yes:
            return
        self.snapshot()
        self.doc.delete_pages(pages)
        self.modified(None, structure=True, keep=min(pages[0], len(self.doc) - 1))

    def duplicate_page(self):
        if not self.doc:
            return
        self.snapshot()
        i = self.view.current
        self.doc.fullcopy_page(i, i + 1)
        self.modified(None, structure=True, keep=i + 1)

    def insert_blank(self):
        if not self.doc:
            return
        self.snapshot()
        i = self.view.current
        r = self.doc[i].rect
        self.doc.new_page(i + 1, width=r.width, height=r.height)
        self.modified(None, structure=True, keep=i + 1)

    def insert_pdf(self):
        if not self.doc:
            return
        f, _ = QFileDialog.getOpenFileName(self, "Insertar PDF", self.settings.value("last_dir", ""), "PDF (*.pdf)")
        if not f:
            return
        try:
            src = fitz.open(f)
        except Exception as ex:
            QMessageBox.critical(self, "Error", str(ex))
            return
        rng, ok = QInputDialog.getText(self, "Páginas", f"Páginas a insertar (1–{len(src)}), vacío = todas:")
        if not ok:
            return
        from print_engine import parse_range
        try:
            sel = parse_range(rng, len(src))
        except ValueError:
            QMessageBox.warning(self, "Páginas", "Intervalo no válido")
            return
        self.snapshot()
        at = self.view.current + 1
        tmp = fitz.open()
        tmp.insert_pdf(src)
        tmp.select(sel)
        self.doc.insert_pdf(tmp, start_at=at)
        tmp.close()
        src.close()
        self.modified(None, structure=True, keep=at)

    def insert_image_page(self):
        if not self.doc:
            return
        f, _ = QFileDialog.getOpenFileName(self, "Imagen", "", "Imágenes (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.gif)")
        if not f:
            return
        self.snapshot()
        at = self.view.current + 1
        r = self.doc[self.view.current].rect
        page = self.doc.new_page(at, width=r.width, height=r.height)
        page.insert_image(page.rect + (18, 18, -18, -18), filename=f, keep_proportion=True)
        self.modified(None, structure=True, keep=at)

    def stamp_image(self):
        if not self.doc:
            return
        f, _ = QFileDialog.getOpenFileName(self, "Imagen o firma (PNG con transparencia recomendado)", "",
                                           "Imágenes (*.png *.jpg *.jpeg *.bmp)")
        if not f:
            return
        QMessageBox.information(self, "Colocar imagen",
                                "Arrastra un recuadro en la página donde quieras colocar la imagen.")
        self._pending_stamp = f
        self.view.tool = "stamp"
        for p in self.view.pages:
            p.setCursor(Qt.CrossCursor)

    def extract_pages(self):
        if not self.doc:
            return
        pages = self.selected_pages()
        default = ",".join(str(p + 1) for p in pages)
        rng, ok = QInputDialog.getText(self, "Extraer", f"Páginas a extraer (1–{len(self.doc)}):", text=default)
        if not ok:
            return
        from print_engine import parse_range
        try:
            sel = parse_range(rng, len(self.doc))
        except ValueError:
            QMessageBox.warning(self, "Extraer", "Intervalo no válido")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Guardar páginas extraídas", "extraido.pdf", "PDF (*.pdf)")
        if not path:
            return
        out = fitz.open()
        out.insert_pdf(self.doc)
        out.select(sel)
        out.save(path, garbage=3, deflate=True)
        out.close()
        self.statusBar().showMessage(f"Guardado {path}", 4000)

    def move_page(self, delta):
        if not self.doc:
            return
        i = self.view.current
        j = i + delta
        if not (0 <= j < len(self.doc)):
            return
        self.snapshot()
        order = list(range(len(self.doc)))
        order[i], order[j] = order[j], order[i]
        self.doc.select(order)
        self.modified(None, structure=True, keep=j)

    def add_page_numbers(self):
        if not self.doc:
            return
        fmt, ok = QInputDialog.getText(self, "Números de página",
                                       "Formato ({n} = número, {t} = total):", text="{n} / {t}")
        if not ok or not fmt:
            return
        pos, ok = QInputDialog.getItem(self, "Posición", "Posición:",
                                       ["Abajo centro", "Abajo derecha", "Arriba derecha", "Arriba centro"], 0, False)
        if not ok:
            return
        self.snapshot()
        t = len(self.doc)
        for i, page in enumerate(self.doc):
            r = page.rect
            text = fmt.replace("{n}", str(i + 1)).replace("{t}", str(t))
            w = fitz.get_text_length(text, fontname="helv", fontsize=10)
            x = (r.width - w) / 2 if "centro" in pos else r.width - w - 36
            y = r.height - 22 if pos.startswith("Abajo") else 30
            pt = fitz.Point(x, y) * page.derotation_matrix
            page.insert_text(pt, text, fontsize=10, fontname="helv", color=(0.2, 0.2, 0.2),
                             rotate=page.rotation)
        self.modified(None, structure=True)

    # ------------------------------------------------------------ búsqueda
    def search_next(self):
        if not self.doc:
            return
        q = self.ed_search.text().strip()
        if not q:
            self.view.search_hits = {}
            self.view.current_hit = None
            self.lbl_search.setText("")
            for p in self.view.pages:
                p.update()
            return
        if self._search_dirty or getattr(self, "_last_q", None) != q:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            hits = {}
            for i, page in enumerate(self.doc):
                r = page.search_for(q)
                if r:
                    hits[i] = r
            QApplication.restoreOverrideCursor()
            self.view.search_hits = hits
            self._flat_hits = [(i, k) for i in sorted(hits) for k in range(len(hits[i]))]
            self._hit_pos = -1
            self._last_q = q
            self._search_dirty = False
            # empezar desde la página actual
            for n, (i, k) in enumerate(self._flat_hits):
                if i >= self.view.current:
                    self._hit_pos = n - 1
                    break
        if not self._flat_hits:
            self.lbl_search.setText("  sin resultados ")
            self.view.current_hit = None
            for p in self.view.pages:
                p.update()
            return
        back = QApplication.keyboardModifiers() & Qt.ShiftModifier
        self._hit_pos = (self._hit_pos + (-1 if back else 1)) % len(self._flat_hits)
        i, k = self._flat_hits[self._hit_pos]
        self.view.current_hit = (i, k)
        self.lbl_search.setText(f"  {self._hit_pos + 1}/{len(self._flat_hits)} ")
        pw = self.view.pages[i]
        rr = pw.pdf_rect_to_widget(self.view.search_hits[i][k])
        self.view.set_current_page(i, scroll=False)
        self.view.ensureVisible(int(rr.center().x() + pw.x()), int(rr.center().y() + pw.y()), 100, 150)
        for p in self.view.pages:
            p.update()

    # ------------------------------------------------------------ varios
    def toggle_full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def show_help(self):
        QMessageBox.information(self, "Ayuda", """
<b>Navegación</b>: rueda del ratón, Ctrl+rueda = zoom, Inicio/Fin, Ctrl+RePág/AvPág.<br>
<b>Herramientas</b>: H mano · V seleccionar texto · U resaltar · T texto · N nota · D dibujo · R rectángulo · E borrar anotación.<br>
<b>Páginas</b>: arrastra las miniaturas para reordenar; clic derecho para más opciones; Supr elimina.<br>
<b>Buscar</b>: Ctrl+F, Intro = siguiente, Mayús+Intro = anterior.<br>
<b>Imprimir</b>: Ctrl+P abre la impresión avanzada (N por hoja, folleto, póster, B/N, ahorro de tóner,
dúplex manual, marca de agua, preajustes…).""")

    def default_app_help(self):
        import winassoc
        if not getattr(sys, "frozen", False):
            QMessageBox.information(self, "Lector predeterminado",
                                    "Esta opción funciona con PDFLigero.exe, no al ejecutar el código fuente.")
            return
        exe = sys.executable
        if "scratch" in exe.lower() or "\\temp\\" in exe.lower():
            r = QMessageBox.question(self, "Lector predeterminado",
                                     f"PDF Ligero está en:\n{exe}\n\nParece una carpeta temporal. Si luego mueves o "
                                     "borras el .exe, los PDF dejarán de abrirse. ¿Registrar igualmente?")
            if r != QMessageBox.Yes:
                return
        try:
            winassoc.register(exe)
        except Exception as ex:
            QMessageBox.critical(self, "Lector predeterminado", f"No se pudo registrar:\n{ex}")
            return
        QMessageBox.information(
            self, "Lector predeterminado",
            "PDF Ligero ya está registrado como lector de PDF.\n\n"
            "Ahora se abrirá Configuración: en «.pdf» elige «PDF Ligero» y pulsa «Establecer como "
            "predeterminado». Windows exige que este último paso lo hagas tú.\n\n"
            "Si algún día mueves el .exe a otra carpeta, vuelve a usar esta opción.")
        winassoc.open_settings()

    def default_app_remove(self):
        import winassoc
        try:
            winassoc.unregister()
        except Exception as ex:
            QMessageBox.critical(self, "Lector predeterminado", str(ex))
            return
        QMessageBox.information(self, "Lector predeterminado", "Se quitó el registro de PDF Ligero.")

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if files:
            self.open_file(files[0])


# herramienta "stamp": colocar imagen en el recuadro arrastrado
_orig_release = PageWidget.mouseReleaseEvent


def _release_with_stamp(self, e):
    if self.viewer.tool == "stamp" and self._drag_start is not None:
        a, b = self._drag_start, e.position()
        self._drag_start = self._drag_now = None
        self.update()
        win = self.viewer.window()
        f = getattr(win, "_pending_stamp", None)
        rect = self.rect_to_pdf(a, b)
        if f and rect.width > 4 and rect.height > 4:
            win.snapshot()
            self.page.insert_image(rect, filename=f, keep_proportion=True)
            win.modified(self.index)
        win._pending_stamp = None
        self.viewer.tool = "hand"
        win.tool_actions["hand"].setChecked(True)
        return
    _orig_release(self, e)


def _press_with_stamp(self, e):
    if self.viewer.tool == "stamp" and e.button() == Qt.LeftButton:
        self._drag_start = self._drag_now = e.position()
        return
    _orig_press(self, e)


_orig_press = PageWidget.mousePressEvent
PageWidget.mouseReleaseEvent = _release_with_stamp
PageWidget.mousePressEvent = _press_with_stamp


def main():
    if "--selftest" in sys.argv:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication(sys.argv)
        i = sys.argv.index("--selftest")
        out = sys.argv[i + 1] if len(sys.argv) > i + 1 else None
        import selftest as _st
        sys.exit(_st.run(out, sys.modules[__name__]))
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    w = MainWindow()
    w.show()
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args and os.path.exists(args[0]):
        QTimer.singleShot(50, lambda: w.open_file(args[0]))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
