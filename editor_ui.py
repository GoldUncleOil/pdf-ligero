"""Interfaz de edición: editor en línea sobre la página, barra de formato,
gestor de tipografías (incl. Google Fonts) y diálogo de OCR."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QThread, Signal, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPixmap, QTextOption, QKeySequence
from PySide6.QtWidgets import (
    QPlainTextEdit, QToolBar, QComboBox, QDoubleSpinBox, QToolButton, QLabel, QColorDialog,
    QDialog, QVBoxLayout, QHBoxLayout, QTabWidget, QWidget, QTableWidget, QTableWidgetItem,
    QHeaderView, QPushButton, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QApplication,
    QCompleter, QAbstractItemView, QFormLayout, QDialogButtonBox, QCheckBox,
)

from fonts import FontManager, document_fonts, fonts_dir


# ======================================================================= util
class Worker(QThread):
    done = Signal(object, object)   # resultado, error

    def __init__(self, fn, *a, **kw):
        super().__init__()
        self.fn, self.a, self.kw = fn, a, kw

    def run(self):
        try:
            self.done.emit(self.fn(*self.a, **self.kw), None)
        except Exception as ex:
            self.done.emit(None, ex)


def register_app_fonts(fm: FontManager):
    """Hace que las fuentes descargadas se vean en la vista previa de Qt."""
    for f in fm.faces:
        if f.source in ("google", "local"):
            QFontDatabase.addApplicationFont(f.path)


def qt_family_for(fm: FontManager, pdf_font: str, flags: int) -> str:
    face = fm.find(pdf_font)
    if face:
        return face.family
    b14 = FontManager.base14_for(flags, pdf_font, False, False)
    return {"cour": "Courier New", "tiro": "Times New Roman"}.get(b14, "Arial")


def color_icon(c: QColor) -> QIcon:
    pm = QPixmap(16, 16)
    pm.fill(c)
    return QIcon(pm)


# ======================================================================= editor en línea
class InlineEditor(QPlainTextEdit):
    commit = Signal()
    cancel = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setFrameShape(QPlainTextEdit.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(1)
        self.textChanged.connect(self._autogrow)
        self.min_h = 20
        self.min_w = 60
        self._wrap = True

    def set_wrap(self, wrap: bool):
        """Sin ajuste: cada línea del editor es una línea del PDF (lo que ves es lo que queda)."""
        self._wrap = wrap
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth if wrap else QPlainTextEdit.NoWrap)
        self._autogrow()

    def apply_style(self, family: str, px: float, color: QColor, bold: bool, italic: bool, align: int):
        f = QFont(family)
        f.setPixelSize(max(4, int(round(px))))
        f.setBold(bold)
        f.setItalic(italic)
        self.setFont(f)
        self.setStyleSheet(
            f"QPlainTextEdit{{background:rgba(255,255,255,252);color:{color.name()};"
            "border:1px dashed #0a64d8;}}")
        opt = self.document().defaultTextOption()
        opt.setAlignment({0: Qt.AlignLeft, 1: Qt.AlignHCenter, 2: Qt.AlignRight, 3: Qt.AlignJustify}[align])
        self.document().setDefaultTextOption(opt)
        self._autogrow()

    def _autogrow(self):
        fm = self.fontMetrics()
        h = int(self.document().size().height() * fm.lineSpacing()) + 6
        self.setFixedHeight(max(self.min_h, h))
        if not self._wrap:
            w = max((fm.horizontalAdvance(l) for l in self.toPlainText().split("\n")), default=0) + 16
            self.setFixedWidth(max(self.min_w, w))
        else:
            self.setMinimumWidth(self.min_w)
            self.setMaximumWidth(16777215)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.cancel.emit()
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and e.modifiers() & Qt.ControlModifier:
            self.commit.emit()
            return
        super().keyPressEvent(e)


# ======================================================================= barra de formato
STATUS_TEXT = {
    "installed": ("✔", "#2e9a4a", "instalada en Windows"),
    "downloaded": ("✔", "#2e9a4a", "descargada de Google Fonts"),
    "local": ("✔", "#2e9a4a", "añadida por ti"),
    "embedded": ("✔", "#2e9a4a", "incluida completa en el PDF"),
    "standard": ("✔", "#2e9a4a", "estándar de PDF"),
    "google": ("⬇", "#d08000", "no instalada · gratis en Google Fonts"),
    "missing": ("⚠", "#d04030", "no instalada · se usará una parecida"),
}


class TextFormatBar(QToolBar):
    changed = Signal()
    apply = Signal()
    discard = Signal()
    manage_fonts = Signal()
    download_font = Signal(str)
    add_font_file = Signal()

    ORIGINAL = "__original__"

    def __init__(self, fm: FontManager, parent=None):
        super().__init__("Formato de texto", parent)
        self.fm = fm
        self.setMovable(False)
        self.color = QColor(0, 0, 0)
        self.addWidget(QLabel(" Fuente: "))
        self.cb_font = QComboBox()
        self.cb_font.setEditable(True)
        self.cb_font.setInsertPolicy(QComboBox.NoInsert)
        self.cb_font.setMinimumWidth(200)
        self.cb_font.setMaximumWidth(240)
        self.cb_font.setMaxVisibleItems(25)
        self.addWidget(self.cb_font)
        self.lbl = QLabel()
        self.lbl.setTextFormat(Qt.RichText)
        self.lbl.setStyleSheet("padding:0 6px")
        self.lbl.setMaximumWidth(330)
        self.addWidget(self.lbl)
        self.b_get = QToolButton()
        self.b_get.setStyleSheet("font-weight:bold")
        self.b_get.clicked.connect(self._get_clicked)
        self.b_get_act = self.addWidget(self.b_get)
        self._get_action = None
        self.addSeparator()
        self.sp_size = QDoubleSpinBox()
        self.sp_size.setRange(3, 300)
        self.sp_size.setDecimals(1)
        self.sp_size.setSuffix(" pt")
        self.addWidget(self.sp_size)
        self.b_bold = QToolButton(text="N")
        self.b_bold.setToolTip("Negrita")
        self.b_bold.setCheckable(True)
        self.b_bold.setStyleSheet("font-weight:bold")
        self.b_italic = QToolButton(text="K")
        self.b_italic.setToolTip("Cursiva")
        self.b_italic.setCheckable(True)
        self.b_italic.setStyleSheet("font-style:italic")
        self.addWidget(self.b_bold)
        self.addWidget(self.b_italic)
        self.b_color = QToolButton()
        self.b_color.setToolTip("Color del texto")
        self.b_color.clicked.connect(self.pick_color)
        self.addWidget(self.b_color)
        self.cb_align = QComboBox()
        for t in ("Izquierda", "Centro", "Derecha", "Justificado"):
            self.cb_align.addItem(t)
        self.addWidget(self.cb_align)
        self.addSeparator()
        b = QToolButton(text="✔ Aplicar")
        b.setToolTip("Aplicar los cambios (Ctrl+Intro)")
        b.clicked.connect(self.apply.emit)
        self.addWidget(b)
        b = QToolButton(text="✖")
        b.setToolTip("Cancelar (Esc)")
        b.clicked.connect(self.discard.emit)
        self.addWidget(b)
        self.addSeparator()
        self.chk_reflow = QCheckBox("Reajustar")
        self.chk_reflow.setToolTip("Desactivado (recomendado): cada línea se queda en su sitio y solo se reescriben\n"
                                   "las líneas que cambies, conservando negritas y colores.\n"
                                   "Activado: el párrafo se vuelve a repartir en líneas (útil si añades mucho texto).")
        self.addWidget(self.chk_reflow)
        self.addSeparator()
        b = QToolButton(text="＋ Tipografía")
        b.setToolTip("Añadir una tipografía desde un archivo .ttf u .otf")
        b.clicked.connect(self.add_font_file.emit)
        self.addWidget(b)
        b = QToolButton(text="Aa")
        b.setToolTip("Ver las fuentes del documento y descargar de Google Fonts")
        b.clicked.connect(self.manage_fonts.emit)
        self.addWidget(b)

        self.reload_fonts()
        self._set_color(self.color)
        for sig in (self.cb_font.currentIndexChanged, self.sp_size.valueChanged, self.b_bold.toggled,
                    self.b_italic.toggled, self.cb_align.currentIndexChanged):
            sig.connect(lambda *a: self.changed.emit())

    def reload_fonts(self, original_label: str | None = None):
        cur = self.cb_font.currentData()
        self.cb_font.blockSignals(True)
        self.cb_font.clear()
        self.cb_font.addItem(f"★ Original: {original_label}" if original_label else "★ Fuente original", self.ORIGINAL)
        for fam in self.fm.families():
            self.cb_font.addItem(fam, fam)
        comp = QCompleter([self.cb_font.itemText(i) for i in range(self.cb_font.count())], self)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        self.cb_font.setCompleter(comp)
        i = self.cb_font.findData(cur)
        self.cb_font.setCurrentIndex(max(0, i))
        self.cb_font.blockSignals(False)

    def _set_color(self, c: QColor):
        self.color = c
        self.b_color.setIcon(color_icon(c))

    def pick_color(self):
        c = QColorDialog.getColor(self.color, self, "Color del texto")
        if c.isValid():
            self._set_color(c)
            self.changed.emit()

    def load(self, original_name: str, size: float, color, bold: bool, italic: bool, align: int):
        self.blockSignals(True)
        for w in (self.cb_font, self.sp_size, self.b_bold, self.b_italic, self.cb_align):
            w.blockSignals(True)
        self.reload_fonts(original_name)
        self.cb_font.setCurrentIndex(0)
        self.sp_size.setValue(size)
        self.b_bold.setChecked(bold)
        self.b_italic.setChecked(italic)
        self.cb_align.setCurrentIndex(align)
        self._set_color(QColor.fromRgbF(*color))
        for w in (self.cb_font, self.sp_size, self.b_bold, self.b_italic, self.cb_align):
            w.blockSignals(False)
        self.blockSignals(False)

    def family_choice(self) -> str:
        d = self.cb_font.currentData()
        if d is None:  # texto escrito a mano en el combo
            t = self.cb_font.currentText().strip()
            i = self.cb_font.findText(t, Qt.MatchFixedString)
            return self.cb_font.itemData(i) if i >= 0 else t
        return d

    def rgb(self):
        return (self.color.redF(), self.color.greenF(), self.color.blueF())

    def set_detection(self, avail: list[dict] | None):
        """Muestra qué tipografía se ha detectado y si está disponible."""
        self._get_action = None
        self.b_get_act.setVisible(False)
        if not avail:
            self.lbl.setText("<span style='color:#888'>Texto nuevo</span>")
            return
        parts = []
        tips = []
        for a in avail[:3]:
            icon, color, txt = STATUS_TEXT.get(a["status"], ("?", "#888", a["status"]))
            parts.append(f"<b>{a['name']}</b> <span style='color:{color}'>{icon}</span>")
            tips.append(f"{a['name']}: {txt}")
        self.lbl.setText(" · ".join(parts))
        self.lbl.setToolTip("\n".join(tips))
        worst = next((a for a in avail if a["status"] == "google"), None) or \
            next((a for a in avail if a["status"] == "missing"), None)
        if worst and worst["status"] == "google":
            self.b_get.setText(f"⬇ Descargar «{worst['google']}»")
            self.b_get.setToolTip("Descarga gratis la tipografía de Google Fonts para que el texto quede igual")
            self._get_action = ("google", worst["google"])
            self.b_get_act.setVisible(True)
        elif worst:
            self.b_get.setText("＋ Tengo el archivo…")
            self.b_get.setToolTip(f"«{worst['name']}» no está en tu equipo. Si tienes el archivo .ttf/.otf, añádelo.")
            self._get_action = ("file", worst["name"])
            self.b_get_act.setVisible(True)

    def _get_clicked(self):
        if not self._get_action:
            return
        kind, name = self._get_action
        if kind == "google":
            self.download_font.emit(name)
        else:
            self.add_font_file.emit()


# ======================================================================= gestor de fuentes
class FontsDialog(QDialog):
    def __init__(self, fm: FontManager, doc=None, parent=None):
        super().__init__(parent)
        self.fm = fm
        self.doc = doc
        self.workers = []
        self.setWindowTitle("Tipografías")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        # --- documento
        w = QWidget()
        v = QVBoxLayout(w)
        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["Fuente", "Tipo", "Incrustada", "Páginas", "Disponible para editar"])
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        self.tbl.setWordWrap(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        v.addWidget(self.tbl)
        h = QHBoxLayout()
        self.b_dl_doc = QPushButton("Descargar de Google Fonts las que falten")
        self.b_dl_doc.clicked.connect(self.download_missing)
        h.addWidget(self.b_dl_doc)
        h.addStretch()
        v.addLayout(h)
        note = QLabel("«Incrustada (subconjunto)» significa que el PDF solo trae las letras que usa. "
                      "Para escribir letras nuevas con esa tipografía hace falta tenerla instalada o descargarla.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")
        v.addWidget(note)
        self.tabs.addTab(w, "En este documento")

        # --- Google Fonts
        w = QWidget()
        v = QVBoxLayout(w)
        h = QHBoxLayout()
        self.ed_q = QLineEdit()
        self.ed_q.setPlaceholderText("Buscar tipografía (p. ej. Roboto, Montserrat, Lato)…")
        self.cb_cat = QComboBox()
        for label, cat in (("Todas", ""), ("Sans serif", "Sans Serif"), ("Serif", "Serif"),
                           ("Display", "Display"), ("Manuscrita", "Handwriting"), ("Monoespaciada", "Monospace")):
            self.cb_cat.addItem(label, cat)
        h.addWidget(self.ed_q, 1)
        h.addWidget(self.cb_cat)
        v.addLayout(h)
        self.lst = QListWidget()
        v.addWidget(self.lst)
        h = QHBoxLayout()
        self.lbl_gf = QLabel("Cargando catálogo…")
        self.lbl_gf.setStyleSheet("color:#888")
        h.addWidget(self.lbl_gf, 1)
        self.b_dl = QPushButton("Descargar seleccionada")
        self.b_dl.clicked.connect(self.download_selected)
        h.addWidget(self.b_dl)
        v.addLayout(h)
        self.tabs.addTab(w, "Google Fonts")
        self.ed_q.textChanged.connect(self.filter_gf)
        self.cb_cat.currentIndexChanged.connect(self.filter_gf)

        # --- descargadas
        w = QWidget()
        v = QVBoxLayout(w)
        self.lst_dl = QListWidget()
        v.addWidget(self.lst_dl)
        h = QHBoxLayout()
        b = QPushButton("＋ Añadir desde archivo…")
        b.clicked.connect(self.add_files)
        h.addWidget(b)
        b = QPushButton("Abrir carpeta")
        b.clicked.connect(lambda: os.startfile(fonts_dir()))
        h.addWidget(b)
        b = QPushButton("Eliminar seleccionada")
        b.clicked.connect(self.remove_selected)
        h.addWidget(b)
        h.addStretch()
        v.addLayout(h)
        self.tabs.addTab(w, "Añadidas")

        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.gf = []
        self.refresh()
        self._run(self.fm.google_list, self._gf_loaded)

    def _run(self, fn, cb, *a):
        w = Worker(fn, *a)
        w.done.connect(cb)
        w.finished.connect(lambda: self.workers.remove(w) if w in self.workers else None)
        self.workers.append(w)
        w.start()

    def refresh(self):
        self.tbl.setRowCount(0)
        if self.doc is not None:
            for f in document_fonts(self.doc):
                r = self.tbl.rowCount()
                self.tbl.insertRow(r)
                face = self.fm.find(f["name"])
                gname = self.fm.google_name(f["name"]) if self.gf else None
                if face:
                    avail = f"Sí — {face.family} ({'descargada' if face.source == 'google' else 'Windows'})"
                elif gname:
                    avail = f"No — disponible en Google Fonts ({gname})"
                else:
                    avail = "No — se usará una parecida"
                pages = sorted(f["pages"])
                ptxt = ", ".join(map(str, pages[:6])) + ("…" if len(pages) > 6 else "")
                emb = ("Sí (subconjunto)" if f["subset"] else "Sí") if f["embedded"] else "No"
                for c, t in enumerate((f["name"], f["type"], emb, ptxt, avail)):
                    it = QTableWidgetItem(t)
                    if c == 4:
                        it.setForeground(QColor(40, 160, 60) if face else QColor(210, 140, 0))
                    self.tbl.setItem(r, c, it)
        self.lst_dl.clear()
        seen = set()
        for f in self.fm.faces:
            if f.source in ("google", "local") and f.family not in seen:
                seen.add(f.family)
                it = QListWidgetItem(f"{f.family}   ·   {'Google Fonts' if f.source == 'google' else 'archivo propio'}")
                it.setData(Qt.UserRole, f.family)
                self.lst_dl.addItem(it)

    def _gf_loaded(self, res, err):
        if err:
            self.lbl_gf.setText(f"No se pudo cargar el catálogo (¿sin conexión?): {err}")
            return
        self.gf = sorted(res, key=lambda f: f.get("popularity", 9999))
        self.lbl_gf.setText(f"{len(self.gf)} tipografías gratuitas")
        self.filter_gf()
        self.refresh()

    def filter_gf(self):
        q = self.ed_q.text().strip().lower()
        cat = self.cb_cat.currentData()
        self.lst.clear()
        have = {f.family for f in self.fm.faces if f.source == "google"}
        n = 0
        for f in self.gf:
            if q and q not in f["family"].lower():
                continue
            if cat and f["category"] != cat:
                continue
            it = QListWidgetItem(("✔ " if f["family"] in have else "") + f"{f['family']}   ·   {f['category']}")
            it.setData(Qt.UserRole, f["family"])
            self.lst.addItem(it)
            n += 1
            if n >= 400:
                break

    def _download(self, families):
        if not families:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.lbl_gf.setText("Descargando " + ", ".join(families) + "…")

        def job():
            out = []
            for fam in families:
                out += self.fm.google_download(fam)
            return out

        def done(res, err):
            QApplication.restoreOverrideCursor()
            if err:
                QMessageBox.warning(self, "Google Fonts", f"No se pudo descargar:\n{err}")
                return
            register_app_fonts(self.fm)
            self.lbl_gf.setText(f"Descargados {len(res)} archivos de fuente.")
            self.filter_gf()
            self.refresh()
        self._run(job, done)

    def download_selected(self):
        it = self.lst.currentItem()
        if it:
            self._download([it.data(Qt.UserRole)])

    def download_missing(self):
        if not self.gf:
            QMessageBox.information(self, "Google Fonts", "El catálogo aún no está cargado o no hay conexión.")
            return
        fams = []
        for f in document_fonts(self.doc) if self.doc else []:
            if not self.fm.find(f["name"]):
                g = self.fm.google_name(f["name"])
                if g and g not in fams:
                    fams.append(g)
        if not fams:
            QMessageBox.information(self, "Google Fonts",
                                    "No falta ninguna fuente que esté disponible en Google Fonts.")
            return
        self._download(fams)

    def add_files(self):
        from PySide6.QtWidgets import QFileDialog
        files, _ = QFileDialog.getOpenFileNames(self, "Añadir tipografías", "",
                                                "Tipografías (*.ttf *.otf)")
        if not files:
            return
        try:
            fams = self.fm.import_files(files)
        except Exception as ex:
            QMessageBox.warning(self, "Tipografías", f"No se pudo añadir:\n{ex}")
            return
        register_app_fonts(self.fm)
        self.refresh()
        QMessageBox.information(self, "Tipografías", "Añadidas: " + ", ".join(fams))

    def remove_selected(self):
        it = self.lst_dl.currentItem()
        if not it:
            return
        import json
        fam = it.data(Qt.UserRole) or it.text()
        meta_path = os.path.join(fonts_dir(), "index.json")
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
        except Exception:
            meta = []
        keep = []
        for m in meta:
            if m["family"] == fam:
                try:
                    os.remove(os.path.join(fonts_dir(), m["file"]))
                except OSError:
                    pass
            else:
                keep.append(m)
        json.dump(keep, open(meta_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        self.fm.reload()
        self.refresh()
        self.filter_gf()


# ======================================================================= OCR
class OcrDialog(QDialog):
    """Muestra el texto reconocido y permite copiarlo o convertirlo en texto real."""

    def __init__(self, lines, fm: FontManager, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Texto reconocido (OCR)")
        self.resize(560, 420)
        self.action = None
        v = QVBoxLayout(self)
        info = QLabel(f"Se reconocieron {len(lines)} línea(s). Puedes corregir el texto antes de usarlo.")
        info.setWordWrap(True)
        v.addWidget(info)
        self.ed = QPlainTextEdit("\n".join(l[0] for l in lines))
        v.addWidget(self.ed, 1)
        f = QFormLayout()
        self.cb_font = QComboBox()
        self.cb_font.setEditable(True)
        fams = fm.families()
        for fam in fams:
            self.cb_font.addItem(fam)
        i = self.cb_font.findText("Arial")
        self.cb_font.setCurrentIndex(max(0, i))
        f.addRow("Fuente para el texto nuevo:", self.cb_font)
        self.b_color = QToolButton()
        self.color = QColor(0, 0, 0)
        self.b_color.setIcon(color_icon(self.color))
        self.b_color.clicked.connect(self._pick)
        f.addRow("Color:", self.b_color)
        v.addLayout(f)
        h = QHBoxLayout()
        for label, act, tip in (
                ("Copiar", "copy", "Copiar el texto al portapapeles"),
                ("Hacer buscable", "searchable", "Añade el texto como capa invisible: la imagen no cambia, "
                                                 "pero podrás buscar y seleccionar el texto"),
                ("Convertir en texto editable", "convert", "Sustituye la imagen de esa zona por texto real "
                                                           "que luego puedes editar con «Editar texto»")):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, a=act: self._done(a))
            h.addWidget(b)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.reject)
        h.addWidget(b)
        v.addLayout(h)

    def _pick(self):
        c = QColorDialog.getColor(self.color, self)
        if c.isValid():
            self.color = c
            self.b_color.setIcon(color_icon(c))

    def _done(self, act):
        self.action = act
        if act == "copy":
            QApplication.clipboard().setText(self.ed.toPlainText())
        self.accept()

    def text(self):
        return self.ed.toPlainText()
