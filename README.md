# PDF Ligero

Visor y editor de PDF para Windows con impresión avanzada, en **un único `.exe`**.
Sin cuentas, sin anuncios y sin telemetría.

**Descarga:** la última versión está en *Releases* (`PDFLigero.exe`).

## Funciones

- **Lectura:** miniaturas, búsqueda, zoom, pantalla completa, arrastrar y soltar.
- **Edición de texto como en Acrobat:** clic en un párrafo para editarlo. Cada línea se queda en
  su sitio y solo se reescriben las líneas que cambias. Se conservan las negritas, los colores y
  la justificación.
- **Detección de tipografías:** al editar se muestra qué tipografía usa el texto y si la tienes.
  Puede ser una fuente de Windows, una incluida en el PDF, una de Google Fonts (con botón para
  descargarla) o una propia que añadas desde un archivo `.ttf`/`.otf` (botón «＋ Tipografía»).
- **OCR (reconocimiento de texto)** con el motor integrado de Windows, sin conexión: copiar el
  texto de una imagen, convertirlo en texto editable o hacer buscable un PDF escaneado.
- **Anotaciones:** resaltado, comentarios, notas, dibujo y firma, rectángulos, imágenes.
- **Páginas:** reordenar, girar, duplicar, insertar, extraer, eliminar, combinar, dividir y numerar.
- **Impresión avanzada:** N páginas por hoja, folleto, póster, dúplex manual, escala de grises,
  B/N con umbral, ahorro de tóner, marca de agua, encabezado y pie, preajustes y vista previa.
- **Seguridad:** no ejecuta JavaScript de los PDF y no abre adjuntos ni enlaces automáticamente.
  Cifrado AES-256.

## Actualizaciones

Al iniciarse (como mucho una vez al día) la app consulta la última *Release* de este repositorio.
Si hay una versión nueva muestra un aviso, y **solo la instala si aceptas**. Antes de sustituir
el `.exe` verifica la huella SHA-256 publicada.

Cada lunes, GitHub Actions comprueba si hay una versión nueva del motor PDF (PyMuPDF/MuPDF).
Si la hay, compila, ejecuta la autoprueba y publica una versión nueva automáticamente.

Para publicar una versión a mano: cambia `APP_VERSION` en `version.py`, haz commit y ejecuta
`git tag -a v1.2.0 -m "Novedades…"` y `git push --follow-tags`.

## Compilar en local (Python 3.12 o superior)

```powershell
pip install -r requirements.txt
python tools/make_version_file.py
pyinstaller --noconfirm --clean PDFLigero.spec
dist\PDFLigero.exe --selftest resultado.json
```

## Licencia

Usa [PyMuPDF](https://github.com/pymupdf/PyMuPDF) (AGPL-3.0), así que este proyecto se
distribuye también bajo **AGPL-3.0**.
