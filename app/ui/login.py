"""Вход через браузер по умолчанию (OAuth Device Flow)."""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.service import MusicService
from app.ui.widgets import text_button
from app.workers import run_task

logger = logging.getLogger("kiroshi.login")


class WebLoginPage(QWidget):
    """Показывает код и ждёт подтверждения в системном браузере."""

    loggedIn = Signal(str, dict)
    cancelRequested = Signal()

    def __init__(
        self, service: MusicService, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("webLoginPage")
        self._service = service
        self._busy = False
        self._token: str | None = None
        self._auth_token = ""
        self.profile: dict | None = None
        self._device_code = ""
        self._user_code = ""
        self._verification_url = "https://ya.ru/device"
        self._deadline = 0.0
        self._reset_token = 0
        self._poll_busy = False

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 16)
        outer.addStretch(2)

        card = QFrame(self)
        card.setObjectName("authCard")
        card.setFixedWidth(480)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(36, 30, 36, 28)
        card_layout.setSpacing(0)

        title = QLabel("Вход", card)
        title.setObjectName("authTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(title)
        card_layout.addSpacing(8)

        hint = QLabel(
            "Откройте страницу входа в браузере и введите код:",
            card,
        )
        hint.setObjectName("authHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        card_layout.addWidget(hint)
        card_layout.addSpacing(10)

        self.code_label = QLabel("—", card)
        self.code_label.setObjectName("deviceCode")
        self.code_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        card_layout.addWidget(self.code_label)
        card_layout.addSpacing(8)

        copy_row = QHBoxLayout()
        copy_row.addStretch(1)
        self.copy_button = text_button("Скопировать код", "linkButton")
        self.copy_button.clicked.connect(self._copy_code)
        copy_row.addWidget(self.copy_button)
        copy_row.addStretch(1)
        card_layout.addLayout(copy_row)
        card_layout.addSpacing(8)

        self.open_button = QPushButton("Открыть страницу", card)
        self.open_button.setObjectName("primaryButton")
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.open_button.setMinimumHeight(44)
        self.open_button.clicked.connect(self._open_browser)
        card_layout.addWidget(
            self.open_button, 0, Qt.AlignmentFlag.AlignHCenter
        )
        card_layout.addSpacing(10)

        self.status_label = QLabel("Получаем код…", card)
        self.status_label.setObjectName("authHint")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        card_layout.addWidget(self.status_label)

        self.error_label = QLabel("", card)
        self.error_label.setObjectName("authError")
        self.error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        card_layout.addWidget(self.error_label)
        card_layout.addSpacing(6)

        retry_row = QHBoxLayout()
        retry_row.addStretch(1)
        self.retry_button = text_button("Получить новый код", "ghostButton")
        self.retry_button.clicked.connect(self.reset)
        self.retry_button.hide()
        retry_row.addWidget(self.retry_button)
        self.back_button = text_button("Назад", "ghostButton")
        self.back_button.clicked.connect(self.cancelRequested.emit)
        retry_row.addWidget(self.back_button)
        retry_row.addStretch(1)
        card_layout.addLayout(retry_row)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(3)

        self.set_buttons_enabled(False)

    @property
    def token(self) -> str | None:
        return self._token

    def _clear_state(self) -> int:
        self._poll_timer.stop()
        self._poll_busy = False
        self._busy = False
        self._token = None
        self._auth_token = ""
        self.profile = None
        self._device_code = ""
        self._user_code = ""
        self._verification_url = "https://ya.ru/device"
        self._deadline = 0.0
        self._reset_token += 1
        self.code_label.setText("—")
        self.error_label.hide()
        self.retry_button.hide()
        self.status_label.setText("Получаем код…")
        self.set_buttons_enabled(False)
        return self._reset_token

    def stop(self) -> None:
        """Останавливает вход без запроса нового кода (уход с экрана)."""
        self._clear_state()

    def reset(self) -> None:
        token = self._clear_state()
        run_task(
            self._service.request_device_code,
            on_done=lambda result: self._on_device_code(result, token),
            on_error=lambda message: self._on_device_error(message, token),
        )

    def _on_device_code(self, result, token: int) -> None:
        if token != self._reset_token:
            return
        self._device_code = str(result.get("device_code") or "")
        self._user_code = str(result.get("user_code") or "")
        self._verification_url = str(
            result.get("verification_url") or "https://ya.ru/device"
        )
        expires = max(30, int(result.get("expires_in") or 300))
        interval = max(2, int(result.get("interval") or 5))
        self.code_label.setText(self._user_code)
        self.set_buttons_enabled(True)
        self.status_label.setText(
            "Скопируйте код и откройте страницу входа."
        )
        self._deadline = time.monotonic() + expires
        self._poll_timer.start(interval * 1000)
        logger.info("device auth: код %s выдан", self._user_code)

    def _on_device_error(self, message: str, token: int) -> None:
        if token != self._reset_token:
            return
        self._show_error(message)

    def _open_browser(self) -> None:
        if not self._verification_url:
            return
        QDesktopServices.openUrl(QUrl(self._verification_url))
        if self._user_code:
            self.status_label.setText(
                "Ожидаем подтверждение в браузере…"
            )

    def _copy_code(self) -> None:
        if self._user_code:
            QApplication.clipboard().setText(self._user_code)
            self.status_label.setText("Код скопирован")

    def _poll(self) -> None:
        if (
            self._busy
            or self._poll_busy
            or self._token is not None
            or not self._device_code
        ):
            return
        if time.monotonic() >= self._deadline:
            self._poll_timer.stop()
            self._show_error("Код истёк. Получите новый.")
            return
        self._poll_busy = True
        token = self._reset_token
        run_task(
            self._service.poll_device_token,
            self._device_code,
            on_done=lambda result: self._on_polled(result, token),
            on_error=lambda message: self._on_poll_error(message, token),
        )

    def _on_polled(self, result, token: int) -> None:
        if token != self._reset_token:
            return
        self._poll_busy = False
        if self._token is not None:
            return
        if not result:
            self.status_label.setText(
                "Ожидаем подтверждение в браузере…"
            )
            return
        self._poll_timer.stop()
        self._busy = True
        self._auth_token = str(result)
        self.status_label.setText("Входим…")
        run_task(
            self._service.restore,
            self._auth_token,
            on_done=lambda profile, t=token: self._on_profile(
                profile, t
            ),
            on_error=lambda message, t=token: self._on_login_error(
                message, t
            ),
        )

    def _on_poll_error(self, message: str, token: int) -> None:
        if token != self._reset_token:
            return
        self._poll_busy = False
        self._poll_timer.stop()
        self._show_error(message)

    def _on_profile(self, profile: dict, token: int) -> None:
        if token != self._reset_token:
            return
        self._busy = False
        self._token = self._auth_token
        self.profile = profile
        if not self._token:
            self._show_error("Не удалось получить токен.")
            return
        logger.info("Вход выполнен")
        self.loggedIn.emit(self._token, profile)

    def _on_login_error(self, message: str, token: int) -> None:
        if token != self._reset_token:
            return
        self._busy = False
        self._show_error(f"Не удалось войти: {message}")

    def _show_error(self, message: str) -> None:
        self.status_label.setText("")
        self.error_label.setText(message)
        self.error_label.show()
        self.retry_button.show()
        self.set_buttons_enabled(False)

    def set_buttons_enabled(self, enabled: bool) -> None:
        self.open_button.setEnabled(enabled)
        self.copy_button.setEnabled(enabled)
