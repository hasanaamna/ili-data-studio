"""The "Tool motion" tab: a 2D / 3D replay of how the tool moved along the run.

The replay is a web page (resources/motion/index.html).  It is shown inside the Studio with Qt WebEngine; where that
is not installed the same page opens in the web browser.  Its data is built once per run by vdt_studio.motion.builder
(speed from the odometer wheels, sensor bumps, stops and shoots, your weld marks) and kept in <run>/motion/data.
"""
from __future__ import annotations

import html
import logging
import time

from PySide6.QtCore import QObject, Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..motion import builder, server
from .workers import Job, start_job

log = logging.getLogger("vdt.gui")

try:                                   # optional: without it the page opens in the web browser
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
    from PySide6.QtWebEngineWidgets import QWebEngineView
    HAVE_WEB = True
except Exception as _e:                # depends on the installation
    log.info("Qt WebEngine is not available (%s); the tool motion page opens in the web browser", _e)
    HAVE_WEB = False

if HAVE_WEB:
    class _Page(QWebEnginePage):
        """Only talks to the local page server and writes the page's errors to the Studio log."""

        def javaScriptConsoleMessage(self, level, message, line, source):
            if level != QWebEnginePage.JavaScriptConsoleMessageLevel.InfoMessageLevel:
                log.warning("tool motion page: %s (%s:%s)", message, source, line)

        def acceptNavigationRequest(self, url, nav_type, is_main_frame):
            ok = url.scheme() == "about" or (url.scheme() == "http" and url.host() == "127.0.0.1")
            if not ok:
                log.warning("tool motion page: blocked navigation to %s", url.toString())
            return ok


class _Relay(QObject):
    """Hands a background job's signals to the tab in the GUI thread.

    Slots of a QObject are called in its own thread; a lambda would run in the worker thread and touch widgets from there.
    """

    def __init__(self, tab, job):
        super().__init__(tab)
        self.tab, self.job = tab, job
        job.progress.connect(self.on_progress)
        job.finished.connect(self.on_done)
        job.failed.connect(self.on_failed)

    @Slot(int, int, str)
    def on_progress(self, done, total, msg):
        self.tab._on_progress(self.job, done, total, msg)

    @Slot(object)
    def on_done(self, res):
        self.tab._on_done(self.job, res)

    @Slot(str)
    def on_failed(self, text):
        self.tab._on_failed(self.job, text)


INTRO = ("<p>See how the tool moved along this run, in 2D and 3D: speed, stops and starts, lurching, the all-sensor bumps and "
         "your weld marks, log by log, with a whole-run overview.</p>"
         "<p>It reads the odometer wheels, the sensor arms and the orientation sensor of every data log once and keeps the "
         "result in the run's <b>motion</b> folder (about a minute for 150 logs). The run's own files are not changed.</p>"
         "<p>The same build gives the <b>Data viewer</b> the odometer distance it shows next to the mouse pointer.</p>")


class MotionTab(QWidget):
    TEXT_W = 660

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.run = None
        self._job = None
        self._view = self._page = self._profile = None
        self._shown_key = None
        self._main_action = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)

        # header: what is shown + actions
        head = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setTextFormat(Qt.RichText)
        self.btn_rebuild = QPushButton("Rebuild…")
        self.btn_rebuild.setToolTip("Update the replay (after changing weld marks, or to use another wheel data folder)")
        self.btn_browser = QPushButton("Open in web browser")
        self.btn_browser.setToolTip("Show the same replay in your web browser")
        head.addWidget(self.lbl_status, 1)
        head.addWidget(self.btn_rebuild)
        head.addWidget(self.btn_browser)
        lay.addLayout(head)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        # page 0: a message with one button
        msg = QWidget()
        ml = QVBoxLayout(msg)
        inner = QWidget()                                # fixed width so the wrapped text gets its full height
        inner.setFixedWidth(self.TEXT_W + 40)
        il = QVBoxLayout(inner)
        self.lbl_title = QLabel()
        self.lbl_title.setAlignment(Qt.AlignCenter)
        self.lbl_title.setStyleSheet("font-size:20px; font-weight:600;")
        self.lbl_text = QLabel()
        self.lbl_text.setWordWrap(True)
        self.lbl_text.setTextFormat(Qt.RichText)
        self.lbl_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_text.setFixedWidth(self.TEXT_W)
        self.btn_main = QPushButton()
        self.btn_main.setMinimumHeight(34)
        self.btn_main.setMinimumWidth(240)
        il.addWidget(self.lbl_title)
        il.addWidget(self.lbl_text)
        il.addSpacing(8)
        il.addWidget(self.btn_main, 0, Qt.AlignHCenter)
        ml.addStretch(1)
        ml.addWidget(inner, 0, Qt.AlignHCenter)
        ml.addStretch(2)
        self.stack.addWidget(msg)
        # page 1: progress of a build
        prog = QWidget()
        pl = QVBoxLayout(prog)
        pl.addStretch(1)
        self.lbl_prog = QLabel("Building tool motion data…")
        self.lbl_prog.setAlignment(Qt.AlignCenter)
        self.lbl_prog.setStyleSheet("font-size:16px;")
        self.bar = QProgressBar()
        self.bar.setMinimumWidth(480)
        self.btn_cancel = QPushButton("Cancel")
        pl.addWidget(self.lbl_prog)
        pl.addWidget(self.bar, 0, Qt.AlignHCenter)
        pl.addWidget(self.btn_cancel, 0, Qt.AlignHCenter)
        pl.addStretch(2)
        self.stack.addWidget(prog)
        # page 2: the replay
        self.web_host = QWidget()
        self.web_lay = QVBoxLayout(self.web_host)
        self.web_lay.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.web_host)

        self.btn_rebuild.clicked.connect(self.rebuild)
        self.btn_browser.clicked.connect(self.open_in_browser)
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_main.clicked.connect(lambda: self._main_action() if self._main_action else None)
        self._header(False)

    # ------------------------------------------------------------------ called by the main window
    def set_run(self, run):
        self.run = run
        self._shown_key = None
        if self._job is not None:                  # a build of the previous run: stop it and ignore its result
            self._job.cancel.set()
            self._job = None
        self._refresh()

    def showEvent(self, e):
        super().showEvent(e)
        self._refresh()

    def shutdown(self):
        """Window is closing: stop a running build and release the web view (page before profile)."""
        for th, job in getattr(self, "_vdt_threads", []):
            job.cancel.set()
            try:
                if th.isRunning():
                    th.quit()
                    th.wait(8000)
            except RuntimeError:                       # thread object already deleted: it has finished
                pass
        if self._view is not None:
            self._page.deleteLater()
            self._view.deleteLater()
            self._profile.deleteLater()
            self._view = self._page = self._profile = None

    # ------------------------------------------------------------------ what is on screen
    def _header(self, ready, text="", browser=True):
        self.lbl_status.setText(text)
        self.btn_rebuild.setVisible(ready)
        self.btn_browser.setVisible(ready and browser)

    def _say(self, title, body, button=None, action=None, ready=False, text=""):
        self.lbl_title.setText(title)
        self.lbl_text.setText(body)
        doc = QTextDocument()                          # a wrapped label does not always get its full height in a layout
        doc.setDefaultFont(self.lbl_text.font())
        doc.setHtml(body)
        doc.setTextWidth(self.TEXT_W)
        self.lbl_text.setFixedHeight(int(doc.size().height()) + 8)
        self._main_action = action
        self.btn_main.setVisible(bool(button))
        if button:
            self.btn_main.setText(button)
        self.stack.setCurrentIndex(0)
        self._header(ready, text, browser=False)

    def _refresh(self):
        if not self.isVisible():
            return                                    # the page is loaded when the tab is opened
        r = self.run
        if r is None:
            self._say("Tool motion replay", "<p>Open a run first (File &gt; Open run…).</p>")
            return
        if self._job is not None:
            self.stack.setCurrentIndex(1)
            self._header(False)
            return
        meta = builder.read_meta(r.dir)
        if meta is None:
            self._shown_key = None
            self._say("Tool motion replay", INTRO, "Build tool motion data", self.start_build)
            return
        key = (r.dir, meta.get("built"))
        text = html.escape(f"Built {meta.get('built')}: {meta.get('logs')} data logs, {meta.get('marks')} weld marks. "
                           f"Wheel counters: {(meta.get('wheels') or {}).get('folder') or 'the run itself'}.")
        sig = builder.marks_signature(r.dir)
        if sig != meta.get("marks_sig"):
            text += " <b style='color:#b45309'>The weld marks have changed since then. Use Rebuild to update the replay.</b>"
        srv = server.get_server()
        srv.data_dir = builder.data_dir(r.dir)
        if not HAVE_WEB:
            self._say("The replay is ready",
                      "<p>This installation of the Studio has no built-in web view, so the replay opens in your web browser.</p>",
                      "Open the replay in the web browser", self.open_in_browser, ready=True, text=text)
            return
        self._header(True, text)
        if key == self._shown_key and self.stack.currentIndex() == 2:
            return
        view = self._ensure_view()
        view.load(QUrl(srv.url(theme="light", extra=f"r={int(time.time())}")))
        self.stack.setCurrentIndex(2)
        self._shown_key = key

    def _ensure_view(self):
        if self._view is None:
            self._profile = QWebEngineProfile(self)                 # no name: nothing is stored on disk
            self._view = QWebEngineView(self)
            self._page = _Page(self._profile, self._view)
            self._view.setPage(self._page)
            self._view.setContextMenuPolicy(Qt.NoContextMenu)
            self.web_lay.addWidget(self._view)
        return self._view

    # ------------------------------------------------------------------ actions
    def open_in_browser(self):
        if self.run is None or builder.read_meta(self.run.dir) is None:
            return
        srv = server.get_server()
        srv.data_dir = builder.data_dir(self.run.dir)
        QDesktopServices.openUrl(QUrl(srv.url()))

    def rebuild(self):
        if self.run is None:
            return
        meta = builder.read_meta(self.run.dir) or {}
        has_csv = (meta.get("wheels") or {}).get("kind") == "csv"
        box = QMessageBox(self)
        box.setWindowTitle("Rebuild tool motion data")
        box.setText("Rebuild the replay with the current weld marks?\nA few seconds when only the weld marks changed since the last build; "
                    "the data logs are read again (about a minute for 150 logs) only if they changed or you choose another wheel data folder.")
        b_go = box.addButton("Rebuild", QMessageBox.AcceptRole)
        b_dir = box.addButton("Use another wheel data folder…", QMessageBox.ActionRole) if has_csv else None
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() is b_go:
            self.start_build()
        elif b_dir is not None and box.clickedButton() is b_dir:
            self.start_build(choose_folder=True)

    def _choose_folder(self, why=None):
        if why:
            QMessageBox.information(self, "Wheel data", why)
        start = builder.load_settings(self.run.dir).get("wheel_dir") or self.run.get("source") or ""
        return QFileDialog.getExistingDirectory(self, "Folder with the DataLogs-N.csv copies (columns ODDO1 to ODDO4)", start) or None

    def start_build(self, choose_folder=False):
        r = self.run
        if r is None or self._job is not None:
            return
        folder = None
        try:
            if choose_folder:
                folder = self._choose_folder()
                if folder is None:
                    return
            builder.Wheels.for_run(r, folder or builder.load_settings(r.dir).get("wheel_dir"))
        except builder.NoWheels as e:
            folder = self._choose_folder(str(e))
            if folder is None:
                return
            try:
                builder.Wheels.for_run(r, folder)
            except builder.MotionError as e2:
                QMessageBox.warning(self, "Wheel data", str(e2))
                return
        except builder.MotionError as e:
            QMessageBox.warning(self, "Tool motion", str(e))
            return
        job = Job(builder.build, r.dir, wheel_dir=folder)
        _Relay(self, job)
        self._job = job
        self.bar.setRange(0, 0)
        self.lbl_prog.setText("Starting…")
        self.btn_cancel.setEnabled(True)
        self._header(False)
        self.stack.setCurrentIndex(1)
        start_job(self, job)

    def _cancel(self):
        if self._job is not None:
            self._job.cancel.set()
            self.lbl_prog.setText("Cancelling…")
            self.btn_cancel.setEnabled(False)

    def _on_progress(self, job, done, total, msg):
        if job is not self._job or job.cancel.is_set():
            return
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(done)
        self.lbl_prog.setText(f"Reading {msg} ({done} of {total})" if done < total else "Summarising the run…")

    def _finish(self, job):
        """True when the result belongs to a build that is no longer wanted (another run was opened meanwhile)."""
        if job is not self._job:
            return True
        self._job = None
        return False

    def _on_done(self, job, res):
        if self._finish(job):
            return
        self._shown_key = None
        if res.get("cancelled"):
            self._say("Cancelled", "<p>The tool motion data was not built.</p>", "Build tool motion data", self.start_build)
            return
        self.main.viewer.reload_odo()                  # the build also wrote the odometer distance the data viewer shows
        self._refresh()
        if res.get("warnings"):
            QMessageBox.information(self, "Tool motion", "Built, but:\n" + "\n".join(res["warnings"][:8]))

    def _on_failed(self, job, text):
        if self._finish(job):
            return
        first = text.strip().splitlines()[0] if text.strip() else "unknown error"
        self._say("Could not build the tool motion data",
                  f"<p>{html.escape(first)}</p><p>Details are in the log (Tools &gt; Open log folder).</p>",
                  "Try again", self.start_build)
