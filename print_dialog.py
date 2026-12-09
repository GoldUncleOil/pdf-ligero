"""Diálogo de impresión avanzada con vista previa en vivo."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer, QSize, QMarginsF
from PySide6.QtGui import QPainter, QPixmap, QColor, QPageLayout, QPageSize, QImage
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo, QPrintDialog
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout, QTabWidget, QWidget,
    QLabel, QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox, QLineEdit, QPushButton,
    QRadioButton, QButtonGroup, QGroupBox, QSlider, QProgressDialog, QMessageBox,
    QFileDialog, QInputDialog, QStackedWidget, QSizePolicy, QApplication, QToolButton,
)

from print_engine import (
    PrintSettings, PAPER_SIZES, build_sheets, select_sheets, render_sheet, build_lut,
    render_sheet_image, export_layout_pdf, load_presets, save_presets, MM,
)

QT_PAGE_IDS = {
    "A4": QPageSize.A4, "A3": QPageSize.A3, "A5": QPageSize.A5,
    "Carta (Letter)": QPageSize.Letter, "Oficio (Legal)": QPageSize.Legal,
    "Tabloide": QPageSize.Tabloid, "Ejecutivo": QPageSize.Executive, "B5": QPageSize.B5,
}

LAST_KEY = "__ultimo__"

BUILTIN_PRESETS = {
    "Borrador económico (2 por hoja, ahorro de tinta)": dict(
        layout="nup", nup_cols=2, nup_rows=1, color_mode="toner", toner_saving=50,
        quality_dpi=150, remove_background=True),
    "Apuntes (4 por hoja, escala de grises)": dict(
        layout="nup", nup_cols=2, nup_rows=2, color_mode="gray", nup_borders=True, quality_dpi=300),
    "Folleto A5 doblado (dúplex borde corto)": dict(layout="booklet", duplex="short"),
    "Texto nítido en blanco y negro puro": dict(color_mode="bw", bw_threshold=170, quality_dpi=600),
    "Diapositivas oscuras (invertir colores)": dict(invert=True, color_mode="gray", layout="nup",
                                                    nup_cols=2, nup_rows=3, nup_borders=True),
    "Póster 2×2 hojas": dict(layout="poster", poster_mode="sheets", poster_sheets_wide=2,
                             poster_overlap_mm=10, poster_cutmarks=True),
}


def _combo(items, parent=None):
    c = QComboBox(parent)
    for label, data in items:
        c.addItem(label, data)
    return c


def _set_combo(c: QComboBox, data):
    i = c.findData(data)
    if i >= 0:
        c.setCurrentIndex(i)


class PreviewLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(360, 420)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet("background:#5a5f66;border-radius:6px;")


class AdvancedPrintDialog(QDialog):
    def __init__(self, doc, doc_name: str, current_page: int = 0, parent=None):
        super().__init__(parent)
        self.doc = doc
        self.doc_name = doc_name
        self.current_page = current_page
        self.sheets = []
        self.preview_index = 0
        self.printer = QPrinter(QPrinter.HighResolution)
        self._loading = False
        self.setWindowTitle("Imprimir — opciones avanzadas")
        self.resize(1180, 760)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self.refresh_preview)

        root = QHBoxLayout(self)
        left = QVBoxLayout()
        root.addLayout(left, 0)

        # --- impresora
        top = QGroupBox("Impresora")
        tl = QGridLayout(top)
        self.cb_printer = QComboBox()
        default = QPrinterInfo.defaultPrinterName()
        for name in QPrinterInfo.availablePrinterNames():
            self.cb_printer.addItem(("★ " if name == default else "") + name, name)
        _set_combo(self.cb_printer, default)
        self.btn_props = QPushButton("Propiedades del controlador…")
        self.btn_props.setToolTip("Abre el diálogo de Windows para ajustar opciones propias de la impresora\n"
                                  "(bandeja, tipo de papel, grapado…). El resto de opciones se aplican desde aquí.")
        self.btn_props.clicked.connect(self.open_driver_dialog)
        self.lbl_status = QLabel()
        self.lbl_status.setStyleSheet("color:#888")
        tl.addWidget(self.cb_printer, 0, 0)
        tl.addWidget(self.btn_props, 0, 1)
        tl.addWidget(self.lbl_status, 1, 0, 1, 2)
        left.addWidget(top)

        # --- pestañas
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(470)
        left.addWidget(self.tabs, 1)
        self._build_tab_general()
        self._build_tab_layout()
        self._build_tab_color()
        self._build_tab_extras()

        # --- preajustes
        pre = QHBoxLayout()
        pre.addWidget(QLabel("Preajuste:"))
        self.cb_preset = QComboBox()
        self.cb_preset.setMinimumWidth(220)
        pre.addWidget(self.cb_preset, 1)
        b_save = QToolButton(text="Guardar")
        b_del = QToolButton(text="Eliminar")
        b_reset = QToolButton(text="Restablecer")
        b_save.clicked.connect(self.save_preset)
        b_del.clicked.connect(self.delete_preset)
        b_reset.clicked.connect(lambda: self.apply_settings(PrintSettings(printer=self.cb_printer.currentData() or "")))
        pre.addWidget(b_save)
        pre.addWidget(b_del)
        pre.addWidget(b_reset)
        left.addLayout(pre)
        self.cb_preset.activated.connect(self.load_preset)

        # --- botones
        bl = QHBoxLayout()
        self.btn_pdf = QPushButton("Guardar diseño como PDF…")
        self.btn_pdf.setToolTip("Crea un PDF vectorial con la disposición elegida (N páginas por hoja, folleto, póster…).\n"
                                "Los ajustes de color solo se aplican al imprimir.")
        self.btn_pdf.clicked.connect(self.export_pdf)
        self.btn_print = QPushButton("Imprimir")
        self.btn_print.setDefault(True)
        self.btn_print.setStyleSheet("font-weight:bold;padding:6px 22px;")
        self.btn_print.clicked.connect(self.do_print)
        b_cancel = QPushButton("Cancelar")
        b_cancel.clicked.connect(self.reject)
        bl.addWidget(self.btn_pdf)
        bl.addStretch()
        bl.addWidget(b_cancel)
        bl.addWidget(self.btn_print)
        left.addLayout(bl)

        # --- vista previa
        right = QVBoxLayout()
        root.addLayout(right, 1)
        self.preview = PreviewLabel()
        right.addWidget(self.preview, 1)
        nav = QHBoxLayout()
        self.b_first = QToolButton(text="⏮")
        self.b_prev = QToolButton(text="◀")
        self.b_next = QToolButton(text="▶")
        self.b_last = QToolButton(text="⏭")
        self.lbl_sheet = QLabel()
        self.lbl_sheet.setAlignment(Qt.AlignCenter)
        for b in (self.b_first, self.b_prev):
            nav.addWidget(b)
        nav.addWidget(self.lbl_sheet, 1)
        for b in (self.b_next, self.b_last):
            nav.addWidget(b)
        self.b_first.clicked.connect(lambda: self.goto_sheet(0))
        self.b_prev.clicked.connect(lambda: self.goto_sheet(self.preview_index - 1))
        self.b_next.clicked.connect(lambda: self.goto_sheet(self.preview_index + 1))
        self.b_last.clicked.connect(lambda: self.goto_sheet(len(self.sheets) - 1))
        right.addLayout(nav)
        self.lbl_summary = QLabel()
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet("padding:6px;background:palette(alternate-base);border-radius:4px;")
        right.addWidget(self.lbl_summary)

        self.reload_presets()
        presets = load_presets()
        if LAST_KEY in presets:
            st = PrintSettings.from_dict(presets[LAST_KEY])
            if st.range_mode != "all":
                st.range_mode = "all"
        else:
            st = PrintSettings(printer=default)
        if not st.printer or self.cb_printer.findData(st.printer) < 0:
            st.printer = default
        self.apply_settings(st)
        self._connect_all()
        self.cb_printer.currentIndexChanged.connect(self.on_printer_changed)
        self.on_printer_changed()
        self.schedule()

    # ================================================================ pestañas
    def _build_tab_general(self):
        w = QWidget()
        f = QVBoxLayout(w)

        g = QGroupBox("Páginas")
        gl = QGridLayout(g)
        self.rb_all = QRadioButton("Todas")
        self.rb_cur = QRadioButton(f"Página actual ({self.current_page + 1})")
        self.rb_custom = QRadioButton("Intervalo:")
        self.ed_range = QLineEdit()
        self.ed_range.setPlaceholderText(f"p. ej. 1-3, 5, 8-  (1–{len(self.doc)})")
        self.grp_range = QButtonGroup(self)
        for i, rb in enumerate((self.rb_all, self.rb_cur, self.rb_custom)):
            self.grp_range.addButton(rb, i)
        gl.addWidget(self.rb_all, 0, 0)
        gl.addWidget(self.rb_cur, 0, 1)
        gl.addWidget(self.rb_custom, 1, 0)
        gl.addWidget(self.ed_range, 1, 1)
        self.ed_range.textEdited.connect(lambda: self.rb_custom.setChecked(True))
        self.cb_subset = _combo([("Todas las hojas", "all"), ("Solo impares (anversos)", "odd"),
                                 ("Solo pares (reversos)", "even")])
        self.chk_reverse = QCheckBox("Orden inverso")
        gl.addWidget(QLabel("Imprimir:"), 2, 0)
        gl.addWidget(self.cb_subset, 2, 1)
        gl.addWidget(self.chk_reverse, 3, 1)
        f.addWidget(g)

        g = QGroupBox("Copias y dúplex")
        gl = QFormLayout(g)
        cl = QHBoxLayout()
        self.sp_copies = QSpinBox()
        self.sp_copies.setRange(1, 999)
        self.chk_collate = QCheckBox("Intercalar")
        cl.addWidget(self.sp_copies)
        cl.addWidget(self.chk_collate)
        cl.addStretch()
        gl.addRow("Copias:", cl)
        self.cb_duplex = _combo([("Una cara", "none"),
                                 ("Doble cara — voltear por borde largo", "long"),
                                 ("Doble cara — voltear por borde corto", "short"),
                                 ("Doble cara MANUAL (asistente)", "manual")])
        self.cb_duplex.setToolTip("Manual: imprime primero los anversos, te pide dar la vuelta al papel\n"
                                  "y luego imprime los reversos. Ideal si tu impresora no tiene dúplex.")
        gl.addRow("Dúplex:", self.cb_duplex)
        self.chk_rev_backs = QCheckBox("En dúplex manual, imprimir reversos en orden inverso")
        gl.addRow("", self.chk_rev_backs)
        f.addWidget(g)

        g = QGroupBox("Papel")
        gl = QFormLayout(g)
        self.cb_paper = _combo([(k, k) for k in PAPER_SIZES])
        self.cb_orient = _combo([("Automática", "auto"), ("Vertical", "portrait"), ("Horizontal", "landscape")])
        self.sp_margin = QDoubleSpinBox()
        self.sp_margin.setRange(0, 50)
        self.sp_margin.setSuffix(" mm")
        self.sp_margin.setDecimals(1)
        self.lbl_margin_warn = QLabel()
        self.lbl_margin_warn.setStyleSheet("color:#d08000")
        self.lbl_margin_warn.setWordWrap(True)
        gl.addRow("Tamaño:", self.cb_paper)
        gl.addRow("Orientación:", self.cb_orient)
        gl.addRow("Márgenes:", self.sp_margin)
        gl.addRow("", self.lbl_margin_warn)
        f.addWidget(g)
        f.addStretch()
        self.tabs.addTab(w, "General")

    def _build_tab_layout(self):
        w = QWidget()
        f = QVBoxLayout(w)
        row = QHBoxLayout()
        row.addWidget(QLabel("Modo:"))
        self.cb_layout = _combo([("Normal (1 página por hoja)", "normal"),
                                 ("Varias páginas por hoja (N-up)", "nup"),
                                 ("Folleto (cuadernillo plegado)", "booklet"),
                                 ("Póster / mosaico (dividir en hojas)", "poster")])
        row.addWidget(self.cb_layout, 1)
        f.addLayout(row)
        self.stack = QStackedWidget()
        f.addWidget(self.stack)

        # normal
        pn = QWidget()
        fl = QFormLayout(pn)
        self.cb_scale = _combo([("Ajustar al área imprimible", "fit"),
                                ("Reducir solo páginas grandes", "shrink"),
                                ("Tamaño real (100 %)", "actual"),
                                ("Escala personalizada", "custom"),
                                ("Rellenar hoja (recortar bordes)", "fill")])
        self.sp_scale = QDoubleSpinBox()
        self.sp_scale.setRange(5, 800)
        self.sp_scale.setSuffix(" %")
        fl.addRow("Escala:", self.cb_scale)
        fl.addRow("Porcentaje:", self.sp_scale)
        self.stack.addWidget(pn)

        # nup
        pu = QWidget()
        fl = QFormLayout(pu)
        self.cb_nup = _combo([("2 por hoja", (2, 1)), ("4 por hoja (2×2)", (2, 2)), ("6 por hoja (3×2)", (3, 2)),
                              ("8 por hoja (4×2)", (4, 2)), ("9 por hoja (3×3)", (3, 3)),
                              ("16 por hoja (4×4)", (4, 4)), ("Personalizado…", None)])
        fl.addRow("Páginas por hoja:", self.cb_nup)
        cr = QHBoxLayout()
        self.sp_cols = QSpinBox()
        self.sp_cols.setRange(1, 10)
        self.sp_rows = QSpinBox()
        self.sp_rows.setRange(1, 10)
        cr.addWidget(QLabel("Columnas"))
        cr.addWidget(self.sp_cols)
        cr.addWidget(QLabel("Filas"))
        cr.addWidget(self.sp_rows)
        cr.addStretch()
        fl.addRow("", cr)
        self.cb_order = _combo([("Horizontal (Z)", "h"), ("Horizontal invertido", "hr"),
                                ("Vertical (N)", "v"), ("Vertical invertido", "vr")])
        fl.addRow("Orden:", self.cb_order)
        self.sp_gap = QDoubleSpinBox()
        self.sp_gap.setRange(0, 30)
        self.sp_gap.setSuffix(" mm")
        fl.addRow("Separación:", self.sp_gap)
        self.chk_borders = QCheckBox("Dibujar borde alrededor de cada página")
        fl.addRow("", self.chk_borders)
        self.chk_repeat = QCheckBox("Repetir la misma página en todas las celdas (tarjetas, etiquetas)")
        fl.addRow("", self.chk_repeat)
        self.stack.addWidget(pu)

        # folleto
        pb = QWidget()
        fl = QFormLayout(pb)
        self.cb_binding = _combo([("Izquierda (occidental)", "left"), ("Derecha (manga, árabe)", "right")])
        fl.addRow("Encuadernación:", self.cb_binding)
        self.sp_signature = QSpinBox()
        self.sp_signature.setRange(0, 50)
        self.sp_signature.setSpecialValueText("Todas en un cuadernillo")
        self.sp_signature.setSuffix(" hojas")
        self.sp_signature.setToolTip("Para documentos largos: divide en cuadernillos de N hojas que se pliegan por separado.")
        fl.addRow("Hojas por cuadernillo:", self.sp_signature)
        self.sp_gutter = QDoubleSpinBox()
        self.sp_gutter.setRange(0, 40)
        self.sp_gutter.setSuffix(" mm")
        fl.addRow("Medianil (lomo):", self.sp_gutter)
        tip = QLabel("Consejo: usa dúplex por borde corto (o el asistente de dúplex manual) "
                     "y luego dobla las hojas por la mitad.")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#888")
        fl.addRow(tip)
        self.stack.addWidget(pb)

        # póster
        pp = QWidget()
        fl = QFormLayout(pp)
        self.cb_poster_mode = _combo([("Por escala", "scale"), ("Por número de hojas de ancho", "sheets")])
        fl.addRow("Tamaño por:", self.cb_poster_mode)
        self.sp_poster_scale = QDoubleSpinBox()
        self.sp_poster_scale.setRange(100, 2000)
        self.sp_poster_scale.setSuffix(" %")
        fl.addRow("Escala del mosaico:", self.sp_poster_scale)
        self.sp_poster_wide = QSpinBox()
        self.sp_poster_wide.setRange(1, 20)
        self.sp_poster_wide.setSuffix(" hojas")
        fl.addRow("Ancho:", self.sp_poster_wide)
        self.sp_overlap = QDoubleSpinBox()
        self.sp_overlap.setRange(0, 50)
        self.sp_overlap.setSuffix(" mm")
        fl.addRow("Solapamiento:", self.sp_overlap)
        self.chk_cut = QCheckBox("Marcas de corte/pegado")
        self.chk_labels = QCheckBox("Etiquetas de posición (A1, A2…)")
        fl.addRow("", self.chk_cut)
        fl.addRow("", self.chk_labels)
        self.stack.addWidget(pp)

        g = QGroupBox("Opciones comunes")
        gl = QVBoxLayout(g)
        self.chk_autorot = QCheckBox("Girar páginas automáticamente para aprovechar el papel")
        self.chk_center = QCheckBox("Centrar en la hoja")
        gl.addWidget(self.chk_autorot)
        gl.addWidget(self.chk_center)
        f.addWidget(g)
        f.addStretch()
        self.tabs.addTab(w, "Diseño")

    def _build_tab_color(self):
        w = QWidget()
        f = QVBoxLayout(w)
        g = QGroupBox("Color")
        fl = QFormLayout(g)
        self.cb_color = _combo([("Color", "color"), ("Escala de grises", "gray"),
                                ("Blanco y negro puro (umbral)", "bw"),
                                ("Ahorro de tóner / tinta", "toner")])
        fl.addRow("Modo:", self.cb_color)
        self.sl_threshold, self.lb_threshold = self._slider(30, 240)
        fl.addRow("Umbral B/N:", self._wrap(self.sl_threshold, self.lb_threshold))
        self.sl_toner, self.lb_toner = self._slider(10, 80, suffix=" %")
        fl.addRow("Ahorro de tóner:", self._wrap(self.sl_toner, self.lb_toner))
        f.addWidget(g)

        g = QGroupBox("Ajustes de imagen")
        fl = QFormLayout(g)
        self.sl_bright, self.lb_bright = self._slider(-100, 100)
        self.sl_contrast, self.lb_contrast = self._slider(-90, 90)
        self.sl_gamma, self.lb_gamma = self._slider(30, 300, fmt=lambda v: f"{v / 100:.2f}")
        fl.addRow("Brillo:", self._wrap(self.sl_bright, self.lb_bright))
        fl.addRow("Contraste:", self._wrap(self.sl_contrast, self.lb_contrast))
        fl.addRow("Gamma:", self._wrap(self.sl_gamma, self.lb_gamma))
        self.chk_bg = QCheckBox("Eliminar fondos claros (papel amarillento, escaneos)")
        self.chk_invert = QCheckBox("Invertir colores (fondos oscuros → claros)")
        fl.addRow("", self.chk_bg)
        fl.addRow("", self.chk_invert)
        f.addWidget(g)

        g = QGroupBox("Calidad")
        fl = QFormLayout(g)
        self.cb_dpi = _combo([("Borrador — 150 ppp (rápido)", 150), ("Normal — 300 ppp", 300),
                              ("Alta — 600 ppp", 600), ("Máxima — 1200 ppp (lento)", 1200)])
        fl.addRow("Resolución:", self.cb_dpi)
        self.chk_annots = QCheckBox("Imprimir anotaciones y comentarios")
        fl.addRow("", self.chk_annots)
        f.addWidget(g)
        f.addStretch()
        self.tabs.addTab(w, "Color y calidad")

    def _build_tab_extras(self):
        w = QWidget()
        f = QVBoxLayout(w)
        g = QGroupBox("Marca de agua")
        fl = QFormLayout(g)
        self.ed_wm = QLineEdit()
        self.ed_wm.setPlaceholderText("p. ej. BORRADOR, CONFIDENCIAL, COPIA")
        self.sl_wm, self.lb_wm = self._slider(3, 60, suffix=" %")
        fl.addRow("Texto:", self.ed_wm)
        fl.addRow("Opacidad:", self._wrap(self.sl_wm, self.lb_wm))
        f.addWidget(g)

        g = QGroupBox("Encabezado y pie de página")
        fl = QFormLayout(g)
        self.ed_header = QLineEdit()
        self.ed_footer = QLineEdit()
        self.ed_footer.setPlaceholderText("p. ej. Hoja {hoja} de {total}")
        fl.addRow("Encabezado:", self.ed_header)
        fl.addRow("Pie:", self.ed_footer)
        hint = QLabel("Variables: {hoja} {total} {pagina} {paginas} {fecha} {hora} {archivo}")
        hint.setStyleSheet("color:#888")
        hint.setWordWrap(True)
        fl.addRow(hint)
        f.addWidget(g)

        g = QGroupBox("Otros")
        gl = QVBoxLayout(g)
        self.chk_mirror = QCheckBox("Imprimir en espejo (papel transfer / camisetas)")
        self.chk_pborder = QCheckBox("Dibujar borde alrededor de cada página")
        gl.addWidget(self.chk_mirror)
        gl.addWidget(self.chk_pborder)
        f.addWidget(g)
        f.addStretch()
        self.tabs.addTab(w, "Extras")

    def _slider(self, lo, hi, suffix="", fmt=None):
        s = QSlider(Qt.Horizontal)
        s.setRange(lo, hi)
        lb = QLabel()
        lb.setMinimumWidth(42)
        fmt = fmt or (lambda v: f"{v}{suffix}")
        s.valueChanged.connect(lambda v: lb.setText(fmt(v)))
        return s, lb

    @staticmethod
    def _wrap(*ws):
        c = QWidget()
        l = QHBoxLayout(c)
        l.setContentsMargins(0, 0, 0, 0)
        for x in ws:
            l.addWidget(x)
        return c

    # ================================================================ estado
    def _connect_all(self):
        for wdg in self.findChildren(QComboBox):
            if wdg not in (self.cb_preset, self.cb_printer):
                wdg.currentIndexChanged.connect(self.schedule)
        for wdg in self.findChildren(QSpinBox) + self.findChildren(QDoubleSpinBox):
            wdg.valueChanged.connect(self.schedule)
        for wdg in self.findChildren(QCheckBox) + self.findChildren(QRadioButton):
            wdg.toggled.connect(self.schedule)
        for wdg in self.findChildren(QSlider):
            wdg.valueChanged.connect(self.schedule)
        for wdg in self.findChildren(QLineEdit):
            wdg.textChanged.connect(self.schedule)
        self.cb_nup.currentIndexChanged.connect(self._nup_preset)
        self.cb_layout.currentIndexChanged.connect(lambda: self.stack.setCurrentIndex(self.cb_layout.currentIndex()))

    def _nup_preset(self):
        d = self.cb_nup.currentData()
        if d and not self._loading:
            self._loading = True
            self.sp_cols.setValue(d[0])
            self.sp_rows.setValue(d[1])
            self._loading = False

    def settings(self) -> PrintSettings:
        rm = {0: "all", 1: "current", 2: "custom"}[max(0, self.grp_range.checkedId())]
        return PrintSettings(
            printer=self.cb_printer.currentData() or "",
            copies=self.sp_copies.value(), collate=self.chk_collate.isChecked(),
            duplex=self.cb_duplex.currentData(), manual_reverse_backs=self.chk_rev_backs.isChecked(),
            quality_dpi=self.cb_dpi.currentData(),
            range_mode=rm, range_text=self.ed_range.text(),
            subset=self.cb_subset.currentData(), reverse=self.chk_reverse.isChecked(),
            paper=self.cb_paper.currentData(), orientation=self.cb_orient.currentData(),
            margin_mm=self.sp_margin.value(),
            layout=self.cb_layout.currentData(), scale_mode=self.cb_scale.currentData(),
            custom_scale=self.sp_scale.value(), auto_rotate=self.chk_autorot.isChecked(),
            center=self.chk_center.isChecked(),
            nup_cols=self.sp_cols.value(), nup_rows=self.sp_rows.value(),
            nup_order=self.cb_order.currentData(), nup_gap_mm=self.sp_gap.value(),
            nup_borders=self.chk_borders.isChecked(), nup_repeat=self.chk_repeat.isChecked(),
            booklet_binding=self.cb_binding.currentData(), booklet_signature=self.sp_signature.value(),
            booklet_gutter_mm=self.sp_gutter.value(),
            poster_mode=self.cb_poster_mode.currentData(), poster_scale=self.sp_poster_scale.value(),
            poster_sheets_wide=self.sp_poster_wide.value(), poster_overlap_mm=self.sp_overlap.value(),
            poster_cutmarks=self.chk_cut.isChecked(), poster_labels=self.chk_labels.isChecked(),
            color_mode=self.cb_color.currentData(), brightness=self.sl_bright.value(),
            contrast=self.sl_contrast.value(), gamma=self.sl_gamma.value() / 100.0,
            bw_threshold=self.sl_threshold.value(), toner_saving=self.sl_toner.value(),
            remove_background=self.chk_bg.isChecked(), invert=self.chk_invert.isChecked(),
            print_annots=self.chk_annots.isChecked(), mirror=self.chk_mirror.isChecked(),
            page_border=self.chk_pborder.isChecked(), watermark=self.ed_wm.text(),
            watermark_opacity=self.sl_wm.value(), header=self.ed_header.text(), footer=self.ed_footer.text(),
        )

    def apply_settings(self, st: PrintSettings):
        self._loading = True
        if st.printer:
            _set_combo(self.cb_printer, st.printer)
        self.sp_copies.setValue(st.copies)
        self.chk_collate.setChecked(st.collate)
        _set_combo(self.cb_duplex, st.duplex)
        self.chk_rev_backs.setChecked(st.manual_reverse_backs)
        _set_combo(self.cb_dpi, st.quality_dpi)
        {"all": self.rb_all, "current": self.rb_cur, "custom": self.rb_custom}[st.range_mode].setChecked(True)
        self.ed_range.setText(st.range_text)
        _set_combo(self.cb_subset, st.subset)
        self.chk_reverse.setChecked(st.reverse)
        _set_combo(self.cb_paper, st.paper)
        _set_combo(self.cb_orient, st.orientation)
        self.sp_margin.setValue(st.margin_mm)
        _set_combo(self.cb_layout, st.layout)
        self.stack.setCurrentIndex(self.cb_layout.currentIndex())
        _set_combo(self.cb_scale, st.scale_mode)
        self.sp_scale.setValue(st.custom_scale)
        self.chk_autorot.setChecked(st.auto_rotate)
        self.chk_center.setChecked(st.center)
        self.sp_cols.setValue(st.nup_cols)
        self.sp_rows.setValue(st.nup_rows)
        i = self.cb_nup.findData((st.nup_cols, st.nup_rows))
        self.cb_nup.setCurrentIndex(i if i >= 0 else self.cb_nup.count() - 1)
        _set_combo(self.cb_order, st.nup_order)
        self.sp_gap.setValue(st.nup_gap_mm)
        self.chk_borders.setChecked(st.nup_borders)
        self.chk_repeat.setChecked(st.nup_repeat)
        _set_combo(self.cb_binding, st.booklet_binding)
        self.sp_signature.setValue(st.booklet_signature)
        self.sp_gutter.setValue(st.booklet_gutter_mm)
        _set_combo(self.cb_poster_mode, st.poster_mode)
        self.sp_poster_scale.setValue(st.poster_scale)
        self.sp_poster_wide.setValue(st.poster_sheets_wide)
        self.sp_overlap.setValue(st.poster_overlap_mm)
        self.chk_cut.setChecked(st.poster_cutmarks)
        self.chk_labels.setChecked(st.poster_labels)
        _set_combo(self.cb_color, st.color_mode)
        self.sl_bright.setValue(st.brightness)
        self.sl_contrast.setValue(st.contrast)
        self.sl_gamma.setValue(int(round(st.gamma * 100)))
        self.sl_threshold.setValue(st.bw_threshold)
        self.sl_toner.setValue(st.toner_saving)
        self.chk_bg.setChecked(st.remove_background)
        self.chk_invert.setChecked(st.invert)
        self.chk_annots.setChecked(st.print_annots)
        self.chk_mirror.setChecked(st.mirror)
        self.chk_pborder.setChecked(st.page_border)
        self.ed_wm.setText(st.watermark)
        self.sl_wm.setValue(st.watermark_opacity)
        self.ed_header.setText(st.header)
        self.ed_footer.setText(st.footer)
        # refrescar etiquetas de sliders
        for s in self.findChildren(QSlider):
            s.valueChanged.emit(s.value())
        self._loading = False
        self.schedule()

    def _update_enabled(self, st: PrintSettings):
        self.sp_scale.setEnabled(st.scale_mode == "custom")
        custom = self.cb_nup.currentData() is None
        self.sp_cols.setEnabled(custom)
        self.sp_rows.setEnabled(custom)
        self.sl_threshold.setEnabled(st.color_mode == "bw")
        self.sl_toner.setEnabled(st.color_mode == "toner")
        self.chk_rev_backs.setEnabled(st.duplex == "manual")
        self.chk_collate.setEnabled(st.copies > 1)
        self.sp_poster_scale.setEnabled(st.poster_mode == "scale")
        self.sp_poster_wide.setEnabled(st.poster_mode == "sheets")

    # ================================================================ impresora
    def on_printer_changed(self):
        name = self.cb_printer.currentData()
        if name:
            self.printer.setPrinterName(name)
        info = QPrinterInfo.printerInfo(name) if name else QPrinterInfo()
        bits = []
        if not info.isNull():
            duplex_modes = info.supportedDuplexModes()
            has_duplex = any(m != QPrinter.DuplexNone for m in duplex_modes) if duplex_modes else False
            bits.append("Dúplex: sí" if has_duplex else "Dúplex: no (usa el asistente manual)")
            bits.append("Color: sí" if info.supportedColorModes() and QPrinter.Color in info.supportedColorModes()
                        else "Color: —")
            res = info.supportedResolutions()
            if res:
                bits.append(f"Máx. {max(res)} ppp")
            st = info.state()
            if st == QPrinter.Error:
                bits.append("⚠ en error")
        self.lbl_status.setText("  ·  ".join(bits))
        self.schedule()

    def open_driver_dialog(self):
        self.printer.setPrinterName(self.cb_printer.currentData() or "")
        dlg = QPrintDialog(self.printer, self)
        dlg.setWindowTitle("Propiedades de la impresora")
        dlg.setOption(QPrintDialog.PrintPageRange, False)
        if dlg.exec() == QDialog.Accepted:
            name = self.printer.printerName()
            if self.cb_printer.findData(name) >= 0 and name != self.cb_printer.currentData():
                self.cb_printer.blockSignals(True)
                _set_combo(self.cb_printer, name)
                self.cb_printer.blockSignals(False)
            self.lbl_status.setText(self.lbl_status.text() + "  ·  ajustes del controlador aplicados")

    def _min_margin_mm(self) -> float:
        try:
            lay = self.printer.pageLayout()
            mm = lay.minimumMargins()
            units = lay.units()
            vals = [mm.left(), mm.top(), mm.right(), mm.bottom()]
            v = max(vals)
            if units == QPageLayout.Point:
                return v / MM
            if units == QPageLayout.Millimeter:
                return v
            if units == QPageLayout.Inch:
                return v * 25.4
            return v / MM
        except Exception:
            return 0.0

    # ================================================================ vista previa
    def schedule(self, *a):
        if not self._loading:
            self._timer.start()

    def compute_sheets(self, st=None):
        st = st or self.settings()
        try:
            return st, select_sheets(build_sheets(self.doc, st, self.current_page), st), None
        except ValueError:
            return st, [], "Intervalo de páginas no válido"

    def refresh_preview(self):
        st, sheets, err = self.compute_sheets()
        self._update_enabled(st)
        self.sheets = sheets
        self.preview_index = max(0, min(self.preview_index, len(sheets) - 1))
        mm = self._min_margin_mm()
        self.lbl_margin_warn.setText(
            f"La impresora no imprime a menos de {mm:.1f} mm del borde; el contenido podría recortarse."
            if mm > 0 and st.margin_mm + 0.05 < mm else "")
        if err or not sheets:
            self.preview.setPixmap(QPixmap())
            self.preview.setText(err or "No hay páginas que imprimir")
            self.lbl_sheet.setText("")
            self.lbl_summary.setText("")
            self.btn_print.setEnabled(False)
            return
        self.btn_print.setEnabled(True)
        self.render_preview(st)
        n = len(sheets)
        if st.duplex in ("long", "short", "manual"):
            physical = (n + 1) // 2
        else:
            physical = n
        txt = f"<b>{n}</b> cara(s) a imprimir → <b>{physical * st.copies}</b> hoja(s) de papel"
        if st.copies > 1:
            txt += f" ({st.copies} copias{', intercaladas' if st.collate else ''})"
        if st.layout == "booklet":
            txt += "<br>Folleto: imprime a doble cara (borde corto) y dobla por la mitad."
        if st.duplex == "manual":
            txt += "<br>Dúplex manual: primero los anversos; después te pediré dar la vuelta al papel."
        self.lbl_summary.setText(txt)

    def render_preview(self, st=None):
        st = st or self.settings()
        if not self.sheets:
            return
        sheet = self.sheets[self.preview_index]
        avail = self.preview.size() - QSize(30, 30)
        dpr = self.devicePixelRatioF()
        scale = min(avail.width() / sheet.width, avail.height() / sheet.height)
        dpi = max(10.0, scale * 72.0 * dpr)
        img = render_sheet_image(self.doc, sheet, st, dpi, self.preview_index + 1, len(self.sheets),
                                 self.doc_name)
        # sombra + margen visual
        w, h = img.width(), img.height()
        canvas = QImage(w + int(8 * dpr), h + int(8 * dpr), QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.fillRect(int(6 * dpr), int(6 * dpr), w, h, QColor(0, 0, 0, 90))
        p.drawImage(0, 0, img)
        m = st.margin_mm * MM * dpi / 72.0
        if m > 1:
            pen = p.pen()
            pen.setColor(QColor(0, 120, 215, 70))
            pen.setStyle(Qt.DotLine)
            p.setPen(pen)
            p.drawRect(int(m), int(m), int(w - 2 * m), int(h - 2 * m))
        p.end()
        pm = QPixmap.fromImage(canvas)
        pm.setDevicePixelRatio(dpr)
        self.preview.setPixmap(pm)
        self.lbl_sheet.setText(f"Cara {self.preview_index + 1} de {len(self.sheets)}"
                               + ("  ·  " + ("anverso" if self.preview_index % 2 == 0 else "reverso")
                                  if st.duplex != "none" or st.layout == "booklet" else ""))

    def goto_sheet(self, i):
        if not self.sheets:
            return
        self.preview_index = max(0, min(i, len(self.sheets) - 1))
        self.render_preview()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.schedule()

    def wheelEvent(self, e):
        if self.preview.underMouse():
            self.goto_sheet(self.preview_index + (1 if e.angleDelta().y() < 0 else -1))
        else:
            super().wheelEvent(e)

    # ================================================================ preajustes
    def reload_presets(self):
        self.cb_preset.clear()
        self.cb_preset.addItem("— elegir —", None)
        for k in BUILTIN_PRESETS:
            self.cb_preset.addItem("⚙ " + k, ("builtin", k))
        for k in load_presets():
            if k != LAST_KEY:
                self.cb_preset.addItem(k, ("user", k))

    def load_preset(self):
        d = self.cb_preset.currentData()
        if not d:
            return
        kind, name = d
        if kind == "builtin":
            base = PrintSettings(printer=self.cb_printer.currentData() or "")
            st = PrintSettings.from_dict({**base.__dict__, **BUILTIN_PRESETS[name]})
        else:
            st = PrintSettings.from_dict(load_presets()[name])
            if self.cb_printer.findData(st.printer) < 0:
                st.printer = self.cb_printer.currentData() or ""
        self.apply_settings(st)

    def save_preset(self):
        name, ok = QInputDialog.getText(self, "Guardar preajuste", "Nombre del preajuste:")
        if ok and name.strip():
            data = load_presets()
            data[name.strip()] = self.settings().__dict__
            save_presets(data)
            self.reload_presets()
            _set_combo(self.cb_preset, ("user", name.strip()))

    def delete_preset(self):
        d = self.cb_preset.currentData()
        if not d or d[0] != "user":
            QMessageBox.information(self, "Preajustes", "Selecciona un preajuste guardado por ti.")
            return
        data = load_presets()
        data.pop(d[1], None)
        save_presets(data)
        self.reload_presets()

    def _remember(self, st):
        data = load_presets()
        data[LAST_KEY] = st.__dict__
        save_presets(data)

    # ================================================================ salida
    def export_pdf(self):
        st, sheets, err = self.compute_sheets()
        if err or not sheets:
            return
        base = os.path.splitext(self.doc_name or "documento")[0]
        path, _ = QFileDialog.getSaveFileName(self, "Guardar diseño como PDF",
                                              base + "_impresion.pdf", "PDF (*.pdf)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            export_layout_pdf(self.doc, sheets, st, path, self.doc_name)
        except Exception as ex:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Error", f"No se pudo guardar:\n{ex}")
            return
        QApplication.restoreOverrideCursor()
        self._remember(st)
        QMessageBox.information(self, "PDF guardado", f"Se guardó el diseño en:\n{path}")

    def _setup_printer(self, st: PrintSettings, sheet_w: float, sheet_h: float):
        pr = self.printer
        if st.printer and pr.printerName() != st.printer:
            pr.setPrinterName(st.printer)
        pid = QT_PAGE_IDS.get(st.paper, QPageSize.A4)
        orient = QPageLayout.Landscape if sheet_w > sheet_h else QPageLayout.Portrait
        pr.setPageLayout(QPageLayout(QPageSize(pid), orient, QMarginsF(0, 0, 0, 0), QPageLayout.Point))
        pr.setFullPage(True)
        pr.setResolution(st.quality_dpi)
        pr.setColorMode(QPrinter.Color if st.color_mode == "color" else QPrinter.GrayScale)
        pr.setCopyCount(1)
        pr.setDocName(self.doc_name or "Documento")
        if st.duplex == "long":
            pr.setDuplex(QPrinter.DuplexLongSide)
        elif st.duplex == "short":
            pr.setDuplex(QPrinter.DuplexShortSide)
        else:
            pr.setDuplex(QPrinter.DuplexNone)

    def _run_job(self, st: PrintSettings, jobs: list, title: str) -> bool:
        """jobs: lista de (indice_hoja | None). Devuelve False si se cancela."""
        pr = self.printer
        painter = QPainter()
        if not painter.begin(pr):
            QMessageBox.critical(self, "Error", "No se pudo iniciar la impresión en la impresora seleccionada.")
            return False
        res = pr.resolution()
        dpi = float(min(st.quality_dpi, res))
        lut = build_lut(st)
        prog = QProgressDialog(title, "Cancelar", 0, len(jobs), self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        cancelled = False
        try:
            for k, idx in enumerate(jobs):
                prog.setValue(k)
                prog.setLabelText(f"{title}\nCara {k + 1} de {len(jobs)}")
                QApplication.processEvents()
                if prog.wasCanceled():
                    cancelled = True
                    break
                if k > 0:
                    pr.newPage()
                if idx is None:
                    continue
                painter.save()
                painter.scale(res / 72.0, res / 72.0)
                render_sheet(painter, self.doc, self.sheets[idx], st, dpi, idx + 1, len(self.sheets),
                             self.doc_name, cancel=prog.wasCanceled, lut=lut)
                painter.restore()
        finally:
            if cancelled:
                pr.abort()
            painter.end()
            prog.setValue(len(jobs))
        return not cancelled

    def do_print(self):
        st, sheets, err = self.compute_sheets()
        if err or not sheets:
            return
        self.sheets = sheets
        n = len(sheets)
        self._setup_printer(st, sheets[0].width, sheets[0].height)
        self._remember(st)

        def with_copies(seq):
            if st.copies <= 1:
                return list(seq)
            if st.collate:
                return [x for _ in range(st.copies) for x in seq]
            return [x for x in seq for _ in range(st.copies)]

        if st.duplex == "manual":
            fronts = list(range(0, n, 2))
            backs = list(range(1, n, 2))
            if len(backs) < len(fronts):
                backs.append(None)
            fr = fronts * st.copies
            bk = backs * st.copies
            if st.manual_reverse_backs:
                bk = list(reversed(bk))
            if not self._run_job(st, fr, "Imprimiendo anversos…"):
                return
            if not any(b is not None for b in bk):
                self.accept()
                return
            r = QMessageBox.question(
                self, "Dúplex manual",
                "Se han enviado los ANVERSOS.\n\n"
                "1. Espera a que salgan todas las hojas.\n"
                "2. Coge el montón y vuelve a meterlo en la bandeja dado la vuelta\n"
                "   (normalmente: cara impresa hacia arriba, borde superior hacia dentro;\n"
                "   depende de tu impresora).\n"
                "3. Pulsa Aceptar para imprimir los REVERSOS.",
                QMessageBox.Ok | QMessageBox.Cancel)
            if r != QMessageBox.Ok:
                return
            self.printer.setDuplex(QPrinter.DuplexNone)
            if self._run_job(st, bk, "Imprimiendo reversos…"):
                self.accept()
            return

        seq = list(range(n))
        if st.duplex in ("long", "short") and st.copies > 1 and st.collate and n % 2 == 1:
            seq = seq + [None]  # cada copia empieza en hoja nueva
        jobs = with_copies(seq)
        if jobs and jobs[-1] is None:
            jobs.pop()
        if self._run_job(st, jobs, "Imprimiendo…"):
            self.accept()
