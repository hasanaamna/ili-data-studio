"""Application log: %LOCALAPPDATA%/VDT_ILI_Studio/logs/vdt_studio_YYYYMMDD.log (plus run.log in each run)."""
import logging
import os
import time

from . import __version__


def log_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    d = os.path.join(base, "VDT_ILI_Studio", "logs")
    os.makedirs(d, exist_ok=True)
    return d


def setup_logging(level=logging.INFO):
    lg = logging.getLogger("vdt")
    if getattr(lg, "_vdt_ready", False):
        return lg
    lg.setLevel(level)
    fn = os.path.join(log_dir(), time.strftime("vdt_studio_%Y%m%d.log"))
    h = logging.FileHandler(fn, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    lg.addHandler(h)
    lg._vdt_ready = True
    lg.info("---- VDT ILI Data Studio v%s started ----", __version__)
    return lg
