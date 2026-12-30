"""python -m golos.ui.make_icon out.ico: the drawn app icon as a file, for shortcuts."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication

from . import theme

if __name__ == "__main__":
    app = QGuiApplication([])
    sys.exit(not theme.icon().pixmap(256, 256).save(sys.argv[1], "ICO"))
