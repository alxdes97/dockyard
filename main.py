"""Dockyard entry point: DPI awareness, crash-restore hooks, startup recovery and the Qt event loop."""

from __future__ import annotations

import atexit
import faulthandler
import logging
import signal
import sys
import threading
import time
from typing import Callable, Optional

from core import app_paths
from core import win32_utils as w

log = logging.getLogger("dockyard")

_restorers: list[Callable[[], None]] = []
_restore_lock = threading.Lock()
_mutex_handle = None
_fault_file = None


def restore_everything(reason: str) -> None:
    """Run every registered restorer once per call; never raises."""
    with _restore_lock:
        for restorer in list(_restorers):
            try:
                restorer()
            except Exception:  # noqa: BLE001 - a failed restore must not stop the others
                log.exception("Restoring windows (%s) failed", reason)


def _excepthook(exc_type, exc, tb) -> None:
    """Unhandled exceptions are treated as crashes: give windows back, tell the user, quit."""
    log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
    restore_everything("unhandled exception")
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is not None:
            QMessageBox.critical(
                None, "Dockyard crashed",
                f"Dockyard hit an unexpected error and will close. All windows were given back.\n\n{exc_type.__name__}: {exc}\n\n"
                f"Details: {app_paths.logs_dir() / 'dockyard.log'}",
            )
            app.exit(1)
    except Exception:  # noqa: BLE001
        log.exception("Could not show the crash dialog")


def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
    log.error("Unhandled exception in thread %s", args.thread, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def _console_handler(ctrl_type: int) -> bool:
    """Console closed / Ctrl+C / logoff: restore windows before Windows kills the process."""
    log.info("Console control event %s", ctrl_type)
    restore_everything(f"console event {ctrl_type}")
    if ctrl_type in (0, 1):  # Ctrl+C / Ctrl+Break: quit cleanly through Qt
        try:
            from PySide6.QtCore import QMetaObject, Qt
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                QMetaObject.invokeMethod(app, "quit", Qt.ConnectionType.QueuedConnection)
                return True
        except Exception:  # noqa: BLE001
            log.exception("Could not quit after console event")
    return False


def acquire_single_instance(wait_seconds: float) -> bool:
    """Hold a named mutex so two Dockyards never fight over the same windows."""
    global _mutex_handle
    import pywintypes
    import win32api
    import win32event
    import winerror

    deadline = time.time() + wait_seconds
    while True:
        try:
            handle = win32event.CreateMutex(None, False, "Local\\DockyardSingleInstance")
        except pywintypes.error as exc:
            log.error("CreateMutex failed: %s", exc)
            return True
        if win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS:
            _mutex_handle = handle
            return True
        win32api.CloseHandle(handle)
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def main(argv: Optional[list[str]] = None) -> int:
    """Start Dockyard."""
    global _fault_file
    argv = list(sys.argv if argv is None else argv)
    log_file = app_paths.setup_logging(logging.DEBUG if "--debug" in argv else logging.INFO)
    _fault_file = open(app_paths.logs_dir() / "native-crash.log", "a", encoding="utf-8")  # noqa: SIM115 - kept open
    faulthandler.enable(_fault_file)
    log.info("Dockyard starting (log: %s, elevated: %s)", log_file, w.is_current_process_elevated())

    awareness = w.enable_per_monitor_dpi_awareness()  # before any window exists
    w.allow_mixed_dpi_hosting()
    w.set_app_user_model_id("Dockyard.Dockyard")  # own taskbar group and icon instead of python's
    log.info("DPI awareness: %s", awareness)

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from core.window_manager import WindowManager
    from core.workspace import ConfigStore
    from ui.icons import app_logo
    from ui.main_window import MainWindow
    from ui.theme import apply_dark_theme

    app = QApplication(argv)
    app.setApplicationName(app_paths.APP_NAME)
    apply_dark_theme(app)
    app.setWindowIcon(app_logo())

    force_reattach = "--reattach" in argv
    if not acquire_single_instance(15.0 if force_reattach else 0.0):
        QMessageBox.information(None, app_paths.APP_NAME, "Dockyard is already running.")
        return 0

    config = ConfigStore()
    config.load()
    recovered: list[str] = []
    if config.active_session:
        log.warning("Config contains %d managed window(s) from a session that did not exit cleanly", len(config.active_session))
        recovered, pending = WindowManager.recover_session(config.active_session)
        config.active_session = pending
        config.save()

    window = MainWindow(config, recovered=recovered, force_reattach=force_reattach)
    _restorers.append(window.emergency_restore)
    atexit.register(restore_everything, "atexit")
    app.aboutToQuit.connect(lambda: restore_everything("aboutToQuit"))
    try:
        import win32api

        win32api.SetConsoleCtrlHandler(_console_handler, True)
    except Exception:  # noqa: BLE001 - no console (pythonw)
        log.debug("No console control handler installed")
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    heartbeat = QTimer()  # lets the Python interpreter run signal handlers while Qt's loop is active
    heartbeat.start(250)
    heartbeat.timeout.connect(lambda: None)

    window.show()
    try:
        return app.exec()
    finally:
        restore_everything("event loop exit")
        log.info("Dockyard stopped")


if __name__ == "__main__":
    sys.exit(main())
