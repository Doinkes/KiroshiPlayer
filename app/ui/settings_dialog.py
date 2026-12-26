"""Окно настроек приложения."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import (
    QEventLoop,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import autostart
from app.bookmarks import (
    empty_bookmarks,
    empty_string_bookmarks,
    merge_bookmarks,
    merge_string_bookmarks,
    normalize_bookmarks,
    normalize_string_bookmarks,
    unique_bookmarks_count,
)
from app.config import (
    APP_AUTHOR,
    APP_NAME,
    APP_VERSION,
    DEFAULT_DOWNLOAD_DIR,
    Settings,
    ensure_dirs,
)
from app.downloads import (
    DEFAULT_TEMPLATE,
    MODE_ALBUM,
    MODE_CUSTOM,
    MODE_FLAT,
    PLACEHOLDER_HINTS,
    relative_preview,
)
from app.ui.widgets import AvatarButton, confirm_action


def _scroll_qss() -> str:
    """Скруглённый вертикальный скроллер (Qt игнорирует радиус,
    если ручка уже радиуса, поэтому поля только сверху/снизу)."""
    from app.ui.theme import is_light

    if is_light():
        handle, hover = "#C6C6C6", "#B2B2B2"
    else:
        handle, hover = "#3C3C3C", "#4C4C4C"
    return f"""
        QScrollBar:vertical {{
            background: transparent;
            width: 10px;
            margin: 4px 0;
            border: none;
        }}
        QScrollBar::handle:vertical {{
            background: {handle};
            border-radius: 5px;
            min-height: 28px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {hover};
        }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical {{
            height: 0;
            width: 0;
        }}
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{
            background: transparent;
        }}
    """


def _format_size(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}".replace(".", ",")
        value /= 1024
    return "0 Б"


def _path_size(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        if not path.is_dir():
            return 0
    except OSError:
        return 0
    total = 0
    for root, _dirs, files in os.walk(path, onerror=lambda _error: None):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def _cache_paths() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    from app.config import COVER_CACHE_DIR, TRACK_CACHE_DIR
    from app.disk_music import DISK_COVER_DIR, DISK_LIBRARY_CACHE
    from app.service import OFFLINE_COVER_DIR

    # runtime и логи не трогаем: в runtime может лежать распаковка
    # текущего процесса, а логи нужны для диагностики.
    dirs = (
        COVER_CACHE_DIR,
        TRACK_CACHE_DIR,
        OFFLINE_COVER_DIR,
        DISK_COVER_DIR,
    )
    files = (
        DISK_LIBRARY_CACHE,
        DISK_LIBRARY_CACHE.with_suffix(".json.tmp"),
    )
    return dirs, files


def _cache_size() -> int:
    dirs, files = _cache_paths()
    return sum(_path_size(path) for path in (*dirs, *files))


def _clear_cache_files() -> tuple[int, int]:
    """Удаляет кэш обложек, треков и библиотеки. Возвращает (освобождено, ошибки)."""
    freed = _cache_size()
    errors = 0
    dirs, files = _cache_paths()
    for path in dirs:
        try:
            for entry in path.iterdir():
                try:
                    if entry.is_dir():
                        shutil.rmtree(entry)
                    else:
                        entry.unlink(missing_ok=True)
                except OSError:
                    errors += 1
        except OSError:
            if path.exists():
                errors += 1
    for path in files:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            errors += 1
    try:
        ensure_dirs()
    except OSError:
        pass
    return freed, errors


def cache_size() -> int:
    """Размер пользовательского кэша (обложки, треки, библиотека)."""
    return _cache_size()


def clear_caches() -> tuple[int, int]:
    """Очищает пользовательский кэш. Возвращает (освобождено, ошибки)."""
    return _clear_cache_files()


def format_size(size: int) -> str:
    return _format_size(size)


class _ThemeBusyOverlay(QWidget):
    """Накладка «применяем тему»: показывает прогресс и блокирует клики."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._angle = 90
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._advance)
        self.setCursor(Qt.CursorShape.WaitCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()

    def start(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.raise_()
        self.show()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def _advance(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        from app.ui.theme import is_light

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        painter.fillRect(
            self.rect(),
            QColor(247, 247, 250, 228)
            if light
            else QColor(8, 8, 12, 216),
        )
        center_x = self.width() / 2
        center_y = self.height() / 2
        ring = QRectF(center_x - 19, center_y - 56, 38, 38)
        track_pen = QPen(
            QColor(0, 0, 0, 30) if light else QColor(255, 255, 255, 30),
            3.2,
        )
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(ring)
        accent_pen = QPen(
            QColor("#B57E00") if light else QColor("#FFDB4D"), 3.2
        )
        accent_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(accent_pen)
        painter.drawArc(ring, self._angle * 16, 110 * 16)

        font = QFont("Segoe UI")
        font.setPixelSize(15)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#17171C") if light else QColor("#F2F2F5"))
        painter.drawText(
            QRectF(0, center_y + 2, self.width(), 24),
            Qt.AlignmentFlag.AlignHCenter,
            "Применяем тему…",
        )
        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor("#5A5A64") if light else QColor("#9A9AA4"))
        painter.drawText(
            QRectF(0, center_y + 28, self.width(), 20),
            Qt.AlignmentFlag.AlignHCenter,
            "Пожалуйста, подождите",
        )
        painter.end()


class SettingsDialog(QDialog):
    """Настройки приложения: основные, загрузки, системные, данные."""

    RESULT_RESET_SETTINGS = 101
    RESULT_DELETE_LOGIN = 102
    RESULT_DELETE_PERSONAL = 103
    RESULT_DELETE_ALL = 104
    RESULT_LOGIN = 105
    RESULT_CLEAR_CACHE = 106

    audioDeviceApplied = Signal(str)
    tempoEngineApplied = Signal(str)
    themeChanged = Signal(str)

    def __init__(
        self,
        settings: Settings,
        parent: QWidget | None = None,
        profile: dict | None = None,
        avatar: QPixmap | None = None,
        account_available: bool | None = None,
        downloaded_paths: Callable[[], dict[int, Path]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._downloaded_paths = downloaded_paths
        self._profile = dict(profile or {})
        self._avatar_pixmap = avatar
        self._logged_in = (
            bool(settings.token)
            if account_available is None
            else bool(account_available)
        )
        self._download_dir = Path(settings.download_target)
        self._pinned_waves: list[dict] = list(settings.pinned_waves)
        self._bookmarks = settings.bookmarks
        self._disk_bookmarks = settings.disk_bookmarks
        self.setObjectName("settingsDialog")
        self.setWindowTitle("Настройки")
        self.setModal(True)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(720, 540)
        self.resize(940, 760)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = QLabel("Настройки", self)
        title.setObjectName("dialogTitle")
        root.addWidget(title)

        tab_row = QHBoxLayout()
        tab_row.setSpacing(6)
        self.tab_buttons: list[QPushButton] = []
        self._tab_keys: list[str] = []
        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)

        self.pages = QStackedWidget(self)
        self.pages.setObjectName("settingsPages")
        for key, name, builder in (
            ("general", "Основные", self._build_general),
            ("downloads", "Загрузки", self._build_downloads),
            ("system", "Системные", self._build_system),
            ("data", "Данные", self._build_data),
            ("about", "О программе", self._build_about),
        ):
            widget = builder()
            if key == "downloads" and not self._logged_in:
                # Без аккаунта раздел загрузок не показывается вообще.
                self._downloads_page = widget
                widget.hide()
                continue
            index = len(self._tab_keys)
            button = QPushButton(name, self)
            button.setObjectName("settingsTab")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoExclusive(False)
            button.clicked.connect(
                lambda _checked=False, value=index: self.select_tab(value)
            )
            tab_row.addWidget(button)
            self.tab_buttons.append(button)
            self._tab_keys.append(key)
            self.pages.addWidget(widget)
        tab_row.addStretch(1)
        root.addLayout(tab_row)

        root.addWidget(self.pages, 1)

        self.select_tab(0)
        self._load()

    # ------------------------------------------------------------ построение

    def select_tab(self, index: int) -> None:
        if not self.tab_buttons:
            return
        index = max(0, min(len(self.tab_buttons) - 1, int(index)))
        for position, button in enumerate(self.tab_buttons):
            button.setChecked(position == index)
        self.pages.setCurrentIndex(index)
        if self._tab_keys[index] == "data" and hasattr(
            self, "cache_size_label"
        ):
            self._refresh_data_stats()

    def _page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea(self)
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        scroll.setStyleSheet(_scroll_qss())
        content = QWidget(scroll)
        content.setObjectName("settingsScrollContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 12, 10, 12)
        layout.setSpacing(12)
        scroll.setWidget(content)
        return scroll, layout

    @staticmethod
    def _group(title: str, hint: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("settingsGroup")
        frame.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        caption = QLabel(title, frame)
        caption.setObjectName("groupTitle")
        layout.addWidget(caption)
        if hint:
            text = QLabel(hint, frame)
            text.setObjectName("groupHint")
            text.setWordWrap(True)
            layout.addWidget(text)
        return frame, layout

    @staticmethod
    def _hint(text: str, parent: QWidget, indent: int = 0) -> QLabel:
        label = QLabel(text, parent)
        label.setObjectName("fieldHint")
        label.setWordWrap(True)
        if indent:
            label.setContentsMargins(indent, 0, 0, 0)
        return label

    @staticmethod
    def _check(text: str, parent: QWidget) -> QCheckBox:
        box = QCheckBox(text, parent)
        box.setObjectName("settingsCheck")
        box.setCursor(Qt.CursorShape.PointingHandCursor)
        return box

    def _build_general(self) -> QWidget:
        scroll, layout = self._page()
        content = scroll.widget()

        start_group, start_layout = self._group(
            "Основные",
            "Запуск Kiroshi Player вместе с Windows.",
        )
        self.autostart_check = self._check(
            "Запускать Kiroshi Player при входе в Windows", content
        )
        if not autostart.supported():
            self.autostart_check.setEnabled(False)
        start_layout.addWidget(self.autostart_check)
        start_layout.addWidget(
            self._hint(
                "Приложение будет стартовать свёрнутым в трей."
                if autostart.supported()
                else "Доступно только в Windows.",
                content,
                indent=26,
            )
        )
        layout.addWidget(start_group)

        play_group, play_layout = self._group(
            "Воспроизведение",
            "Поведение плеера при запуске и переключении вкладок.",
        )
        self.autoplay_check = self._check(
            "Начинать воспроизведение при запуске приложения", content
        )
        play_layout.addWidget(self.autoplay_check)
        play_layout.addWidget(
            self._hint(
                "Если трек сохранён — он продолжит играть с того же места.",
                content,
                indent=26,
            )
        )

        self.remember_check = self._check(
            "Запоминать трек и позицию при перезапуске", content
        )
        play_layout.addWidget(self.remember_check)
        play_layout.addWidget(
            self._hint(
                "При выключении настройки сохранённая позиция стирается.",
                content,
                indent=26,
            )
        )

        layout.addWidget(play_group)

        theme_group, theme_layout = self._group(
            "Оформление",
            "Выберите тему интерфейса приложения.",
        )
        self.dark_theme_radio = QRadioButton("Тёмная", content)
        self.light_theme_radio = QRadioButton("Светлая", content)
        for radio in (self.dark_theme_radio, self.light_theme_radio):
            radio.setObjectName("settingsRadio")
            radio.setCursor(Qt.CursorShape.PointingHandCursor)
            radio.toggled.connect(self._on_theme_toggled)
            theme_layout.addWidget(radio)
        theme_layout.addSpacing(6)
        self.animated_ambient_check = self._check(
            "Анимированный эмбиент обложки", content
        )
        theme_layout.addWidget(self.animated_ambient_check)
        theme_layout.addWidget(
            self._hint(
                "Цветные пятна под обложкой в «Орбите» медленно плавают "
                "и меняют оттенок. Немного повышает нагрузку на CPU.",
                content,
                indent=26,
            )
        )
        theme_layout.addSpacing(6)
        self.high_refresh_check = self._check(
            "Использовать всю доступную частоту монитора для анимаций",
            content,
        )
        theme_layout.addWidget(self.high_refresh_check)
        theme_layout.addWidget(
            self._hint(
                "Вращение дисков, прокрутка и плавные переходы обновляются "
                "с частотой экрана (например, 240 Гц вместо ~60 Гц). "
                "Заметно плавнее, но расходует больше CPU.",
                content,
                indent=26,
            )
        )
        layout.addWidget(theme_group)
        layout.addStretch(1)
        return scroll

    def _build_downloads(self) -> QWidget:
        scroll, layout = self._page()
        content = scroll.widget()

        if self._logged_in:
            auto_group, auto_layout = self._group(
                "Автобиблиотека"
            )
            self.download_likes_on_start_check = self._check(
                "Скачивать треки из «Звёзд» при запуске", content
            )
            auto_layout.addWidget(self.download_likes_on_start_check)
            auto_layout.addWidget(
                self._hint(
                    "Докачивает ещё не скачанные треки из «Звёзд» "
                    "автоматически при запуске приложения.",
                    content,
                    indent=26,
                )
            )
            self.delete_unliked_check = self._check(
                "Удалять треки с диска, если с них был снят лайк",
                content,
            )
            auto_layout.addWidget(self.delete_unliked_check)
            auto_layout.addWidget(
                self._hint(
                    "Удаляет файлы сразу после снятия лайка и дополнительно "
                    "проверяет такие треки при запуске приложения.",
                    content,
                    indent=26,
                )
            )
            layout.addWidget(auto_group)

        folder_group, folder_layout = self._group(
            "Папка загрузок",
            "Куда складывать скачанные треки. Путь можно изменить прямо "
            "в строке; папка создаётся автоматически.",
        )
        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self.path_edit = QLineEdit(content)
        self.path_edit.setObjectName("pathField")
        self.path_edit.setPlaceholderText(str(DEFAULT_DOWNLOAD_DIR))
        self.path_edit.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.path_edit.setMinimumWidth(0)
        self.path_edit.setClearButtonEnabled(True)
        self.path_edit.editingFinished.connect(self._apply_path_edit)
        path_row.addWidget(self.path_edit, 1)
        self.browse_button = QPushButton("Сменить…", content)
        self.browse_button.setObjectName("ghostButton")
        self.browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_button.clicked.connect(self._browse_folder)
        path_row.addWidget(self.browse_button)
        self.open_button = QPushButton("Открыть", content)
        self.open_button.setObjectName("ghostButton")
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.clicked.connect(self._open_folder)
        path_row.addWidget(self.open_button)
        folder_layout.addLayout(path_row)
        self.target_hint = self._hint("", content)
        folder_layout.addWidget(self.target_hint)
        layout.addWidget(folder_group)

        layout_group, layout_layout = self._group(
            "Структура папок",
            "Как раскладывать файлы внутри папки загрузок.",
        )
        self.radio_flat = self._radio(
            "«Звёзды» в корень, альбомы в папки",
            "Отдельные треки — в корне, у альбома своя папка. Файлы обложек "
            "не создаются.",
            content,
        )
        self.radio_album = self._radio(
            "Исполнитель / Год - Альбом / 01. Трек",
            "Пример: «Исполнитель / 2026 - Название альбома / 01. Название "
            "трека». cover.jpg — в папку альбома, artist.jpg — в папку "
            "исполнителя.",
            content,
        )
        self.radio_custom = self._radio(
            "Свой шаблон",
            "Подстановки: {artist}, {year}, {album}, {num}, {title}. "
            "Разделитель папок — «/».",
            content,
        )
        for radio in (
            self.radio_flat,
            self.radio_album,
            self.radio_custom,
        ):
            layout_layout.addWidget(radio)
            hint = getattr(radio, "_hint_label", None)
            if hint is not None:
                layout_layout.addWidget(hint)

        self.template_edit = QLineEdit(content)
        self.template_edit.setObjectName("templateField")
        self.template_edit.setPlaceholderText(DEFAULT_TEMPLATE)
        self.template_edit.textChanged.connect(self._update_preview)
        layout_layout.addWidget(self.template_edit)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        for key, description in PLACEHOLDER_HINTS.items():
            chip = QPushButton("{" + key + "}", content)
            chip.setObjectName("chipButton")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(description)
            chip.clicked.connect(
                lambda _checked=False, name=key: self._insert_placeholder(name)
            )
            chips.addWidget(chip)
        chips.addStretch(1)
        layout_layout.addLayout(chips)

        self.preview_label = QLabel("", content)
        self.preview_label.setObjectName("previewPath")
        self.preview_label.setWordWrap(True)
        self.preview_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout_layout.addWidget(self.preview_label)

        self.covers_check = self._check(
            "Сохранять cover.jpg и artist.jpg в папки", content
        )
        layout_layout.addWidget(self.covers_check)
        layout_layout.addWidget(
            self._hint(
                "Обложка также встраивается в теги MP3 независимо от "
                "этой настройки.",
                content,
                indent=26,
            )
        )
        layout.addWidget(layout_group)
        layout.addStretch(1)

        for radio in (
            self.radio_flat,
            self.radio_album,
            self.radio_custom,
        ):
            radio.toggled.connect(self._sync_download_controls)
        return scroll

    def _style_device_scroll(self) -> None:
        self.device_list.setStyleSheet(_scroll_qss())

    def _radio(
        self, title: str, hint: str, parent: QWidget
    ) -> QRadioButton:
        radio = QRadioButton(title, parent)
        radio.setObjectName("settingsRadio")
        radio.setCursor(Qt.CursorShape.PointingHandCursor)
        label = self._hint(hint, parent, indent=24)
        radio._hint_label = label  # type: ignore[attr-defined]
        return radio

    def _build_system(self) -> QWidget:
        scroll, layout = self._page()
        content = scroll.widget()

        group, group_layout = self._group(
            "Устройство воспроизведения",
            "Выберите API, затем устройство в списке. «Применить» "
            "переключает звук сразу, не закрывая окно — удобно сравнивать "
            "драйверы. ASIO и WASAPI Exclusive занимают устройство "
            "эксклюзивно.",
        )
        group.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        api_row = QHBoxLayout()
        api_row.setSpacing(6)
        self.api_buttons: dict[str, QPushButton] = {}
        self._api_group = QButtonGroup(self)
        self._api_group.setExclusive(True)
        for name in ("WASAPI", "WASAPI Exclusive", "DirectSound", "ASIO"):
            button = QPushButton(name, content)
            button.setObjectName("apiTab")
            button.setCheckable(True)
            button.setAutoExclusive(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(
                lambda _checked=False, value=name: self._select_api(value)
            )
            api_row.addWidget(button)
            self.api_buttons[name] = button
        api_row.addStretch(1)
        refresh = QPushButton("Обновить список", content)
        refresh.setObjectName("ghostButton")
        refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh.clicked.connect(self._reload_devices)
        api_row.addWidget(refresh)
        group_layout.addLayout(api_row)

        self.device_list = QListWidget(content)
        self.device_list.setObjectName("deviceList")
        self.device_list.setMinimumHeight(150)
        self.device_list.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.device_list.setSelectionMode(
            QListWidget.SelectionMode.SingleSelection
        )
        self._style_device_scroll()
        group_layout.addWidget(self.device_list, 1)
        self.show_disabled_check = self._check(
            "Показывать отключённые устройства", content
        )
        self.show_disabled_check.toggled.connect(
            lambda _checked=False: self._select_api(self._api)
        )
        group_layout.addWidget(self.show_disabled_check)
        group_layout.addWidget(
            self._hint(
                "Звук выводится через BASS: WASAPI — общий режим Windows, "
                "WASAPI Exclusive — эксклюзивный вывод без микшера "
                "(другие приложения могут остаться без звука), "
                "DirectSound — старый DirectX, ASIO — драйверы "
                "профессиональных карт.",
                content,
            )
        )
        layout.addWidget(group, 1)

        engine_group, engine_layout = self._group(
            "Движок изменения скорости",
            "Используется только при скорости ниже или выше 1×. "
            "На 1× всегда работает BASS без обработки темпа.",
        )
        self.engine_checks: dict[str, QCheckBox] = {}
        self._engine_group = QButtonGroup(self)
        self._engine_group.setExclusive(True)
        for key, label in (
            ("auto", "Авто (рекомендуется)"),
            ("qt", "Qt / Signalsmith (только WASAPI)"),
            ("bass", "BASS / SoundTouch (все API)"),
        ):
            box = self._check(label, content)
            self._engine_group.addButton(box)
            self.engine_checks[key] = box
            engine_layout.addWidget(box)
            if key == "auto":
                engine_layout.addWidget(
                    self._hint(
                        "Для WASAPI выбирает Qt, для DirectSound/ASIO — BASS.",
                        content,
                        indent=26,
                    )
                )
        qt_note = self._hint(
            "<b>Qt / Signalsmith:</b> качественнее замедляет. Минусы: "
            "сглаживаются пики, возможны микропаузы при смене скорости.",
            content,
            indent=26,
        )
        qt_note.setTextFormat(Qt.TextFormat.RichText)
        engine_layout.addWidget(qt_note)
        bass_note = self._hint(
            "<b>BASS / SoundTouch:</b> при ускорении сохраняет больше "
            "деталей, нет микропауз при смене скорости. Минус: замедление "
            "звучит неудовлетворительно.",
            content,
            indent=26,
        )
        bass_note.setTextFormat(Qt.TextFormat.RichText)
        engine_layout.addWidget(bass_note)
        engine_layout.addWidget(
            self._hint(
                "Qt недоступен для DirectSound и ASIO — там используется BASS.",
                content,
            )
        )
        layout.addWidget(engine_group)
        return scroll

    @staticmethod
    def _access_row(
        title: str,
        status: str,
        available: bool,
        parent: QWidget,
    ) -> QWidget:
        row = QWidget(parent)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 5, 0, 5)
        layout.setSpacing(10)
        name = QLabel(title, row)
        name.setObjectName("accountAccessName")
        value = QLabel(status, row)
        value.setObjectName("accountAccessStatus")
        value.setProperty("available", "true" if available else "false")
        layout.addWidget(name)
        layout.addStretch(1)
        layout.addWidget(value)
        return row

    def _build_account(self) -> QWidget:
        scroll, layout = self._page()
        content = scroll.widget()
        logged = self._logged_in
        group, group_layout = self._group(
            "Аккаунт",
            "Сейчас откроется страница входа."
            if not logged
            else "Аккаунт используется для «Звёзд», Поиска и Орбиты.",
        )
        name = str(
            self._profile.get("name") or ("Слушатель" if logged else "Гость")
        )
        email = str(
            self._profile.get("email") or self._profile.get("login") or ""
        )
        has_plus = bool(self._profile.get("has_plus"))
        row = QHBoxLayout()
        row.setSpacing(18)
        avatar = AvatarButton(88, content)
        avatar.setCursor(Qt.CursorShape.ArrowCursor)
        avatar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        avatar.set_letter((name[:1] or "?").upper())
        if (
            self._avatar_pixmap is not None
            and not self._avatar_pixmap.isNull()
        ):
            avatar.set_pixmap(self._avatar_pixmap)
        row.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(5)
        name_label = QLabel(name, content)
        name_label.setObjectName("accountName")
        info.addWidget(name_label)
        if logged and email:
            email_label = QLabel(email, content)
            email_label.setObjectName("accountEmail")
            info.addWidget(email_label)
        badge = QLabel(
            (
                "Подписка активна"
                if has_plus
                else "Подписка не активна"
            )
            if logged
            else "Офлайн-режим"
        )
        badge.setObjectName("accountBadge")
        badge.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        info.addWidget(badge)
        if not logged:
            status = QLabel(
                "Войдите, чтобы открыть Поиск, Орбиту и «Звёзды»."
            )
            status.setObjectName("accountStatus")
            status.setWordWrap(True)
            info.addWidget(status)
        row.addLayout(info, 0)
        row.addStretch(1)
        group_layout.addLayout(row)
        group_layout.addSpacing(14)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.account_login_button: QPushButton | None = None
        self.account_logout_button: QPushButton | None = None
        if logged:
            logout = QPushButton("Выйти из аккаунта", content)
            logout.setObjectName("dangerButton")
            logout.setCursor(Qt.CursorShape.PointingHandCursor)
            logout.clicked.connect(self._account_logout)
            buttons.addWidget(logout)
            self.account_logout_button = logout
        else:
            login = QPushButton("Воткнуться", content)
            login.setObjectName("primaryButton")
            login.setCursor(Qt.CursorShape.PointingHandCursor)
            login.clicked.connect(self._account_login)
            buttons.addWidget(login)
            self.account_login_button = login
        buttons.addStretch(1)
        group_layout.addLayout(buttons)
        layout.addWidget(group)

        access, access_layout = self._group(
            "Доступ к разделам",
            "Все разделы аккаунта доступны."
            if logged
            else "Без аккаунта остаются доступны только плеер, настройки "
            "и «Проводник».",
        )
        for title, available in (
            ("Поиск", logged),
            ("Орбита", logged),
            ("Звёзды и закладки", logged),
            ("Проводник", True),
        ):
            access_layout.addWidget(
                self._access_row(
                    title,
                    "Доступно" if available else "Требуется вход",
                    available,
                    content,
                )
            )
        access_layout.addStretch(1)
        layout.addWidget(access, 1)
        return scroll

    def _account_login(self) -> None:
        self.done(self.RESULT_LOGIN)

    def _confirm(
        self,
        title: str,
        hint: str,
        confirm_text: str = "Удалить",
    ) -> bool:
        """Подтверждение без иконки, в стиле удаления закладок."""
        return confirm_action(
            self,
            title,
            hint,
            confirm_text,
            cancel_text="Отмена",
        )

    def _account_logout(self) -> None:
        if self._confirm(
            "Выйти из аккаунта?",
            "Данные входа будут удалены. Скачанная музыка останется.",
            "Выйти",
        ):
            self.done(self.RESULT_DELETE_LOGIN)

    def _build_data(self) -> QWidget:
        scroll, layout = self._page()
        content = scroll.widget()

        personal_group, personal_layout = self._group(
            "Личные данные",
            "Локальные закладки и закреплённые орбиты. "
            "Перед удалением можно сохранить резервную копию.",
        )
        self.personal_size_label = self._hint("", content)
        self.personal_size_label.setObjectName("dataSize")
        personal_layout.addWidget(self.personal_size_label)
        personal_row = QHBoxLayout()
        personal_row.setSpacing(8)
        export = QPushButton("Экспорт", content)
        export.setObjectName("ghostButton")
        export.setCursor(Qt.CursorShape.PointingHandCursor)
        export.clicked.connect(self._export_pins)
        personal_row.addWidget(export)
        import_button = QPushButton("Импорт", content)
        import_button.setObjectName("ghostButton")
        import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        import_button.clicked.connect(self._import_pins)
        personal_row.addWidget(import_button)
        clear_personal = QPushButton("Удалить", content)
        clear_personal.setObjectName("dangerButton")
        clear_personal.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_personal.clicked.connect(self._delete_personal_data)
        personal_row.addWidget(clear_personal)
        personal_row.addStretch(1)
        personal_layout.addLayout(personal_row)
        layout.addWidget(personal_group)

        cache_group, cache_layout = self._group(
            "Кэш",
            "Обложки, временно скачанные треки и результаты сканирования "
            "«Проводника». Кэш треков ограничен 1,5 ГБ, онлайн-обложек — "
            "120 МБ; при превышении лимита старые файлы удаляются "
            "автоматически. Обложки «Проводника» и список сканирования "
            "объёмом не ограничены. После очистки каталог будет "
            "просканирован заново.",
        )
        self.cache_size_label = self._hint("", content)
        self.cache_size_label.setObjectName("dataSize")
        cache_layout.addWidget(self.cache_size_label)
        cache_row = QHBoxLayout()
        cache_row.setSpacing(8)
        clear_cache = QPushButton("Очистить кэш", content)
        clear_cache.setObjectName("dangerButton")
        clear_cache.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_cache.clicked.connect(self._clear_cache)
        cache_row.addWidget(clear_cache)
        cache_row.addStretch(1)
        cache_layout.addLayout(cache_row)
        layout.addWidget(cache_group)

        reset_group, reset_layout = self._group(
            "Обнулить",
            "Выйти из аккаунта, удалить настройки, кэш и все данные "
            "приложения. Скачанные треки останутся. Приложение закроется.",
        )
        reset_row = QHBoxLayout()
        reset_row.setSpacing(8)
        wipe = QPushButton("Обнулить", content)
        wipe.setObjectName("dangerButton")
        wipe.setCursor(Qt.CursorShape.PointingHandCursor)
        wipe.clicked.connect(self._delete_all_data)
        reset_row.addWidget(wipe)
        reset_row.addStretch(1)
        reset_layout.addLayout(reset_row)
        layout.addWidget(reset_group)

        layout.addStretch(1)
        return scroll

    def _build_about(self) -> QWidget:
        scroll, layout = self._page()
        content = scroll.widget()
        title = QLabel(APP_NAME, content)
        title.setObjectName("dialogTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        self.about_title_label = title
        layout.addWidget(title)
        author = QLabel(f"Автор: {APP_AUTHOR}", content)
        self.about_author_label = author
        author.setObjectName("settingsHint")
        author.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(author)
        layout.addSpacing(10)
        version = QLabel(f"Версия {APP_VERSION}", content)
        version.setObjectName("settingsHint")
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.about_version_label = version
        layout.addWidget(version)
        layout.addSpacing(18)

        logged = self._logged_in
        login = QPushButton(
            "Вырваться" if logged else "Воткнуться", content
        )
        login.setObjectName("dangerButton" if logged else "primaryButton")
        login.setCursor(Qt.CursorShape.PointingHandCursor)
        login.setFixedSize(180, 44)
        login.clicked.connect(
            self._account_logout if logged else self._account_login
        )
        self.about_login_button = login
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(login)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(1)
        return scroll

    # --------------------------------------------------------------- данные

    def _bookmarks_total(self) -> int:
        downloaded = (
            self._downloaded_paths() if self._downloaded_paths else None
        )
        return unique_bookmarks_count(
            self._bookmarks, self._disk_bookmarks, downloaded
        )

    def _refresh_data_stats(self) -> None:
        if not hasattr(self, "personal_size_label"):
            return
        marks = self._bookmarks_total()
        pins = len(self._pinned_waves)
        self.personal_size_label.setText(
            f"Закладок: {marks} · Закреплённых орбит: {pins}"
        )
        if hasattr(self, "cache_size_label"):
            self.cache_size_label.setText(
                f"Занято: {_format_size(_cache_size())}"
            )

    def _reset_app_settings(self) -> None:
        if not self._confirm(
            "Сбросить настройки?",
            "Параметры приложения вернутся к значениям по умолчанию. "
            "Вход, закладки, орбиты и скачанная музыка останутся.",
            "Сбросить",
        ):
            return
        self.settings.reset_app_settings()
        self.done(self.RESULT_RESET_SETTINGS)

    def _delete_personal_data(self) -> None:
        if not self._confirm(
            "Удалить закладки и орбиты?",
            "Все локальные закладки и закреплённые орбиты будут удалены. "
            "Это действие нельзя отменить.",
        ):
            return
        self._bookmarks = empty_bookmarks()
        self._disk_bookmarks = empty_string_bookmarks()
        self.settings.bookmarks = empty_bookmarks()
        self.settings.disk_bookmarks = empty_string_bookmarks()
        self.settings.likes_bookmarks_only = False
        self.settings.disk_bookmarks_only = False
        self.settings.set_pinned_waves([])
        self.done(self.RESULT_DELETE_PERSONAL)

    def _clear_cache(self) -> None:
        if not self._confirm(
            "Очистить кэш?",
            "Будут удалены обложки, временно скачанные треки и результаты "
            "сканирования «Проводника». Каталог будет просканирован заново.",
            "Очистить",
        ):
            return
        self.done(self.RESULT_CLEAR_CACHE)

    def _delete_all_data(self) -> None:
        if not self._confirm(
            "Обнулить всё?",
            "Приложение выйдет из аккаунта, удалит настройки, кэш и все "
            "данные Kiroshi Player, затем закроется. Скачанные треки не будут "
            "удалены. Это действие нельзя отменить.",
            "Обнулить",
        ):
            return
        self.done(self.RESULT_DELETE_ALL)

    def _update_pins_label(self) -> None:
        if not hasattr(self, "personal_size_label"):
            return
        pins = len(self._pinned_waves)
        marks = self._bookmarks_total()
        self.personal_size_label.setText(
            f"Закладок: {marks} · Закреплённых орбит: {pins}"
        )

    def _export_pins(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт орбит и закладок",
            "kiroshi_orbits_bookmarks.json",
            "JSON (*.json)",
        )
        if not path:
            return
        data = {
            "version": 2,
            "pinned_waves": self._pinned_waves,
            "bookmarks": normalize_bookmarks(self._bookmarks),
            "disk_bookmarks": normalize_string_bookmarks(
                self._disk_bookmarks
            ),
        }
        try:
            Path(path).write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Экспорт",
                f"Не удалось сохранить файл:\n{exc}",
            )

    def _import_pins(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Импорт орбит и закладок",
            "",
            "JSON (*.json)",
        )
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self,
                "Импорт",
                f"Не удалось прочитать файл:\n{exc}",
            )
            return
        has_content = False
        if isinstance(raw, dict):
            items = raw.get("pinned_waves")
            if "bookmarks" in raw:
                self._bookmarks = merge_bookmarks(
                    self._bookmarks, raw.get("bookmarks")
                )
                has_content = True
            if "disk_bookmarks" in raw:
                self._disk_bookmarks = merge_string_bookmarks(
                    self._disk_bookmarks, raw.get("disk_bookmarks")
                )
                has_content = True
        else:
            items = raw
        if isinstance(items, list):
            has_content = True
        elif not has_content:
            QMessageBox.warning(
                self,
                "Импорт",
                "В файле нет списка орбит или закладок.",
            )
            return
        else:
            items = []
        merged = {int(pin["id"]): dict(pin) for pin in self._pinned_waves}
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                seed_id = int(item.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if seed_id <= 0:
                continue
            merged[seed_id] = {
                "id": seed_id,
                "title": str(item.get("title") or "")[:300],
                "artist": str(item.get("artist") or "")[:300],
                "cover": str(item.get("cover") or ""),
            }
        self._pinned_waves = list(merged.values())[:64]
        self._update_pins_label()

    def _on_theme_toggled(self, checked: bool) -> None:
        if not checked:
            return
        theme = "dark" if self.dark_theme_radio.isChecked() else "light"
        if theme == getattr(self, "_theme_applied", self.settings.theme):
            return
        self._theme_applied = theme
        self._theme_busy_serial = getattr(self, "_theme_busy_serial", 0) + 1
        serial = self._theme_busy_serial
        overlay = self._busy_overlay()
        overlay.start()
        for radio in (self.dark_theme_radio, self.light_theme_radio):
            radio.setEnabled(False)
        QApplication.processEvents(
            QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
        )
        try:
            self.themeChanged.emit(theme)
        finally:
            # Держим накладку ещё немного после перерисовки: клик,
            # нажатый во время зависания, не должен попасть в другую тему.
            QTimer.singleShot(
                220, lambda: self._finish_theme_switch(serial)
            )

    def _finish_theme_switch(self, serial: int) -> None:
        try:
            if serial != getattr(self, "_theme_busy_serial", 0):
                return
            overlay = getattr(self, "_theme_overlay", None)
            if overlay is not None:
                overlay.stop()
            for radio in (self.dark_theme_radio, self.light_theme_radio):
                radio.setEnabled(True)
        except RuntimeError:
            # Диалог успели закрыть.
            return

    def _busy_overlay(self) -> _ThemeBusyOverlay:
        overlay = getattr(self, "_theme_overlay", None)
        if overlay is None:
            overlay = _ThemeBusyOverlay(self)
            self._theme_overlay = overlay
        return overlay

    def _load(self) -> None:
        self.autostart_check.setChecked(
            autostart.is_enabled() if autostart.supported() else False
        )
        self.dark_theme_radio.blockSignals(True)
        self.light_theme_radio.blockSignals(True)
        if self.settings.theme == "dark":
            self.dark_theme_radio.setChecked(True)
        else:
            self.light_theme_radio.setChecked(True)
        self.dark_theme_radio.blockSignals(False)
        self.light_theme_radio.blockSignals(False)
        self.animated_ambient_check.setChecked(
            self.settings.animated_ambient
        )
        self.high_refresh_check.setChecked(
            self.settings.use_monitor_refresh_rate
        )
        self._theme_applied = (
            "dark" if self.dark_theme_radio.isChecked() else "light"
        )
        self._pinned_waves = list(self.settings.pinned_waves)
        self._bookmarks = self.settings.bookmarks
        self._disk_bookmarks = self.settings.disk_bookmarks
        self._update_pins_label()
        self.autoplay_check.setChecked(self.settings.autoplay_on_start)
        self.remember_check.setChecked(self.settings.remember_position)
        if hasattr(self, "download_likes_on_start_check"):
            self.download_likes_on_start_check.setChecked(
                self.settings.download_likes_on_start
            )
            self.delete_unliked_check.setChecked(
                self.settings.delete_unliked_downloads
            )

        mode = self.settings.download_layout
        {
            MODE_FLAT: self.radio_flat,
            MODE_ALBUM: self.radio_album,
            MODE_CUSTOM: self.radio_custom,
        }.get(mode, self.radio_flat).setChecked(True)
        self.template_edit.setText(self.settings.download_template)
        self.covers_check.setChecked(self.settings.download_covers)
        self._sync_download_controls()
        self._update_path()

        self._set_tempo_engine(self.settings.tempo_engine)
        self._selected_key = self.settings.audio_device
        self._devices: list[dict[str, str]] = []
        self.device_list.currentItemChanged.connect(self._device_changed)
        self._reload_devices()

    def _tempo_engine(self) -> str:
        for key, box in self.engine_checks.items():
            if box.isChecked():
                return key
        return "auto"

    def _set_tempo_engine(self, value: str) -> None:
        box = self.engine_checks.get(value) or self.engine_checks["auto"]
        box.setChecked(True)

    def _selected_mode(self) -> str:
        if self.radio_custom.isChecked():
            return MODE_CUSTOM
        if self.radio_album.isChecked():
            return MODE_ALBUM
        return MODE_FLAT

    def _sync_download_controls(self) -> None:
        mode = self._selected_mode()
        custom = mode == MODE_CUSTOM
        self.template_edit.setEnabled(custom)
        self.covers_check.setEnabled(mode != MODE_FLAT)
        self._update_preview()

    def _update_preview(self) -> None:
        if not hasattr(self, "preview_label"):
            return
        mode = self._selected_mode()
        template = (
            self.template_edit.text()
            if mode == MODE_CUSTOM
            else DEFAULT_TEMPLATE
        )
        path = relative_preview(mode, template)
        self.preview_label.setText(path)

    def _update_path(self) -> None:
        self.path_edit.setText(str(self._download_dir))
        self.path_edit.setCursorPosition(0)
        try:
            self._download_dir.mkdir(parents=True, exist_ok=True)
            created = True
        except OSError:
            created = False
        self.target_hint.setText(
            f"Файлы сохраняются в: {self._download_dir}"
            if created
            else f"Папка будет создана при сохранении: {self._download_dir}"
        )

    def _normalize_download_path(self, raw: str) -> Path:
        text = raw.strip().strip('"')
        if not text:
            return Path(DEFAULT_DOWNLOAD_DIR)
        text = os.path.expandvars(os.path.expanduser(text))
        path = Path(text)
        if not path.is_absolute():
            path = Path.home() / path
        return path

    def _commit_download_path(self, notify: bool) -> bool:
        path = self._normalize_download_path(self.path_edit.text())
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            if notify:
                QMessageBox.warning(
                    self,
                    "Папка загрузок",
                    f"Не удалось создать папку:\n{path}\n\n{exc}",
                )
            self._update_path()
            return False
        self._download_dir = path
        self._update_path()
        return True

    def _apply_path_edit(self) -> None:
        self._commit_download_path(notify=True)

    def _browse_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Папка загрузок", str(self._download_dir)
        )
        if directory:
            path = Path(directory)
            if path.name.lower() not in {"kiroshiplayer", "kiroshi player"}:
                path = path / "KiroshiPlayer"
            self._download_dir = path
            self._update_path()

    def _open_folder(self) -> None:
        try:
            self._download_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._download_dir)))

    def _insert_placeholder(self, name: str) -> None:
        token = "{" + name + "}"
        self.template_edit.insert(token)
        self.template_edit.setFocus()

    def _api_for_key(self, key: str) -> str:
        if key.startswith("asio:"):
            return "ASIO"
        if key.startswith("ds:"):
            return "DirectSound"
        if key.startswith("wasapi-ex:"):
            return "WASAPI Exclusive"
        return "WASAPI"

    def _reload_devices(self) -> None:
        items: list[dict[str, str]] = []
        used_bass = False
        try:
            from app import bass_audio

            if bass_audio.available():
                items = bass_audio.devices()
                used_bass = True
        except Exception:  # noqa: BLE001
            items = []
        if not items:
            try:
                devices = QMediaDevices.audioOutputs()
            except Exception:  # noqa: BLE001
                devices = []
            for device in devices:
                name = device.description() or device.name() or "Устройство"
                identifier = bytes(device.id()).decode("utf-8", "ignore")
                items.append(
                    {"key": identifier, "group": "WASAPI", "name": name}
                )
        self._devices = items
        items.sort(
            key=lambda item: (
                item.get("group", ""),
                item.get("name", "").lower(),
            )
        )
        if used_bass and self._selected_key and not self._selected_key.startswith(
            ("ds:", "wasapi:", "wasapi-ex:", "asio:")
        ):
            self._selected_key = ""
        if used_bass and self._selected_key and not any(
            item.get("key") == self._selected_key for item in items
        ):
            mode, _, token = self._selected_key.partition(":")
            if token.isdigit():
                group = {
                    "wasapi": "WASAPI",
                    "wasapi-ex": "WASAPI Exclusive",
                    "ds": "DirectSound",
                    "asio": "ASIO",
                }.get(mode)
                for item in items:
                    if (
                        item.get("group") == group
                        and item.get("index") == int(token)
                    ):
                        self._selected_key = item["key"]
                        break
        groups = {item["group"] for item in items}
        for name, button in self.api_buttons.items():
            button.setVisible(name == "WASAPI" or name in groups)
        api = getattr(self, "_api", "") or self._api_for_key(
            self._selected_key
        )
        if api not in groups and api != "WASAPI":
            api = "WASAPI"
        self._select_api(api)

    def _select_api(self, name: str) -> None:
        if name not in self.api_buttons:
            return
        self._api = name
        for key, button in self.api_buttons.items():
            button.setChecked(key == name)
        qt_enabled = name == "WASAPI"
        qt_box = self.engine_checks["qt"]
        qt_box.setEnabled(qt_enabled)
        if not qt_enabled and qt_box.isChecked():
            self._set_tempo_engine("auto")
        show_disabled = self.show_disabled_check.isChecked()
        self.device_list.blockSignals(True)
        self.device_list.clear()
        if name == "WASAPI":
            self._add_device("Система по умолчанию", "")
        counts: dict[str, int] = {}
        for item in self._devices:
            if item.get("group") != name:
                continue
            if (
                not item.get("enabled", True)
                and not show_disabled
                and item.get("key") != self._selected_key
            ):
                continue
            label = item.get("name", "Устройство")
            counts[label] = counts.get(label, 0) + 1
            if counts[label] > 1:
                label = f"{label} ({counts[label]})"
            self._add_device(label, item["key"])
        self.device_list.blockSignals(False)
        if not self._select_key(self._selected_key):
            self.device_list.setCurrentItem(None)

    def _add_device(self, text: str, key: str) -> None:
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, key)
        self.device_list.addItem(item)

    def _select_key(self, key: str) -> bool:
        for index in range(self.device_list.count()):
            item = self.device_list.item(index)
            if str(item.data(Qt.ItemDataRole.UserRole) or "") == key:
                self.device_list.setCurrentItem(item)
                return True
        return False

    def _device_changed(self, current, _previous) -> None:  # noqa: ANN001
        if current is None:
            return
        self._selected_key = str(
            current.data(Qt.ItemDataRole.UserRole) or ""
        )

    def _apply_audio(self) -> None:
        engine = self._tempo_engine()
        self.settings.tempo_engine = engine
        self.tempoEngineApplied.emit(engine)
        if self.device_list.currentItem() is None:
            return
        key = str(self._selected_key or "")
        self.settings.audio_device = key
        self.audioDeviceApplied.emit(key)

    # ---------------------------------------------------------------- выбор

    def accept(self) -> None:  # noqa: N802
        self._store()
        super().accept()

    def reject(self) -> None:  # noqa: N802
        # Крестик и Esc закрывают окно с сохранением изменений.
        self.accept()

    def _store(self) -> None:
        settings = self.settings
        settings.autoplay_on_start = self.autoplay_check.isChecked()
        settings.remember_position = self.remember_check.isChecked()
        if hasattr(self, "download_likes_on_start_check"):
            settings.download_likes_on_start = (
                self.download_likes_on_start_check.isChecked()
            )
            settings.delete_unliked_downloads = (
                self.delete_unliked_check.isChecked()
            )
        settings.download_layout = self._selected_mode()
        settings.download_template = (
            self.template_edit.text().strip() or DEFAULT_TEMPLATE
        )
        settings.download_covers = self.covers_check.isChecked()
        self._commit_download_path(notify=False)
        if Path(settings.download_dir) != self._download_dir:
            settings.download_dir = self._download_dir
        settings.audio_device = str(self._selected_key or "")
        settings.tempo_engine = self._tempo_engine()
        settings.theme = (
            "dark" if self.dark_theme_radio.isChecked() else "light"
        )
        settings.animated_ambient = (
            self.animated_ambient_check.isChecked()
        )
        settings.use_monitor_refresh_rate = (
            self.high_refresh_check.isChecked()
        )
        settings.set_pinned_waves(self._pinned_waves)
        settings.bookmarks = self._bookmarks
        settings.disk_bookmarks = self._disk_bookmarks

        if autostart.supported():
            wanted = self.autostart_check.isChecked()
            ok = autostart.set_enabled(wanted)
            if not ok:
                QMessageBox.warning(
                    self,
                    "Автозапуск",
                    "Не удалось изменить автозапуск в реестре Windows. "
                    "Проверьте права пользователя.",
                )
                self.autostart_check.setChecked(autostart.is_enabled())
            else:
                settings.autostart = wanted

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(900, 660)
