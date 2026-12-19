"""Threading util helpers."""

import ctypes
import inspect
import logging
import threading
import time
from typing import Any

THREADING_SHUTDOWN_TIMEOUT = 10

_LOGGER = logging.getLogger(__name__)


def deadlock_safe_shutdown() -> None:
    """Shutdown that will not deadlock.

    threading._shutdown waits forever for a thread that never ends.
    """
    # One deadline for all joins, so a thread still busy (for example when a
    # stop stage timed out) can use the whole remaining timeout.
    deadline = time.monotonic() + THREADING_SHUTDOWN_TIMEOUT
    hook_thread = _start_threading_atexits()

    remaining_threads = [
        thread
        for thread in threading.enumerate()
        if thread is not threading.main_thread()
        and not thread.daemon
        and thread.is_alive()
    ]
    # Joined last: once the workers it stops have ended it is done as well.
    if hook_thread is not None:
        remaining_threads.append(hook_thread)

    for thread in remaining_threads:
        try:
            thread.join(deadline - time.monotonic())
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Failed to join thread: %s", err)


def _start_threading_atexits() -> threading.Thread | None:
    """Start the exit hooks that threading._shutdown would run.

    They stop idle executor workers but may block, so they run in a daemon
    thread, joined within the shutdown deadline. threading._SHUTTING_DOWN stays
    unset, so a first use of ThreadPoolExecutor after this point can still
    import it.
    """
    atexits = list(reversed(getattr(threading, "_threading_atexits", ())))
    if not atexits:
        return None

    def _run() -> None:
        for atexit_call in atexits:
            try:
                atexit_call()
            except Exception:
                _LOGGER.exception("Failed to run threading exit hook")

    hook_thread = threading.Thread(target=_run, name="threading_atexits", daemon=True)
    try:
        hook_thread.start()
    except RuntimeError as err:
        _LOGGER.warning("Failed to start threading exit hooks: %s", err)
        return None
    return hook_thread


def async_raise(tid: int, exctype: Any) -> None:
    """Raise an exception in the threads with id tid."""
    if not inspect.isclass(exctype):
        raise TypeError("Only types can be raised (not instances)")

    c_tid = ctypes.c_ulong(tid)  # changed in python 3.7+
    res = ctypes.pythonapi.PyThreadState_SetAsyncExc(c_tid, ctypes.py_object(exctype))

    if res == 1:
        return

    if res == 0:
        raise ValueError("Thread not found")

    # "if it returns a number greater than one, you're in trouble,
    # and you should call it again with exc=NULL to revert the effect"
    ctypes.pythonapi.PyThreadState_SetAsyncExc(c_tid, None)
    raise SystemError("PyThreadState_SetAsyncExc failed")


class ThreadWithException(threading.Thread):
    """A thread class that supports raising exception in the thread from another thread.

    Based on
    https://stackoverflow.com/questions/323972/is-there-any-way-to-kill-a-thread/49877671

    """

    def raise_exc(self, exctype: Any) -> None:
        """Raise the given exception type in the context of this thread."""
        assert self.ident
        async_raise(self.ident, exctype)
