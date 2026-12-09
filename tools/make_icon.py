from PySide6.QtGui import QGuiApplication, QImage, QPainter, QColor, QFont, QPainterPath, QPen
from PySide6.QtCore import Qt, QRectF
app = QGuiApplication([])
imgs = []
for s in (256, 64, 48, 32, 16):
    im = QImage(s, s, QImage.Format_ARGB32); im.fill(Qt.transparent)
    p = QPainter(im); p.setRenderHint(QPainter.Antialiasing)
    k = s / 256
    path = QPainterPath(); path.addRoundedRect(QRectF(40*k, 16*k, 176*k, 224*k), 18*k, 18*k)
    p.fillPath(path, QColor("#ffffff")); p.setPen(QPen(QColor("#2b5797"), max(1, 8*k))); p.drawPath(path)
    p.fillRect(QRectF(40*k, 150*k, 176*k, 70*k), QColor("#d83b01"))
    f = QFont("Segoe UI", 10, QFont.Black); f.setPixelSize(max(6, int(58*k))); p.setFont(f)
    p.setPen(Qt.white); p.drawText(QRectF(40*k, 150*k, 176*k, 70*k), Qt.AlignCenter, "PDF")
    p.setPen(QPen(QColor("#9aa7b8"), max(1, 10*k)))
    for y in (60, 90, 120):
        p.drawLine(int(70*k), int(y*k), int(186*k), int(y*k))
    p.end(); imgs.append(im)
imgs[0].save("icon.png")
imgs[0].save("icon.ico")
