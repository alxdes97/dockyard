"""Run slow Win32 work (enumeration, icon extraction) off the UI thread."""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot

log = logging.getLogger(__name__)

_pending: set["_Emitter"] = set()


class _Emitter(QObject):
    """Lives in the UI thread; results are delivered to it through queued signals."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, on_done: Callable[[Any], None], on_error: Optional[Callable[[str], None]]) -> None:
        super().__init__()
        self._on_done = on_done
        self._on_error = on_error
        self.finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self.failed.connect(self._deliver_error, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _deliver(self, result: Any) -> None:
        _pending.discard(self)
        self._on_done(result)

    @Slot(str)
    def _deliver_error(self, message: str) -> None:
        _pending.discard(self)
        if self._on_error is not None:
            self._on_error(message)


class _Task(QRunnable):
    """Calls the function in a pool thread."""

    def __init__(self, func: Callable[[], Any], emitter: _Emitter) -> None:
        super().__init__()
        self._func = func
        self._emitter = emitter

    def run(self) -> None:
        try:
            result = self._func()
        except Exception as exc:  # noqa: BLE001 - reported to the UI thread
            log.exception("Background task failed")
            self._emitter.failed.emit(str(exc))
        else:
            self._emitter.finished.emit(result)


def run_async(
    func: Callable[[], Any], on_done: Callable[[Any], None], on_error: Optional[Callable[[str], None]] = None
) -> None:
    """Run ``func`` in the global thread pool and call ``on_done(result)`` on the UI thread."""
    emitter = _Emitter(on_done, on_error)
    _pending.add(emitter)
    QThreadPool.globalInstance().start(_Task(func, emitter))
