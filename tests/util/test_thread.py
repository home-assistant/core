"""Test Home Assistant thread utils."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import Mock, patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.util import thread
from homeassistant.util.async_ import run_callback_threadsafe
from homeassistant.util.thread import ThreadWithException


async def test_thread_with_exception_invalid(hass: HomeAssistant) -> None:
    """Test throwing an invalid thread exception."""

    finish_event = asyncio.Event()

    def _do_nothing(*_):
        run_callback_threadsafe(hass.loop, finish_event.set)

    test_thread = ThreadWithException(target=_do_nothing)
    test_thread.start()
    await asyncio.wait_for(finish_event.wait(), timeout=0.1)

    with pytest.raises(TypeError):
        test_thread.raise_exc(_EmptyClass())
    test_thread.join()


async def test_thread_not_started(hass: HomeAssistant) -> None:
    """Test throwing when the thread is not started."""

    test_thread = ThreadWithException(target=lambda *_: None)

    with pytest.raises(AssertionError):
        test_thread.raise_exc(TimeoutError)


async def test_thread_fails_raise() -> None:
    """Test throwing after already ended."""

    test_thread = ThreadWithException(target=lambda *_: None)
    test_thread.start()
    test_thread.join()

    # After the thread has ended, its id may still briefly resolve to a live
    # thread state, so patch it to an id guaranteed not to exist to
    # deterministically exercise the "Thread not found" path.
    with (
        patch.object(test_thread, "_ident", -1),
        pytest.raises(ValueError, match="Thread not found"),
    ):
        test_thread.raise_exc(ValueError)


class _EmptyClass:
    """An empty class."""


def _thread_mock(
    *,
    alive: bool = True,
    daemon: bool = False,
    join: Callable[[float], None] | BaseException | None = None,
) -> Mock:
    """Return a mock thread."""
    return Mock(
        join=Mock(side_effect=join), daemon=daemon, is_alive=Mock(return_value=alive)
    )


class _RecordingThread(threading.Thread):
    """A thread that records how it is joined."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Create the thread."""
        super().__init__(*args, **kwargs)
        self.join_calls = 0
        self.join_timeouts: list[float | None] = []

    @override
    def join(self, timeout: float | None = None) -> None:
        """Record the join, then join."""
        self.join_calls += 1
        self.join_timeouts.append(timeout)
        super().join(timeout)


def _fake_threading(
    threads: list[Mock], atexits: list[Callable[[], None]]
) -> tuple[SimpleNamespace, list[_RecordingThread]]:
    """Return a stand-in for the threading module used by deadlock_safe_shutdown.

    The exit hooks are always replaced: the real ones (concurrent.futures) would
    set their global shutdown flag for the whole test process. Real threads are
    still used for the hooks; they are returned so the test can join them.
    """
    started: list[_RecordingThread] = []

    def _thread(*args: Any, **kwargs: Any) -> _RecordingThread:
        started.append(_RecordingThread(*args, **kwargs))
        return started[-1]

    fake = SimpleNamespace(
        enumerate=lambda: threads,
        main_thread=threading.main_thread,
        _threading_atexits=atexits,
        Thread=_thread,
    )
    return fake, started


class _Clock:
    """A monotonic clock that only moves when a join waits."""

    def __init__(self) -> None:
        """Start the clock at zero."""
        self.now = 0.0

    def monotonic(self) -> float:
        """Return the current time."""
        return self.now


def test_deadlock_safe_shutdown_skips_main_dead_and_daemon_threads() -> None:
    """Test the main, dead and daemon threads are not joined."""
    main_thread = _thread_mock()
    dead_thread = _thread_mock(alive=False)
    daemon_thread = _thread_mock(daemon=True)
    fake, _ = _fake_threading([main_thread, dead_thread, daemon_thread], [])
    fake.main_thread = lambda: main_thread

    with patch.object(thread, "threading", fake):
        thread.deadlock_safe_shutdown()

    assert not main_thread.join.called
    assert not dead_thread.join.called
    assert not daemon_thread.join.called


def test_deadlock_safe_shutdown_join_failure(caplog: pytest.LogCaptureFixture) -> None:
    """Test a failing join is logged and the remaining threads are still joined."""
    failing_thread = _thread_mock(join=Exception("boom"))
    normal_thread = _thread_mock()
    fake, _ = _fake_threading([failing_thread, normal_thread], [])
    clock = _Clock()

    with (
        patch.object(thread, "threading", fake),
        patch.object(thread, "time", SimpleNamespace(monotonic=clock.monotonic)),
    ):
        thread.deadlock_safe_shutdown()

    assert failing_thread.join.call_args.args == (thread.THREADING_SHUTDOWN_TIMEOUT,)
    assert normal_thread.join.call_args.args == (thread.THREADING_SHUTDOWN_TIMEOUT,)
    assert "Failed to join thread: boom" in caplog.text


@pytest.mark.parametrize(
    ("needs", "expected_timeouts"),
    [
        # Threads that never end: the first takes the whole timeout, the rest
        # get nothing, so the total stays at the timeout.
        pytest.param([math.inf] * 3, [10.0, 0.0, 0.0], id="all_hung"),
        # Idle threads that end at once leave the whole timeout to a busy one.
        pytest.param([0.0, 0.0, 6.0], [10.0, 10.0, 10.0], id="busy_after_idle"),
        # A thread that ends early leaves the rest of the time to the next.
        pytest.param([2.0, math.inf], [10.0, 8.0], id="rest_to_next"),
    ],
)
def test_deadlock_safe_shutdown_shared_deadline(
    needs: list[float], expected_timeouts: list[float]
) -> None:
    """Test all joins share one deadline."""
    clock = _Clock()
    timeouts: list[float] = []

    def _join(need: float) -> Callable[[float], None]:
        def _wait(timeout: float) -> None:
            timeouts.append(timeout)
            clock.now += min(need, timeout)

        return _wait

    threads = [_thread_mock(join=_join(need)) for need in needs]
    fake, _ = _fake_threading(threads, [])

    with (
        patch.object(thread, "threading", fake),
        patch.object(thread, "THREADING_SHUTDOWN_TIMEOUT", 10.0),
        patch.object(thread, "time", SimpleNamespace(monotonic=clock.monotonic)),
    ):
        thread.deadlock_safe_shutdown()

    assert timeouts == expected_timeouts
    assert clock.now <= 10.0


def test_deadlock_safe_shutdown_runs_atexits(caplog: pytest.LogCaptureFixture) -> None:
    """Test the exit hooks run in reverse order and a failing one is logged."""
    calls: list[str] = []

    def _failing() -> None:
        calls.append("failing")
        raise ValueError("hook failed")

    atexits = [lambda: calls.append("first"), _failing, lambda: calls.append("last")]
    fake, started = _fake_threading([], atexits)

    with patch.object(thread, "threading", fake):
        thread.deadlock_safe_shutdown()

    assert [t.daemon for t in started] == [True]
    assert [t.join_calls for t in started] == [1]
    assert calls == ["last", "failing", "first"]
    assert "Failed to run threading exit hook" in caplog.text
    assert "ValueError: hook failed" in caplog.text


def test_deadlock_safe_shutdown_joins_while_atexit_blocks() -> None:
    """Test a blocking exit hook does not hold up the joins or the deadline."""
    release = threading.Event()
    hook_started = threading.Event()
    hook_done = threading.Event()
    seen_at_join: list[tuple[bool, bool]] = []

    def _blocking() -> None:
        hook_started.set()
        release.wait(5)
        hook_done.set()

    def _join(_timeout: float) -> None:
        # The hook must already be running, and still blocked, when a join starts.
        seen_at_join.append((hook_started.wait(5), hook_done.is_set()))

    busy_thread = _thread_mock(join=_join)
    fake, started = _fake_threading([busy_thread], [_blocking])

    try:
        with (
            patch.object(thread, "threading", fake),
            patch.object(thread, "THREADING_SHUTDOWN_TIMEOUT", 0.2),
        ):
            thread.deadlock_safe_shutdown()
        # Joined last, for what is left of the deadline, and given up on.
        assert [hook_thread.join_calls for hook_thread in started] == [1]
        assert not hook_done.is_set()
    finally:
        release.set()
        for hook_thread in started:
            hook_thread.join(5)

    assert seen_at_join == [(True, False)]
    assert hook_done.is_set()


def test_deadlock_safe_shutdown_hook_gets_what_is_left() -> None:
    """Test the hook thread is joined last, with what is left of the deadline."""
    clock = _Clock()
    release = threading.Event()

    def _hung(timeout: float) -> None:
        clock.now += timeout

    def _blocking() -> None:
        release.wait(5)

    fake, started = _fake_threading([_thread_mock(join=_hung)], [_blocking])

    try:
        with (
            patch.object(thread, "threading", fake),
            patch.object(thread, "time", SimpleNamespace(monotonic=clock.monotonic)),
        ):
            thread.deadlock_safe_shutdown()
    finally:
        release.set()
        for hook_thread in started:
            hook_thread.join(5)

    # The hung thread used the whole deadline, so nothing is left for the hook.
    assert [hook_thread.join_timeouts[0] for hook_thread in started] == [0.0]


def test_deadlock_safe_shutdown_atexits_thread_not_started(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the threads are still joined when the hook thread cannot start."""
    normal_thread = _thread_mock()
    hook = Mock()
    fake, _ = _fake_threading([normal_thread], [hook])
    fake.Thread = Mock(return_value=Mock(start=Mock(side_effect=RuntimeError("no"))))

    with patch.object(thread, "threading", fake):
        thread.deadlock_safe_shutdown()

    assert "Failed to start threading exit hooks: no" in caplog.text
    assert normal_thread.join.called
    assert not hook.called
    assert not fake.Thread.return_value.join.called


def test_deadlock_safe_shutdown_without_a_hook_list() -> None:
    """Test the threads are still joined when threading has no hook list."""
    normal_thread = _thread_mock()
    fake, started = _fake_threading([normal_thread], [])
    del fake._threading_atexits

    with patch.object(thread, "threading", fake):
        thread.deadlock_safe_shutdown()

    assert normal_thread.join.called
    assert started == []


def test_start_threading_atexits_reads_pythons_hook_list() -> None:
    """Test the hooks come from the threading module's own list."""
    called = threading.Event()
    started: list[threading.Thread] = []
    real_thread = threading.Thread

    def _thread(*args: Any, **kwargs: Any) -> threading.Thread:
        started.append(real_thread(*args, **kwargs))
        return started[-1]

    with (
        patch.object(threading, "_threading_atexits", [called.set]),
        patch.object(threading, "Thread", _thread),
    ):
        thread._start_threading_atexits()
    started[0].join(5)

    assert called.is_set()


def _run_child(code: str) -> str:
    """Run code in a child interpreter and return what it printed.

    The child gets its own process group, which is killed afterwards, so a
    test that fails on a hanging exit leaves no pool worker behind.
    """
    with subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(thread.__file__).parents[2],
        start_new_session=True,
    ) as child:
        try:
            stdout, _ = child.communicate(timeout=30)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)

    assert child.returncode == 0
    return stdout


# The child waits up to 60 s for threads at exit; the test allows 30 s, so a
# wait for the shutdown timeout fails the test.
_EXIT_CHILD = """
import threading
from homeassistant.util import thread

thread.THREADING_SHUTDOWN_TIMEOUT = 60
threading._shutdown = thread.deadlock_safe_shutdown
{body}
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # The idle worker of a pool that is never shut down (#195215).
        pytest.param(
            "import concurrent.futures, time\n"
            "pool = concurrent.futures.ThreadPoolExecutor()\n"
            "pool.submit(time.sleep, 0).result()\n"
            "print('pool used')",
            "pool used\n",
            id="idle_executor",
        ),
        # An idle process pool: without its exit hook the exit never ends.
        pytest.param(
            "import concurrent.futures, os\n"
            "pool = concurrent.futures.ProcessPoolExecutor(max_workers=1)\n"
            "pool.submit(os.getpid).result()\n"
            "print('pool used')",
            "pool used\n",
            id="idle_process_pool",
        ),
        # No thread left to join: a hook that waits a moment still finishes.
        pytest.param(
            "import time\n"
            "threading._register_atexit(lambda: (time.sleep(0.05), print('hook ran')))",
            "hook ran\n",
            id="hook_without_threads",
        ),
    ],
)
def test_deadlock_safe_shutdown_interpreter_exit(body: str, expected: str) -> None:
    """Test a real interpreter exit ends well before the shutdown timeout."""
    assert _run_child(_EXIT_CHILD.format(body=body)) == expected


_BLOCKED_CHILD = """
import concurrent.futures, threading
from homeassistant.util import thread

thread.THREADING_SHUTDOWN_TIMEOUT = 1
threading._shutdown = thread.deadlock_safe_shutdown
never = threading.Event()
concurrent.futures.ThreadPoolExecutor().submit(never.wait)
print("worker blocked")
"""


def test_deadlock_safe_shutdown_interpreter_exit_with_blocked_worker() -> None:
    """Test a real exit is bounded when a worker and the exit hook both block.

    The worker never ends, so the executor's exit hook, which joins it without
    a timeout, never ends either; both must be given up on at the deadline.
    """
    assert _run_child(_BLOCKED_CHILD) == "worker blocked\n"
