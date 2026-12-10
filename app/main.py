"""Точка входа приложения Kiroshi Player."""

from __future__ import annotations

import faulthandler
import logging
import os
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler

# Отключаем фоновое обнаружение устройств Chromium (Cast/mDNS):
# оно вызывает запрос брандмауэра Windows при первом запуске.
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--disable-features=MediaRouter,WebRtcHideLocalIpsWithMdns",
)
# Отключаем Windows UI Automation: при смене трека она может
# заблокировать UI-поток вместе с медиаплеером (зависание окна).
os.environ.setdefault("QT_ACCESSIBILITY", "0")

import PySide6
import shiboken6
from PySide6.QtCore import (  # noqa: I001 - импорт Qt идёт после настройки Chromium-флагов
    Qt,
    QTimer,
    QtMsgType,
    qInstallMessageHandler,
)
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from app import autostart
from app.config import (
    APP_ID,
    APP_NAME,
    APP_VERSION,
    CACHE_DIR,
    RUNTIME_DIR,
    Settings,
    ensure_dirs,
    trim_cover_cache,
    trim_track_cache,
)
from app.covers import CoverLoader
from app.runtime import cleanup_runtime_dirs, current_meipass
from app.service import MusicService
from app.tls import configure_tls_trust
from app.ui.main_window import MainWindow
from app.ui.theme import apply_theme, set_windows_app_id
from app.workers import run_task


def _setup_logging() -> logging.Logger:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("kiroshi")
    logger.setLevel(logging.INFO)
    try:
        handler = RotatingFileHandler(
            CACHE_DIR / "app.log",
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)
    except OSError:
        pass
    return logger


_CRASH_STREAM = None


def _install_faulthandler() -> None:
    """Пишет стек всех потоков при нативном падении (access violation и т.п.)."""
    global _CRASH_STREAM
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        crash_path = CACHE_DIR / "crash.log"
        try:
            if crash_path.exists() and crash_path.stat().st_size > 2_000_000:
                crash_path.replace(CACHE_DIR / "crash.log.1")
        except OSError:
            pass
        _CRASH_STREAM = open(  # noqa: SIM115 - живёт до конца процесса
            crash_path,
            "a",
            encoding="utf-8",
            buffering=1,
        )
        _CRASH_STREAM.write(
            f"\n===== запуск {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n"
        )
        _CRASH_STREAM.flush()
        faulthandler.enable(file=_CRASH_STREAM, all_threads=True)
    except OSError:
        _CRASH_STREAM = None


def _install_qt_logging(logger: logging.Logger) -> None:
    """Пишет предупреждения Qt/Chromium в лог приложения (с защитой от спама)."""

    state = {"message": "", "at": 0.0}

    def handler(mode, context, message) -> None:  # noqa: ANN001
        if mode not in (
            QtMsgType.QtWarningMsg,
            QtMsgType.QtCriticalMsg,
            QtMsgType.QtFatalMsg,
        ):
            return
        now = time.monotonic()
        if message == state["message"] and now - state["at"] < 1.0:
            return
        state["message"] = message
        state["at"] = now
        logger.warning("Qt: %s", message)

    qInstallMessageHandler(handler)


def _dist_version(name: str) -> str:
    try:
        from importlib import metadata

        return metadata.version(name)
    except Exception:  # noqa: BLE001
        return "?"


def _environment_text() -> str:
    pyside = str(getattr(PySide6, "__version__", "") or "?")
    shiboken = str(getattr(shiboken6, "__version__", "") or "?")
    meipass = current_meipass()
    parts = [
        f"Python {sys.version.split()[0]}",
        f"PySide6 {pyside}",
        f"shiboken6 {shiboken}",
    ]
    for name in ("PySide6-Essentials", "PySide6-Addons", "PyInstaller"):
        value = _dist_version(name)
        if value != "?":
            parts.append(f"{name} {value}")
    parts.append(f"frozen={bool(getattr(sys, 'frozen', False))}")
    parts.append(f"MEIPASS={meipass or '-'}")
    return "; ".join(parts)


def _log_environment(logger: logging.Logger) -> None:
    text = _environment_text()
    logger.info("окружение: %s", text)
    if _CRASH_STREAM is not None:
        try:
            _CRASH_STREAM.write(f"окружение: {text}\n")
            _CRASH_STREAM.flush()
        except (OSError, ValueError):
            pass
    pyside = str(getattr(PySide6, "__version__", "") or "")
    shiboken = str(getattr(shiboken6, "__version__", "") or "")
    if pyside and shiboken and pyside != shiboken:
        logger.error(
            "PySide6 %s и shiboken6 %s не совпадают: возможен "
            "access violation в shiboken6.abi3.dll",
            pyside,
            shiboken,
        )
    logger.info(
        "библиотеки: PySide6=%s shiboken6=%s",
        getattr(PySide6, "__file__", "?"),
        getattr(shiboken6, "__file__", "?"),
    )


def _install_excepthook(logger: logging.Logger, app: QApplication) -> None:
    def hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.error("Необработанная ошибка:\n%s", text)
        if _CRASH_STREAM is not None:
            try:
                _CRASH_STREAM.write("Необработанная ошибка:\n")
                _CRASH_STREAM.write(text)
                _CRASH_STREAM.write("\n")
                _CRASH_STREAM.flush()
            except (OSError, ValueError):
                pass
        try:
            QMessageBox.critical(
                None,
                "Kiroshi Player — ошибка",
                "Что-то пошло не так.\n\n"
                f"{exc_type.__name__}: {exc_value}\n\n"
                f"Подробности: {CACHE_DIR / 'app.log'}",
            )
        except Exception:
            pass

    sys.excepthook = hook


def main() -> int:
    set_windows_app_id()
    _install_faulthandler()
    logger = _setup_logging()
    configure_tls_trust()
    removed = cleanup_runtime_dirs(RUNTIME_DIR)
    if removed:
        logger.info(
            "runtime: удалено старых распаковок PyInstaller: %s", removed
        )
    _log_environment(logger)
    settings = Settings()
    os.environ.pop("QT_SCALE_FACTOR", None)
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_ID)
    app.setApplicationVersion(APP_VERSION)
    app.setQuitOnLastWindowClosed(True)

    _install_qt_logging(logger)
    _install_excepthook(logger, app)

    ensure_dirs()
    try:
        settings.download_target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    apply_theme(app, settings.theme)
    autostart.sync(settings.autostart)
    loader = CoverLoader()
    service = MusicService()
    window = MainWindow(service, settings, loader)
    # Офлайн-старт с сохранённым входом: не показываем промежуточные
    # состояния (заглушку орбиты, «Проводник», загрузку), только итог.
    defer_startup = bool(
        settings.token
        and settings.offline_mode
        and "--login" not in sys.argv
    )
    if defer_startup:
        window.defer_startup_show(minimized="--minimized" in sys.argv)
    else:
        window.show()
    if "--minimized" in sys.argv and settings.token:
        QTimer.singleShot(0, window.hide)
    if "--login" in sys.argv:
        QTimer.singleShot(600, window._begin_login)

    run_task(trim_track_cache)
    run_task(trim_cover_cache)
    logger.info(
        "аудиодвижок: %s",
        "BASS" if type(window.player).__name__ == "BassPlayer" else "Qt",
    )
    logger.info("Kiroshi Player %s запущен", APP_VERSION)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
