"""Run slots: at most `size` runs at once, one daemon thread each."""

import logging
import threading

from slcloud.errors import BadTransition

_log = logging.getLogger(__name__)


class Pool:
    def __init__(self, size: int):
        self.size = size
        self._cv = threading.Condition()
        # One key per run, not per task id: a task claimed again while its last thread is still
        # ending must hold its own slot.
        self._running: set[object] = set()

    def __len__(self) -> int:
        with self._cv:
            return len(self._running)

    def wait_free(self, timeout: float) -> bool:
        """Wait for a free slot; False if none frees within `timeout` seconds."""
        with self._cv:
            return self._cv.wait_for(lambda: len(self._running) < self.size, timeout)

    def run(self, task, fn) -> None:
        """Call fn(task) on its own thread; the caller has waited for a free slot."""
        key = object()
        with self._cv:
            self._running.add(key)
        try:
            threading.Thread(target=self._work, args=(key, task, fn), name=f"run-{task.id}", daemon=True).start()
        except BaseException:
            self._free(key)
            raise

    def _work(self, key, task, fn) -> None:
        try:
            fn(task)
        except BadTransition:
            pass  # expected after a stop: the run was already failed under the worker
        except Exception:  # noqa: BLE001 - one run's error must not end the service
            _log.exception("run %s failed", task.id)
        finally:
            self._free(key)

    def _free(self, key) -> None:
        with self._cv:
            self._running.discard(key)
            self._cv.notify_all()

    def drain(self, timeout: float) -> bool:
        """Wait for every run to end; False if some still run after `timeout` seconds."""
        with self._cv:
            return self._cv.wait_for(lambda: not self._running, timeout)
