#!/usr/bin/env python3
"""Starts the desktop wallet. The wallet itself is in qt_wallet.py.

This file stays tiny because every mining process loads it as it starts.
"""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()    # in the packaged app, mining processes stop here
    import qt_wallet
    sys.exit(qt_wallet.main())
