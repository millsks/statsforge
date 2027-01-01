"""Make sure that a session which stops also ends.

Jupyter Server reads files in threads. If it stops while one is at work, the thread waits for an answer that can't come
anymore, and Python waits for the thread. The session would then keep its memory, although nobody can reach it.
"""

import logging
import os
import sys
import threading
import time
from contextlib import suppress

GRACE = 5  # seconds for threads to finish what they are writing


def make_sure(grace: float = GRACE):
    threading.Thread(target=_end, args=(grace,), name="statsforge-ending", daemon=True).start()


def _end(grace: float):
    threading.main_thread().join()  # the server has stopped by then, and only other threads are left
    time.sleep(grace)
    for finish in (logging.shutdown, sys.stdout.flush, sys.stderr.flush):
        with suppress(Exception):
            finish()
    os._exit(0)
