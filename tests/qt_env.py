"""Run Qt on the offscreen platform (no window on screen) and share one QApplication."""

import os

from PySide6.QtWidgets import QApplication


def wait_prediction(tab, safety: float = 60.0) -> None:
    """Poll until the planning prediction of the open survey is on hand (or there is nothing
    to predict). Event-driven: no fixed sleep, only a safety limit."""
    import time

    planner = tab.planner
    end = time.monotonic() + safety
    while time.monotonic() < end:
        if planner._debounce.isActive():  # what the timer would do after its delay
            planner._debounce.stop()
            planner.start()
        planner.poll()
        QApplication.processEvents()
        if planner.ensure_current():
            return
        time.sleep(0.002)
    raise AssertionError("the prediction did not finish")


def ensure_app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # read when the app is created
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])
