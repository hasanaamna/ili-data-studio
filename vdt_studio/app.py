"""Entry point of the desktop application."""
import multiprocessing
import sys


def main():
    multiprocessing.freeze_support()
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from .cli import main as cli_main
        return cli_main(sys.argv[2:])
    from PySide6.QtWidgets import QApplication
    from .logsetup import setup_logging
    from . import APP_NAME
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("VDT")
    app.setStyle("Fusion")
    from .gui.main_window import MainWindow
    w = MainWindow()
    w.show()
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        w.open_run(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
