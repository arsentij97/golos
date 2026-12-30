"""python packaging/make_iconset.py Golos.iconset: the drawn app icon in the sizes that Apple's iconutil wants."""
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QPainter, QPixmap

from golos.ui import theme

app = QGuiApplication([])
folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
for points in (16, 32, 128, 256, 512):
    for scale in (1, 2):
        size = points * scale
        margin = round(size * 0.1)  # icons on macOS do not fill their square
        canvas = QPixmap(size, size)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.drawPixmap(margin, margin, theme._draw_icon(size - 2 * margin, "ready"))
        painter.end()
        name = f"icon_{points}x{points}{'@2x' if scale == 2 else ''}.png"
        if not canvas.save(str(folder / name)):
            sys.exit(f"could not write {name}")
