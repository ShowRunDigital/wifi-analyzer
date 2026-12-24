"""Run Qt on the offscreen platform (no window on screen) and share one QApplication."""

import os

from PySide6.QtWidgets import QApplication


def ensure_app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # read when the app is created
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])
