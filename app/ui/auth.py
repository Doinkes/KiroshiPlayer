"""Экран входа в приложение."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config import APP_NAME, APP_VERSION
from app.icon import build_pixmap


class AuthPage(QWidget):
    loginRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("authPage")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 16)
        outer.addStretch(2)

        card = QFrame(self)
        card.setObjectName("authCard")
        card.setFixedWidth(440)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(36, 34, 36, 32)
        card_layout.setSpacing(0)

        logo = QLabel(card)
        logo.setObjectName("authLogo")
        logo.setFixedSize(64, 64)
        logo.setPixmap(build_pixmap(64))
        logo.setScaledContents(True)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo_row = QHBoxLayout()
        logo_row.addStretch(1)
        logo_row.addWidget(logo)
        logo_row.addStretch(1)
        card_layout.addLayout(logo_row)
        card_layout.addSpacing(18)

        title = QLabel(APP_NAME, card)
        title.setObjectName("authTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(title)
        card_layout.addSpacing(26)

        self.login_button = QPushButton("Воткнуться", card)
        self.login_button.setObjectName("primaryButton")
        self.login_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.login_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.login_button.setMinimumHeight(48)
        self.login_button.clicked.connect(self.loginRequested)
        card_layout.addWidget(self.login_button)
        card_layout.addSpacing(14)

        self.error_label = QLabel("", card)
        self.error_label.setObjectName("authError")
        self.error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        card_layout.addWidget(self.error_label)
        card_layout.addSpacing(6)

        hint = QLabel(
            "Приложение покажет одноразовый код. Введите его на странице "
            "входа в браузере — пароль приложению не передаётся.",
            card,
        )
        hint.setObjectName("authHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        card_layout.addWidget(hint)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(3)

        footer = QLabel(f"MIT · v{APP_VERSION}", self)
        footer.setObjectName("authFooter")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(footer)

    def set_busy(self, busy: bool) -> None:
        self.login_button.setEnabled(not busy)
        self.login_button.setText(
            "Подключаемся…" if busy else "Воткнуться"
        )

    def set_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))
