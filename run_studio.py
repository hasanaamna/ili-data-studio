"""Start VDT ILI Data Studio from source:  py run_studio.py   (or: py run_studio.py --cli ...)"""
import multiprocessing
import sys

from vdt_studio.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
