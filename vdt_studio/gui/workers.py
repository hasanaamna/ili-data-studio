"""Run long jobs (stitch, export) in a background thread with progress signals."""
from __future__ import annotations

import logging
import threading
import traceback

from PySide6.QtCore import QObject, QThread, Signal

log = logging.getLogger("vdt.gui")


class Job(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, **kw):
        super().__init__()
        self.fn, self.args, self.kw = fn, args, kw
        self.cancel = threading.Event()

    def run(self):
        try:
            res = self.fn(*self.args, progress=self._p, cancel=self.cancel, **self.kw)
            self.finished.emit(res)
        except Exception as e:  # report every error to the user and the log
            log.error("job failed: %s\n%s", e, traceback.format_exc())
            self.failed.emit(f"{e}\n\n{traceback.format_exc()}")

    def _p(self, done, total, msg):
        self.progress.emit(int(done), int(total), str(msg))


def start_job(parent, job: Job):
    th = QThread(parent)
    job.moveToThread(th)
    th.started.connect(job.run)
    job.finished.connect(th.quit)
    job.failed.connect(th.quit)
    th.finished.connect(th.deleteLater)
    th.start()
    parent._vdt_threads = getattr(parent, "_vdt_threads", []) + [(th, job)]
    return th
