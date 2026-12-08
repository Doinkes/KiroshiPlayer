"""Тёмная тема приложения и небольшие нативные штрихи Windows."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from app.config import APP_ID

BG = "#000000"
SIDEBAR = "#0C0C10"
CARD = "#14141B"
ACCENT = "#FFDB4D"
TEXT = "#F2F2F5"
MUTED = "#8C8C96"
DANGER = "#FF7A7A"

STYLE = """
* {
    outline: none;
}

QWidget {
    color: #F2F2F5;
    font-family: "Segoe UI";
    font-size: 13px;
}

QMainWindow {
    background: #000000;
}

QWidget#root {
    background: #000000;
}

QWidget#sidebar {
    background: #0C0C10;
    border-right: 1px solid #1A1A22;
}

QLabel#logoBadge {
    background: #FFDB4D;
    color: #0A0A0D;
    border-radius: 10px;
    font-family: "Segoe UI Symbol";
    font-size: 19px;
    font-weight: 700;
}

QLabel#appName {
    font-size: 16px;
    font-weight: 700;
}

QLabel#appTag {
    color: #63636E;
    font-size: 11px;
}

QPushButton#navButton {
    background: transparent;
    border: none;
    border-radius: 10px;
    padding: 10px 12px;
    text-align: left;
    color: #A6A6B0;
    font-size: 14px;
    font-weight: 500;
}

QPushButton#navButton:hover {
    background: #14141B;
    color: #FFFFFF;
}

QPushButton#navButton:checked {
    background: #1B1B24;
    color: #FFDB4D;
}

QFrame#userCard {
    background: #111117;
    border: 1px solid #1D1D26;
    border-radius: 12px;
}

QLabel#userAvatar {
    background: #2A2716;
    color: #FFDB4D;
    border-radius: 15px;
    font-size: 13px;
    font-weight: 700;
}

QLabel#userName {
    font-size: 13px;
    font-weight: 600;
}

QLabel#userLogin {
    color: #77777F;
    font-size: 11px;
}

QLabel#pageTitle {
    font-size: 26px;
    font-weight: 700;
}

QLabel#pageSubtitle {
    color: #8C8C96;
    font-size: 13px;
}

QLabel#sectionTitle {
    font-size: 16px;
    font-weight: 700;
}

QPushButton#primaryButton {
    background: #FFDB4D;
    color: #0A0A0D;
    border: none;
    border-radius: 12px;
    padding: 12px 22px;
    font-size: 14px;
    font-weight: 700;
}

QPushButton#primaryButton:hover {
    background: #FFE373;
}

QPushButton#primaryButton:pressed {
    background: #F0CB3C;
}

QPushButton#primaryButton:disabled {
    background: #33301D;
    color: #7C7A60;
}

QPushButton#ghostButton {
    background: #16161D;
    color: #C9C9D2;
    border: 1px solid #24242E;
    border-radius: 10px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#ghostButton:hover {
    background: #1D1D26;
    border-color: #31313D;
    color: #FFFFFF;
}

QPushButton#ghostButton:pressed {
    background: #22222C;
}

QPushButton#dangerButton {
    background: #2A1518;
    color: #FF9A9A;
    border: 1px solid #5A2A30;
    border-radius: 10px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#dangerButton:hover {
    background: #3A1A20;
    border-color: #FF7A7A;
    color: #FFC0C0;
}

QPushButton#dangerButton:pressed {
    background: #451E25;
}

QLabel#dataSize {
    color: #9A9AA4;
    font-size: 12px;
}

QLabel#accountName {
    color: #EDEDF2;
    font-size: 22px;
    font-weight: 700;
}

QLabel#accountEmail {
    color: #9A9AA4;
    font-size: 13px;
}

QLabel#accountStatus {
    color: #8C8C96;
    font-size: 12px;
}

QLabel#accountBadge {
    background: #2A2716;
    color: #FFDB4D;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}

QLabel#groupTitle:disabled {
    color: #5A5A64;
}

QLabel#groupHint:disabled {
    color: #4A4A55;
}

QLabel#accountAccessName {
    color: #EDEDF2;
    font-size: 13px;
    font-weight: 600;
}

QLabel#accountAccessStatus {
    font-size: 12px;
    font-weight: 600;
}

QLabel#accountAccessStatus[available="true"] {
    color: #35C56B;
}

QLabel#accountAccessStatus[available="false"] {
    color: #8C8C96;
}

QPushButton#settingsTab:disabled {
    color: #5A5A64;
}

QPushButton#linkButton {
    background: transparent;
    border: none;
    color: #C3C3CE;
    font-size: 14.5px;
    font-weight: 600;
    text-align: left;
    text-decoration: underline;
    padding: 6px 2px;
}

QPushButton#linkButton:hover {
    color: #FFDB4D;
}

QListWidget {
    background: #000000;
    border: none;
    padding: 0;
}

QListWidget::item {
    background: transparent;
    border: none;
    padding: 0;
}

QWidget#trackRow {
    background: transparent;
    border-radius: 10px;
}

QWidget#trackRow[current="true"] {
    background: #23232E;
}

QLabel#trackTitle {
    color: #EDEDF2;
    font-size: 13.5px;
    font-weight: 600;
}

QLabel#trackTitle[current="true"] {
    color: #FFDB4D;
}

QLabel#trackMeta {
    color: #83838D;
    font-size: 12px;
}

QLabel#trackDuration {
    color: #6A6A74;
    font-size: 12px;
}

QToolButton#iconButton {
    background: transparent;
    border: none;
    border-radius: 8px;
    color: #9A9AA4;
    font-size: 15px;
    font-family: "Segoe UI Symbol";
}

QToolButton#iconButton:hover {
    background: #1F1F28;
    color: #FFFFFF;
}

QToolButton#iconButton:pressed {
    background: #272731;
}

QToolButton#iconButton[kind="liked"] {
    color: #FFDB4D;
}

QToolButton#iconButton[kind="accent"] {
    background: #FFDB4D;
    color: #0A0A0D;
    border-radius: 19px;
    font-size: 14px;
}

QToolButton#iconButton[kind="accent"]:hover {
    background: #FFE373;
}

QToolButton#iconButton[kind="accent"]:pressed {
    background: #F0CB3C;
}

QToolButton#iconButton:checked {
    color: #FFDB4D;
    background: #1F1F28;
}

QWidget#radioPage {
    background: #000000;
}

QFrame#likesOverlay {
    background: #000000;
}

QFrame#diskOverlay {
    background: #000000;
}

QLabel#diskTitle {
    color: #EDEDF2;
    font-size: 22px;
    font-weight: 700;
}

QLabel#diskHint {
    color: #9A9AA4;
    font-size: 13px;
}

QWidget#diskPage {
    background: transparent;
}

QLabel#diskHeaderTitle {
    color: #EDEDF2;
    font-size: 20px;
    font-weight: 700;
}

QLabel#diskHeaderPath {
    color: #8C8C96;
    font-size: 11.5px;
}

QLabel#diskEmptyTitle {
    color: #EDEDF2;
    font-size: 18px;
    font-weight: 700;
}

QLabel#diskEmptyHint {
    color: #8C8C96;
    font-size: 12.5px;
}

QWidget#diskTile {
    background: transparent;
    border-radius: 14px;
}

QWidget#diskTile:hover {
    background: rgba(255, 255, 255, 16);
}

QFrame#diskFolderCover {
    background: #17171F;
    border-radius: 12px;
}

QLabel#diskTileTitle {
    color: #EDEDF2;
    font-size: 13px;
    font-weight: 600;
}

QLabel#diskTileMeta {
    color: #8C8C96;
    font-size: 11.5px;
}

QProgressBar#diskProgress {
    background: #1E1E27;
    border: none;
    border-radius: 4px;
}

QProgressBar#diskProgress::chunk {
    background: #FFDB4D;
    border-radius: 4px;
}

QScrollArea#diskScroll {
    border: none;
}

QFrame#albumOverlay {
    background: #000000;
}

QScrollArea#albumScroll {
    background: transparent;
    border: none;
}

QScrollArea#albumScroll > QWidget {
    background: transparent;
}

QWidget#albumScrollContent {
    background: transparent;
}

QLabel#albumTitle {
    color: #F2F2F5;
    font-size: 30px;
    font-weight: 700;
}

QLabel#albumArtist {
    color: #C9C9D2;
    font-size: 16px;
    font-weight: 600;
}

QLabel#albumMeta {
    color: #8C8C96;
    font-size: 13px;
}

QFrame#albumsOverlay {
    background: #000000;
}

QFrame#searchOverlay {
    background: #000000;
}

QLineEdit#echoSearch {
    background: #15151D;
    color: #F7F7FA;
    border: 1px solid #343442;
    border-radius: 22px;
    padding: 0 18px;
    font-size: 16px;
    selection-background-color: #FFDB4D;
    selection-color: #0A0A0D;
}

QLineEdit#echoSearch:hover {
    border-color: #4A4A5A;
}

QLineEdit#echoSearch:focus {
    border: 2px solid #FFDB4D;
    background: #1A1A23;
}

QLineEdit#localSearch {
    background: #14141B;
    color: #E8E8EE;
    border: 1px solid #2E2E3A;
    border-radius: 18px;
    padding: 0 14px;
    font-size: 12px;
    selection-background-color: #FFDB4D;
    selection-color: #0A0A0D;
}

QLineEdit#localSearch:hover {
    border-color: #3E3E4C;
}

QLineEdit#localSearch:focus {
    border: 2px solid #FFDB4D;
    background: #181820;
}

QLineEdit#genreFilter {
    background: #14141B;
    color: #F2F2F5;
    border: 1px solid #2A2A36;
    border-radius: 8px;
    padding: 0 10px;
    font-size: 12px;
}

QListWidget#echoGenres::item {
    border-radius: 8px;
    padding: 7px 10px;
    color: #F2F2F5;
}

QListWidget#echoGenres::item:hover {
    background: #1A1A22;
}

QPushButton#genreCollapseButton {
    background: #14141B;
    color: #F2F2F5;
    border: 1px solid #2A2A36;
    border-radius: 8px;
    font-size: 17px;
}

QPushButton#genreCollapseButton:hover {
    background: #1F1F28;
    color: #FFDB4D;
}

QScrollArea#echoPlaylistsScroll,
QScrollArea#echoTrackTilesScroll {
    border: none;
}

QScrollArea#echoHomeScroll,
QScrollArea#echoRailScroll {
    background: transparent;
    border: none;
}

QScrollArea#echoHomeScroll > QWidget,
QScrollArea#echoRailScroll > QWidget {
    background: transparent;
}

QWidget#echoHomeContent,
QWidget#echoRailContent,
QWidget#echoCategoryChips,
QWidget#echoCategoryStrip,
QWidget#echoSearchView,
QWidget#echoCategoryView,
QWidget#echoPlaylistView {
    background: transparent;
}

QLabel#echoHomeStatus {
    color: #8C8C96;
    font-size: 13px;
    padding: 22px 4px;
}

QLabel#echoSectionTitle {
    color: #F2F2F5;
    font-size: 24px;
    font-weight: 700;
    padding: 0;
}

QWidget#echoHeroCard {
    background: #14141B;
    border-radius: 20px;
}

QLabel#echoHeroEyebrow {
    color: #FFDB4D;
    font-size: 10px;
    font-weight: 700;
}

QLabel#echoHeroTitle {
    color: #F7F7FA;
    font-size: 30px;
    font-weight: 700;
}

QLabel#echoHeroSubtitle {
    color: #C9C9D2;
    font-size: 14px;
    font-weight: 600;
}

QLabel#echoHeroMeta {
    color: #8C8C96;
    font-size: 12px;
}

QLabel#echoHeroAction {
    background: #FFDB4D;
    color: #0A0A0D;
    border-radius: 15px;
    padding: 0 18px;
    font-size: 12px;
    font-weight: 700;
}

QPushButton#echoChip {
    background: #14141B;
    color: #D7D7DE;
    border: none;
    border-radius: 16px;
    padding: 0 16px;
    font-size: 12px;
}

QPushButton#echoChip:hover {
    background: #1F1F28;
    color: #FFFFFF;
}

QPushButton#echoChip:checked {
    background: #FFDB4D;
    color: #0A0A0D;
    font-weight: 600;
}

QScrollArea#albumsScroll {
    border: none;
}

QLabel#albumsTitle {
    color: #F2F2F5;
    font-size: 28px;
    font-weight: 700;
}

QLabel#bookmarksSection {
    color: #F2F2F5;
    font-size: 20px;
    font-weight: 700;
}

QLabel#albumCardTitle {
    color: #EDEDF2;
    font-size: 13.5px;
    font-weight: 600;
}

QLabel#albumCardMeta {
    color: #8C8C96;
    font-size: 12px;
}

QWidget#albumCard {
    background: transparent;
    border-radius: 12px;
}

QWidget#albumCard:hover {
    background: #1F1F2A;
}

QWidget#albumCard[active="true"] {
    background: #1F1F2A;
}

QWidget#trackCoverCard {
    background: transparent;
    border-radius: 12px;
}

QWidget#trackCoverCard:hover {
    background: #1F1F2A;
}

QWidget#trackCoverCard[current="true"] {
    background: #23232E;
}

QLabel#albumCardTitle[current="true"] {
    color: #FFDB4D;
}

QWidget#webLoginPage {
    background: #0D0D12;
}

QLabel#radioEyebrow {
    color: #6E6E78;
    font-size: 11px;
    font-weight: 700;
}

QToolButton#avatarButton {
    background: #2A2716;
    color: #FFDB4D;
    border: 1px solid #3A3520;
    border-radius: 18px;
    font-size: 14px;
    font-weight: 700;
}

QLabel#radioStationTitle {
    color: #F5F5F7;
    font-size: 26px;
    font-weight: 700;
}

QLabel#radioTime {
    color: #6E6E78;
    font-size: 11px;
    padding-bottom: 2px;
}

QLabel#radioBitrate {
    color: #8C8C96;
    font-size: 13px;
}

QLabel#likesTotal {
    color: #8C8C96;
    font-size: 12px;
}

QPushButton#refreshWaveButton {
    background: #1B1B23;
    color: #EDEDF2;
    border: 1px solid #32323E;
    border-radius: 14px;
    padding: 5px 14px;
    font-size: 12px;
}

QPushButton#refreshWaveButton:hover {
    background: #FFDB4D;
    color: #0A0A0D;
    border-color: #FFDB4D;
}

QLabel#slowLoadHint {
    color: #8C8C96;
    font-size: 12px;
}

QSlider#radioSeek::groove:horizontal {
    height: 8px;
    background: #45454F;
    border-radius: 4px;
}

QSlider#radioSeek::sub-page:horizontal {
    background: #FFDB4D;
    border-radius: 4px;
}

QSlider#radioSeek::add-page:horizontal {
    background: #45454F;
    border-radius: 4px;
}

QSlider#radioSeek::handle:horizontal {
    width: 16px;
    height: 16px;
    margin: -4px 0;
    border-radius: 8px;
    background: #FFFFFF;
}

QSlider#volumeSeek::groove:vertical {
    width: 8px;
    background: #45454F;
    border-radius: 4px;
}

QSlider#volumeSeek::sub-page:vertical {
    background: #45454F;
    border-radius: 4px;
}

QSlider#volumeSeek::add-page:vertical {
    background: #FFDB4D;
    border-radius: 4px;
}

QSlider#volumeSeek::handle:vertical {
    width: 16px;
    height: 16px;
    margin: 0 -4px;
    border-radius: 8px;
    background: #FFFFFF;
}

QLabel#seekHover {
    background: rgba(24, 24, 32, 245);
    border: 1px solid #32323E;
    border-radius: 6px;
    color: #F2F2F5;
    font-size: 11px;
    padding: 2px 7px;
}

QLabel#radioTitle {
    font-size: 27px;
    font-weight: 700;
    color: #F5F5F7;
}

QLabel#radioArtist {
    color: #8C8C96;
    font-size: 13px;
}

QPushButton#pillButton {
    background: #12121A;
    border: 1px solid #262631;
    border-radius: 14px;
    padding: 4px 14px;
    color: #B9B9C3;
    font-size: 11px;
    font-weight: 600;
}

QPushButton#pillButton:hover {
    border-color: #3A3A46;
    color: #FFFFFF;
}

QMenu {
    background: #1A1A1A;
    border: 1px solid #343434;
    border-radius: 12px;
    padding: 6px;
}

QMenu::item {
    padding: 8px 34px 8px 14px;
    border-radius: 8px;
    color: #DCDCDC;
    font-size: 12.5px;
}

QMenu::item:selected {
    background: #FFDB4D;
    color: #0A0A0D;
}

QMenu::item:checked {
    background: transparent;
    color: #FFDB6A;
    font-weight: 700;
}

QMenu::item:selected:checked {
    background: transparent;
    color: #FFDB6A;
    font-weight: 700;
}

QMenu::item:disabled {
    color: #7A7A7A;
}

QMenu::indicator {
    width: 0;
    height: 0;
}

QMenu::separator {
    height: 1px;
    background: #343434;
    margin: 6px 10px;
}

QWidget#profileMenuHeader {
    background: transparent;
}

QLabel#profileMenuName {
    color: #EDEDF2;
    font-size: 13px;
    font-weight: 700;
}

QLabel#profileMenuEmail {
    color: #9A9AA4;
    font-size: 11.5px;
}

QLabel#profileMenuPlus {
    color: #7A7A7A;
    font-size: 11.5px;
}

QFrame#soundPopup {
    background: #1A1A1A;
    border: 1px solid #343434;
    border-radius: 12px;
}

QLabel#soundPopupHeader {
    color: #8C8C96;
    font-size: 12.5px;
    font-weight: 700;
    padding: 6px 12px 4px 12px;
}

QFrame#soundPopupSep {
    background: #343434;
    border: none;
}

QPushButton#soundPopupItem {
    background: transparent;
    border: none;
    border-radius: 8px;
    color: #DCDCDC;
    font-size: 12.5px;
    text-align: left;
    padding: 7px 14px;
}

QPushButton#soundPopupItem:hover {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#soundPopupItem[active="true"] {
    color: #FFDB4D;
    font-weight: 700;
}

QPushButton#soundPopupItem[active="true"]:hover {
    background: transparent;
    color: #FFDB4D;
}

QPushButton#soundPopupItem:disabled {
    background: transparent;
    color: #6A6A74;
}

QFrame#timerPanel {
    background: #1A1A1A;
    border: 1px solid #343434;
    border-radius: 16px;
}

QScrollArea#timerScroll {
    background: transparent;
    border: none;
}

QScrollArea#timerScroll > QWidget {
    background: transparent;
}

QWidget#timerScrollContent {
    background: transparent;
}

QScrollArea#timerScroll QScrollBar:vertical {
    width: 11px;
    margin: 48px 6px 18px 0;
    background: transparent;
    border: none;
}

QScrollArea#timerScroll QScrollBar::handle:vertical {
    min-height: 48px;
    border-radius: 10px;
}

QScrollArea#timerScroll QScrollBar::handle:vertical:disabled {
    background: transparent;
}

QLabel#timerTitle {
    color: #F2F2F5;
    font-size: 26px;
    font-weight: 700;
}

QLabel#timerUnit {
    color: #8C8C96;
    font-size: 14px;
}

QPushButton#timerClose {
    background: transparent;
    border: none;
    color: #8C8C96;
    font-size: 18px;
    border-radius: 13px;
}

QPushButton#timerClose:hover {
    background: #23232E;
    color: #FFFFFF;
}

QPushButton#timerMode {
    background: transparent;
    border: 1px solid #2E2E3A;
    border-radius: 16px;
    color: #C9C9D2;
    font-size: 13px;
    padding: 7px 20px;
}

QPushButton#timerMode[active="true"] {
    background: #FFDB4D;
    border-color: #FFDB4D;
    color: #0A0A0D;
    font-weight: 700;
}

QLabel#timerHint {
    color: #F2F2F5;
    font-size: 17px;
    font-weight: 700;
    padding: 2px 0;
}

QPushButton#timerAction {
    background: transparent;
    border: none;
    border-radius: 10px;
    color: #DCDCE2;
    font-size: 13.5px;
    text-align: center;
    padding: 7px 12px;
}

QPushButton#timerAction:hover {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#timerAction[active="true"] {
    color: #FFDB4D;
    font-weight: 700;
}

QPushButton#timerAction[active="true"]:hover {
    color: #0A0A0D;
}

QLabel#timerStatus {
    color: #FFDB4D;
    font-size: 16px;
    font-weight: 700;
}

QPushButton#timerStart {
    background: #FFDB4D;
    border: none;
    border-radius: 16px;
    color: #0A0A0D;
    font-size: 14px;
    font-weight: 700;
    padding: 9px 18px;
}

QPushButton#timerStart:hover {
    background: #FFE57A;
}

QPushButton#timerCancel {
    background: transparent;
    border: 1px solid #3A3A46;
    border-radius: 16px;
    color: #DCDCE2;
    font-size: 14px;
    padding: 9px 18px;
}

QPushButton#timerCancel:hover {
    border-color: #FFDB4D;
    color: #FFDB4D;
}

QFrame#playerBar {
    background: #101016;
    border: 1px solid #1E1E27;
    border-radius: 16px;
}

QLabel#playerTitle {
    font-size: 13.5px;
    font-weight: 600;
}

QLabel#playerMeta {
    color: #83838D;
    font-size: 12px;
}

QLabel#timeLabel {
    color: #6A6A74;
    font-size: 11px;
}

QLabel#emptyGlyph {
    color: #33333D;
    font-family: "Segoe UI Symbol";
    font-size: 42px;
}

QLabel#emptyTitle {
    color: #BEBEC7;
    font-size: 15px;
    font-weight: 600;
}

QLabel#emptySubtitle {
    color: #6E6E78;
    font-size: 12.5px;
}

QLabel#loadingLabel {
    color: #77777F;
    font-size: 13px;
}

QFrame#divider {
    background: #1A1A22;
    max-height: 1px;
    border: none;
}

QSlider::groove:horizontal {
    height: 4px;
    background: #262630;
    border-radius: 2px;
}

QSlider::sub-page:horizontal {
    background: #FFDB4D;
    border-radius: 2px;
}

QSlider::add-page:horizontal {
    background: #262630;
    border-radius: 2px;
}

QSlider::handle:horizontal {
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 6px;
    background: #FFFFFF;
}

QSlider::handle:horizontal:hover {
    background: #FFDB4D;
}

QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px 2px 2px 0;
}

QScrollBar::handle:vertical {
    background: #262630;
    border-radius: 999px;
    min-height: 38px;
}

QScrollBar::handle:vertical:hover {
    background: #353541;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}

QWidget#authPage {
    background: qradialgradient(
        cx: 0.5, cy: 0.12, radius: 1.05,
        fx: 0.5, fy: 0.12,
        stop: 0 #191408, stop: 0.55 #0C0C10, stop: 1 #000000
    );
}

QFrame#authCard {
    background: rgba(18, 18, 24, 235);
    border: 1px solid #22222C;
    border-radius: 22px;
}

QLabel#authLogo {
    background: transparent;
}

QLabel#authTitle {
    font-size: 30px;
    font-weight: 700;
}

QLabel#deviceCode {
    color: #FFDB4D;
    font-size: 32px;
    font-weight: 700;
    letter-spacing: 5px;
    padding: 4px 0 6px;
}

QLabel#authSubtitle {
    color: #9A9AA4;
    font-size: 13.5px;
}

QLabel#authHint {
    color: #6E6E78;
    font-size: 11.5px;
}

QLabel#authError {
    color: #FF7A7A;
    font-size: 12px;
}

QLabel#authFooter {
    color: #4E4E58;
    font-size: 11px;
}

QDialog {
    background: #0C0C10;
}

QLabel#dialogTitle {
    font-size: 19px;
    font-weight: 700;
}

QLabel#dialogHint {
    color: #8C8C96;
    font-size: 12.5px;
}

QLabel#codeLabel {
    background: #12121A;
    border: 1px solid #2A2A36;
    border-radius: 12px;
    color: #FFDB4D;
    font-family: "Consolas";
    font-size: 28px;
    font-weight: 700;
    letter-spacing: 4px;
    padding: 14px 12px;
}

QLabel#statusLabel {
    color: #8C8C96;
    font-size: 12px;
}

QLabel#statusLabel[error="true"] {
    color: #FF7A7A;
}

QDialog#settingsDialog {
    background: #0E0E0E;
}

QLabel#dialogTitle {
    color: #F2F2F2;
}

QLabel#dialogHint {
    color: #8E8E8E;
}

QPushButton#apiTab {
    background: transparent;
    border: 1px solid #333333;
    border-radius: 8px;
    color: #A8A8A8;
    font-size: 12.5px;
    font-weight: 600;
    padding: 6px 14px;
}

QPushButton#apiTab:hover {
    background: #232323;
    border-color: #404040;
    color: #F2F2F2;
}

QPushButton#apiTab:checked {
    background: #FFDB4D;
    border-color: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#applyAudioButton {
    background: #FFDB4D;
    border: none;
    border-radius: 8px;
    color: #0A0A0D;
    font-size: 12.5px;
    font-weight: 700;
    padding: 6px 14px;
}

QPushButton#applyAudioButton:hover {
    background: #FFE066;
}

QPushButton#applyAudioButton:pressed {
    background: #F0CB3C;
}

QPushButton#applyAudioButton:disabled {
    background: #33301D;
    color: #7C7A60;
}

QListWidget#deviceList {
    background: #101010;
    border: 1px solid #2E2E2E;
    border-radius: 10px;
    padding: 4px;
    outline: none;
}

QListWidget#deviceList::item {
    color: #E0E0E0;
    padding: 7px 10px;
    border-radius: 6px;
}

QListWidget#deviceList::item:hover {
    background: #232323;
}

QListWidget#deviceList::item:selected {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#settingsTab {
    background: transparent;
    border: none;
    border-radius: 10px;
    color: #9A9A9A;
    font-size: 13px;
    font-weight: 600;
    padding: 8px 18px;
}

QPushButton#settingsTab:hover {
    background: #262626;
    color: #F5F5F5;
}

QPushButton#settingsTab:checked {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#settingsTab:checked:hover {
    background: #FFE066;
    color: #0A0A0D;
}

QStackedWidget#settingsPages {
    background: transparent;
    border: none;
}

QScrollArea#settingsScroll {
    background: transparent;
    border: none;
}

QWidget#settingsScrollContent {
    background: transparent;
}

QFrame#settingsGroup {
    background: #171717;
    border: 1px solid #272727;
    border-radius: 14px;
}

QLabel#groupTitle {
    color: #EFEFEF;
    font-size: 14.5px;
    font-weight: 700;
}

QLabel#groupHint {
    color: #8E8E8E;
    font-size: 12px;
}

QLabel#fieldHint {
    color: #7E7E7E;
    font-size: 12px;
}

QCheckBox#settingsCheck,
QRadioButton#settingsRadio {
    color: #E6E6E6;
    spacing: 10px;
    font-size: 13px;
    padding: 2px 0;
}

QCheckBox#settingsCheck::indicator {
    width: 10px;
    height: 10px;
    border: 1px solid #3C3C3C;
    border-radius: 5px;
    background: #1E1E1E;
}

QCheckBox#settingsCheck::indicator:checked {
    border: 1px solid #FFDB4D;
    border-radius: 5px;
    background: #FFDB4D;
}

QCheckBox#settingsCheck:disabled {
    color: #6E6E6E;
}

QCheckBox#settingsCheck::indicator:disabled {
    border-color: #2A2A2A;
    background: #141414;
}

QCheckBox#settingsCheck::indicator:checked:disabled {
    border-color: #4A4320;
    background: #4A4320;
}

QRadioButton#settingsRadio::indicator {
    width: 10px;
    height: 10px;
    border: 1px solid #3C3C3C;
    border-radius: 5px;
    background: #1E1E1E;
}

QRadioButton#settingsRadio::indicator:checked {
    border: 1px solid #FFDB4D;
    border-radius: 5px;
    background: #FFDB4D;
}

QLabel#previewPath {
    color: #FFDB4D;
    font-family: "Consolas";
    font-size: 12.5px;
    background: #101010;
    border: 1px dashed #333333;
    border-radius: 8px;
    padding: 8px 10px;
}

QLineEdit#pathField,
QLineEdit#templateField {
    background: #101010;
    border: 1px solid #2E2E2E;
    border-radius: 8px;
    color: #EDEDED;
    padding: 8px 10px;
    font-family: "Consolas";
    font-size: 12.5px;
}

QLineEdit#pathField:focus,
QLineEdit#templateField:focus {
    border-color: #FFDB4D;
}

QPushButton#chipButton {
    background: #1E1E1E;
    border: 1px solid #333333;
    border-radius: 8px;
    color: #CFCFCF;
    font-family: "Consolas";
    font-size: 12px;
    padding: 5px 10px;
}

QPushButton#chipButton:hover {
    background: #FFDB4D;
    border-color: #FFDB4D;
    color: #0A0A0D;
}

QDialog#settingsDialog QPushButton#ghostButton {
    background: #1E1E1E;
    border: 1px solid #333333;
    color: #E0E0E0;
}

QDialog#settingsDialog QPushButton#ghostButton:hover {
    background: #2A2A2A;
    border-color: #444444;
    color: #FFFFFF;
}

QComboBox#deviceCombo {
    background: #101010;
    border: 1px solid #2E2E2E;
    border-radius: 8px;
    color: #EDEDED;
    padding: 8px 10px;
    min-height: 20px;
}

QComboBox#deviceCombo:focus {
    border-color: #FFDB4D;
}

QComboBox#deviceCombo::drop-down {
    border: none;
    width: 26px;
}

QComboBox#deviceCombo QAbstractItemView {
    background: #171717;
    border: 1px solid #2E2E2E;
    color: #EDEDED;
    selection-background-color: #FFDB4D;
    selection-color: #0A0A0D;
    padding: 4px;
    outline: none;
}

QDialog#settingsDialog QScrollBar:vertical {
    background: transparent;
    width: 12px;
    margin: 2px 2px 2px 0;
}

QDialog#settingsDialog QScrollBar::handle:vertical {
    background: #3A3A3A;
    border-radius: 6px;
    min-height: 40px;
}

QDialog#settingsDialog QScrollBar::handle:vertical:hover {
    background: #4A4A4A;
}

QDialog#settingsDialog QScrollBar::add-line:vertical,
QDialog#settingsDialog QScrollBar::sub-line:vertical {
    height: 0;
}

QDialog#settingsDialog QScrollBar::add-page:vertical,
QDialog#settingsDialog QScrollBar::sub-page:vertical {
    background: transparent;
}

QFrame#webFooter {
    background: #0C0C10;
    border-top: 1px solid #1E1E27;
}

QLineEdit {
    background: #12121A;
    border: 1px solid #2A2A36;
    border-radius: 8px;
    padding: 8px 10px;
    color: #F2F2F5;
    selection-background-color: #FFDB4D;
    selection-color: #0A0A0D;
}

QLineEdit:focus {
    border-color: #FFDB4D;
}

QProgressBar#thinProgress {
    background: #1E1E27;
    border: none;
    border-radius: 2px;
    max-height: 4px;
}

QProgressBar#thinProgress::chunk {
    background: #FFDB4D;
    border-radius: 2px;
}

QLabel#toast {
    background: transparent;
    border: none;
    color: #E8E8EE;
    font-size: 12px;
    font-weight: 600;
    padding: 6px 14px;
}

QLabel#toast[error="true"] {
    background: transparent;
    color: #FFB3B3;
}

QLabel#waveTip {
    background: rgba(26, 26, 34, 235);
    color: #E8E8EE;
    border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 12px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}

QLabel#downloadIndicatorLabel {
    background: transparent;
    color: #F2F2F5;
    font-size: 12px;
    font-weight: 600;
}

QToolTip {
    background: rgba(26, 26, 34, 242);
    color: #E8E8EE;
    border: 1px solid rgba(255, 255, 255, 34);
    border-radius: 12px;
    padding: 7px 12px;
    font-size: 12px;
    font-weight: normal;
}

QScrollBar:vertical {
    width: 10px;
    background: transparent;
    border: none;
    margin: 2px 2px 2px 0;
}

QScrollBar::handle:vertical {
    background: #2E2E38;
    border-radius: 999px;
    min-height: 38px;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
    width: 0;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}

QListWidget#deviceList QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 4px 3px 4px 0;
    border: none;
}

QListWidget#deviceList QScrollBar::handle:vertical {
    background: #3C3C3C;
    border-radius: 5px;
    min-height: 28px;
}

QListWidget#deviceList QScrollBar::handle:vertical:hover {
    background: #4C4C4C;
}

QListWidget#deviceList QScrollBar::add-line:vertical,
QListWidget#deviceList QScrollBar::sub-line:vertical {
    height: 0;
    width: 0;
}

QListWidget#deviceList QScrollBar::add-page:vertical,
QListWidget#deviceList QScrollBar::sub-page:vertical {
    background: transparent;
}
"""

LIGHT_OVERRIDES = """
QWidget {
    color: #17171C;
}

QListWidget {
    background: #F3F3F7;
}

QMainWindow {
    background: #F3F3F7;
}

QWidget#root {
    background: #F3F3F7;
}

QWidget#radioPage {
    background: #F3F3F7;
}

QFrame#likesOverlay {
    background: #F3F3F7;
}

QFrame#diskOverlay {
    background: #F3F3F7;
}

QLabel#diskTitle {
    color: #17171C;
    font-size: 22px;
    font-weight: 700;
}

QLabel#diskHint {
    color: #5A5A64;
    font-size: 13px;
}

QWidget#diskPage {
    background: transparent;
}

QLabel#diskHeaderTitle {
    color: #17171C;
    font-size: 20px;
    font-weight: 700;
}

QLabel#diskHeaderPath {
    color: #5A5A64;
    font-size: 11.5px;
}

QLabel#diskEmptyTitle {
    color: #17171C;
    font-size: 18px;
    font-weight: 700;
}

QLabel#diskEmptyHint {
    color: #5A5A64;
    font-size: 12.5px;
}

QWidget#diskTile {
    background: transparent;
    border-radius: 14px;
}

QWidget#diskTile:hover {
    background: rgba(0, 0, 0, 16);
}

QFrame#diskFolderCover {
    background: #FFFFFF;
    border-radius: 12px;
}

QLabel#diskTileTitle {
    color: #17171C;
    font-size: 13px;
    font-weight: 600;
}

QLabel#diskTileMeta {
    color: #5A5A64;
    font-size: 11.5px;
}

QProgressBar#diskProgress {
    background: #E6E6EE;
    border: none;
    border-radius: 4px;
}

QProgressBar#diskProgress::chunk {
    background: #FFDB4D;
    border-radius: 4px;
}

QScrollArea#diskScroll {
    border: none;
}

QFrame#albumOverlay {
    background: #F3F3F7;
}

QScrollArea#albumScroll {
    background: transparent;
    border: none;
}

QScrollArea#albumScroll > QWidget {
    background: transparent;
}

QWidget#albumScrollContent {
    background: transparent;
}

QLabel#albumTitle {
    color: #16161A;
    font-size: 30px;
    font-weight: 700;
}

QLabel#albumArtist {
    color: #3A3A44;
    font-size: 16px;
    font-weight: 600;
}

QLabel#albumMeta {
    color: #5A5A64;
    font-size: 13px;
}

QFrame#albumsOverlay {
    background: #F3F3F7;
}

QFrame#searchOverlay {
    background: #F3F3F7;
}

QLineEdit#echoSearch {
    background: #FFFFFF;
    color: #17171C;
    border: 1px solid #D4D4DE;
    border-radius: 22px;
    padding: 0 18px;
    font-size: 16px;
    selection-background-color: #FFDB4D;
    selection-color: #0A0A0D;
}

QLineEdit#echoSearch:hover {
    border-color: #BEBECB;
}

QLineEdit#echoSearch:focus {
    border: 2px solid #E58A1F;
    background: #FFFFFF;
}

QLineEdit#localSearch {
    background: #F7F7FA;
    color: #1A1A1F;
    border: 1px solid #DCDCE4;
    border-radius: 18px;
    padding: 0 14px;
    font-size: 12px;
    selection-background-color: #E58A1F;
    selection-color: #FFFFFF;
}

QLineEdit#localSearch:hover {
    border-color: #CACAD4;
}

QLineEdit#localSearch:focus {
    border-color: #E58A1F;
    background: #FFFFFF;
}

QLineEdit#genreFilter {
    background: #FFFFFF;
    color: #17171C;
    border: 1px solid #DCDCE4;
    border-radius: 8px;
    padding: 0 10px;
    font-size: 12px;
}

QListWidget#echoGenres::item {
    border-radius: 8px;
    padding: 7px 10px;
    color: #17171C;
}

QListWidget#echoGenres::item:hover {
    background: #E8E8EE;
}

QPushButton#genreCollapseButton {
    background: #FFFFFF;
    color: #17171C;
    border: 1px solid #DCDCE4;
    border-radius: 8px;
    font-size: 17px;
}

QPushButton#genreCollapseButton:hover {
    background: #E8E8EE;
    color: #B57E00;
}

QScrollArea#echoPlaylistsScroll,
QScrollArea#echoTrackTilesScroll {
    border: none;
}

QScrollArea#echoHomeScroll,
QScrollArea#echoRailScroll {
    background: transparent;
    border: none;
}

QScrollArea#echoHomeScroll > QWidget,
QScrollArea#echoRailScroll > QWidget {
    background: transparent;
}

QWidget#echoHomeContent,
QWidget#echoRailContent,
QWidget#echoCategoryChips,
QWidget#echoCategoryStrip,
QWidget#echoSearchView,
QWidget#echoCategoryView,
QWidget#echoPlaylistView {
    background: transparent;
}

QLabel#echoHomeStatus {
    color: #8C8C96;
    font-size: 13px;
    padding: 22px 4px;
}

QLabel#echoSectionTitle {
    color: #F2F2F5;
    font-size: 24px;
    font-weight: 700;
    padding: 0;
}

QWidget#echoHeroCard {
    background: #14141B;
    border-radius: 20px;
}

QLabel#echoHeroEyebrow {
    color: #FFDB4D;
    font-size: 10px;
    font-weight: 700;
}

QLabel#echoHeroTitle {
    color: #F7F7FA;
    font-size: 30px;
    font-weight: 700;
}

QLabel#echoHeroSubtitle {
    color: #C9C9D2;
    font-size: 14px;
    font-weight: 600;
}

QLabel#echoHeroMeta {
    color: #8C8C96;
    font-size: 12px;
}

QLabel#echoHeroAction {
    background: #FFDB4D;
    color: #0A0A0D;
    border-radius: 15px;
    padding: 0 18px;
    font-size: 12px;
    font-weight: 700;
}

QPushButton#echoChip {
    background: #14141B;
    color: #D7D7DE;
    border: none;
    border-radius: 16px;
    padding: 0 16px;
    font-size: 12px;
}

QPushButton#echoChip:hover {
    background: #1F1F28;
    color: #FFFFFF;
}

QPushButton#echoChip:checked {
    background: #FFDB4D;
    color: #0A0A0D;
    font-weight: 600;
}

QScrollArea#albumsScroll {
    border: none;
}

QLabel#albumsTitle {
    color: #16161A;
    font-size: 28px;
    font-weight: 700;
}

QLabel#bookmarksSection {
    color: #16161A;
    font-size: 20px;
    font-weight: 700;
}

QLabel#albumCardTitle {
    color: #1A1A1F;
    font-size: 13.5px;
    font-weight: 600;
}

QLabel#albumCardTitle[current="true"] {
    color: #17171C;
}

QLabel#albumCardMeta {
    color: #5A5A64;
    font-size: 12px;
}

QWidget#albumCard {
    background: transparent;
    border-radius: 12px;
}

QWidget#albumCard:hover {
    background: #E2E2EC;
}

QWidget#albumCard[active="true"] {
    background: #E2E2EC;
}

QWidget#trackCoverCard {
    background: transparent;
    border-radius: 12px;
}

QWidget#trackCoverCard:hover {
    background: #E2E2EC;
}

QWidget#trackCoverCard[current="true"] {
    background: #FFE45C;
}

QWidget#webLoginPage {
    background: #F3F3F7;
}

QLabel#radioStationTitle,
QLabel#radioTitle {
    color: #16161A;
}

QLabel#radioArtist,
QLabel#radioTime {
    color: #4E4E5A;
}

QLabel#radioTime {
    padding-bottom: 2px;
}

QLabel#radioBitrate {
    color: #4E4E5A;
}

QLabel#likesTotal {
    color: #5A5A64;
    font-size: 12px;
}

QPushButton#refreshWaveButton {
    background: #FFFFFF;
    color: #2A2A32;
    border: 1px solid #DCDCE4;
    border-radius: 14px;
    padding: 5px 14px;
    font-size: 12px;
}

QPushButton#refreshWaveButton:hover {
    background: #FFDB4D;
    color: #0A0A0D;
    border-color: #FFDB4D;
}

QLabel#slowLoadHint {
    color: #5A5A64;
    font-size: 12px;
}

QToolButton#iconButton {
    color: #5A5A64;
}

QToolButton#iconButton:hover {
    background: #FFF3B0;
    color: #111114;
}

QToolButton#iconButton:checked {
    color: #A88100;
    background: #FFF3B0;
}

QPushButton#ghostButton {
    background: #FFFFFF;
    color: #2A2A32;
    border: 1px solid #DCDCE4;
}

QPushButton#ghostButton:hover {
    background: #FFF3B0;
    border-color: #D6C673;
    color: #111114;
}

QPushButton#dangerButton {
    background: #FFF0F0;
    color: #A03030;
    border: 1px solid #E0B4B4;
    border-radius: 10px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#dangerButton:hover {
    background: #FFE3E3;
    border-color: #D98C8C;
    color: #8A1F1F;
}

QPushButton#dangerButton:pressed {
    background: #FFD7D7;
}

QLabel#dataSize {
    color: #5A5A64;
    font-size: 12px;
}

QLabel#accountName {
    color: #17171C;
    font-size: 22px;
    font-weight: 700;
}

QLabel#accountEmail {
    color: #5A5A64;
    font-size: 13px;
}

QLabel#accountStatus {
    color: #6E6E78;
    font-size: 12px;
}

QLabel#accountBadge {
    background: #FFE066;
    color: #3A3000;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}

QLabel#groupTitle:disabled {
    color: #A8A8B0;
}

QLabel#groupHint:disabled {
    color: #B8B8C0;
}

QLabel#accountAccessName {
    color: #17171C;
    font-size: 13px;
    font-weight: 600;
}

QLabel#accountAccessStatus {
    font-size: 12px;
    font-weight: 600;
}

QLabel#accountAccessStatus[available="true"] {
    color: #1F8A4C;
}

QLabel#accountAccessStatus[available="false"] {
    color: #8A8A94;
}

QPushButton#settingsTab:disabled {
    color: #A8A8B0;
}

QPushButton#linkButton {
    color: #4B4B55;
}

QPushButton#linkButton:hover {
    color: #8A6D00;
}

QPushButton#pillButton {
    background: #FFFFFF;
    color: #3A3A42;
    border: 1px solid #DCDCE4;
}

QPushButton#pillButton:hover {
    background: #FFF3B0;
    border-color: #D6C673;
}

QMenu {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    border-radius: 12px;
    padding: 6px;
}

QMenu::item {
    padding: 8px 34px 8px 14px;
    border-radius: 8px;
    color: #2A2A32;
    font-size: 12.5px;
}

QMenu::item:selected {
    background: #FFDB4D;
    color: #0A0A0D;
}

QMenu::item:checked {
    background: transparent;
    color: #B57E00;
    font-weight: 700;
}

QMenu::item:selected:checked {
    background: transparent;
    color: #B57E00;
    font-weight: 700;
}

QMenu::item:disabled {
    color: #8A8A94;
}

QMenu::indicator {
    width: 0;
    height: 0;
}

QMenu::separator {
    height: 1px;
    background: #E0E0E8;
    margin: 6px 10px;
}

QWidget#profileMenuHeader {
    background: transparent;
}

QLabel#profileMenuName {
    color: #1A1A1F;
    font-size: 13px;
    font-weight: 700;
}

QLabel#profileMenuEmail {
    color: #5A5A64;
    font-size: 11.5px;
}

QLabel#profileMenuPlus {
    color: #8A8A94;
    font-size: 11.5px;
}

QFrame#soundPopup {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    border-radius: 12px;
}

QLabel#soundPopupHeader {
    color: #4E4E5A;
    font-size: 12.5px;
    font-weight: 700;
    padding: 6px 12px 4px 12px;
}

QFrame#soundPopupSep {
    background: #E0E0E8;
    border: none;
}

QPushButton#soundPopupItem {
    background: transparent;
    border: none;
    border-radius: 8px;
    color: #2A2A32;
    font-size: 12.5px;
    text-align: left;
    padding: 7px 14px;
}

QPushButton#soundPopupItem:hover {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#soundPopupItem[active="true"] {
    color: #E58A1F;
    font-weight: 700;
}

QPushButton#soundPopupItem[active="true"]:hover {
    background: transparent;
    color: #E58A1F;
}

QPushButton#soundPopupItem:disabled {
    background: transparent;
    color: #9A9AA4;
}

QFrame#timerPanel {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    border-radius: 16px;
}

QLabel#timerTitle {
    color: #17171C;
    font-size: 26px;
    font-weight: 700;
}

QLabel#timerUnit {
    color: #8A8A94;
    font-size: 14px;
}

QPushButton#timerClose {
    background: transparent;
    border: none;
    color: #6E6E78;
    font-size: 18px;
    border-radius: 13px;
}

QPushButton#timerClose:hover {
    background: #EDEDF2;
    color: #17171C;
}

QPushButton#timerMode {
    background: transparent;
    border: 1px solid #DCDCE4;
    border-radius: 16px;
    color: #3A3A42;
    font-size: 13px;
    padding: 7px 20px;
}

QPushButton#timerMode[active="true"] {
    background: #FFDB4D;
    border-color: #FFDB4D;
    color: #0A0A0D;
    font-weight: 700;
}

QLabel#timerHint {
    color: #17171C;
    font-size: 17px;
    font-weight: 700;
    padding: 2px 0;
}

QPushButton#timerAction {
    background: transparent;
    border: none;
    border-radius: 10px;
    color: #2A2A32;
    font-size: 13.5px;
    text-align: center;
    padding: 7px 12px;
}

QPushButton#timerAction:hover {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#timerAction[active="true"] {
    color: #F0B400;
    font-weight: 700;
}

QPushButton#timerAction[active="true"]:hover {
    color: #0A0A0D;
}

QLabel#timerStatus {
    color: #F0B400;
    font-size: 16px;
    font-weight: 700;
}

QPushButton#timerStart {
    background: #FFDB4D;
    border: none;
    border-radius: 16px;
    color: #0A0A0D;
    font-size: 14px;
    font-weight: 700;
    padding: 9px 18px;
}

QPushButton#timerStart:hover {
    background: #FFE066;
}

QPushButton#timerCancel {
    background: transparent;
    border: 1px solid #DCDCE4;
    border-radius: 16px;
    color: #3A3A42;
    font-size: 14px;
    padding: 9px 18px;
}

QPushButton#timerCancel:hover {
    border-color: #F0B400;
    color: #B57E00;
}

QToolTip {
    background: rgba(255, 255, 255, 246);
    color: #222228;
    border: 1px solid rgba(0, 0, 0, 24);
    border-radius: 12px;
    padding: 7px 12px;
    font-size: 12px;
    font-weight: normal;
}

QLabel#toast {
    background: transparent;
    border: none;
    color: #222228;
    font-size: 12px;
    font-weight: 600;
    padding: 6px 14px;
}

QLabel#toast[error="true"] {
    background: transparent;
    color: #B03040;
}

QLabel#waveTip {
    background: rgba(255, 255, 255, 246);
    color: #222228;
    border: 1px solid rgba(0, 0, 0, 22);
    border-radius: 12px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}

QLabel#downloadIndicatorLabel {
    background: transparent;
    color: #1A1A1F;
    font-size: 12px;
    font-weight: 600;
}

QWidget#authPage {
    background: qradialgradient(
        cx: 0.5, cy: 0.12, radius: 1.05,
        fx: 0.5, fy: 0.12,
        stop: 0 #FFF6CF, stop: 0.55 #F8F8FC, stop: 1 #F0F0F5
    );
}

QFrame#authCard {
    background: #FFFFFF;
    border: 1px solid #E0E0E8;
}

QLabel#authTitle {
    color: #16161A;
}

QLabel#deviceCode {
    color: #B57E00;
    font-size: 32px;
    font-weight: 700;
    letter-spacing: 5px;
    padding: 4px 0 6px;
}

QLabel#authSubtitle {
    color: #5A5A64;
}

QLabel#authHint {
    color: #8A8A94;
}

QLabel#authError {
    color: #C04050;
}

QLabel#authFooter {
    color: #9A9AA4;
}

QDialog {
    background: #F7F7FA;
}

QLabel#dialogTitle {
    color: #16161A;
}

QLabel#dialogHint,
QLabel#statusLabel {
    color: #5A5A64;
}

QPushButton#apiTab {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    border-radius: 8px;
    color: #5A5A64;
    font-size: 12.5px;
    font-weight: 600;
    padding: 6px 14px;
}

QPushButton#apiTab:hover {
    background: #FFF3B0;
    border-color: #D6C673;
    color: #16161A;
}

QPushButton#apiTab:checked {
    background: #FFDB4D;
    border-color: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#applyAudioButton {
    background: #FFDB4D;
    border: none;
    border-radius: 8px;
    color: #0A0A0D;
    font-size: 12.5px;
    font-weight: 700;
    padding: 6px 14px;
}

QPushButton#applyAudioButton:hover {
    background: #FFE066;
}

QPushButton#applyAudioButton:pressed {
    background: #F0CB3C;
}

QPushButton#applyAudioButton:disabled {
    background: #EDEDF2;
    color: #9A9AA4;
}

QListWidget#deviceList {
    background: #FFFFFF;
    border: 1px solid #D8D8E0;
    border-radius: 10px;
    padding: 4px;
    outline: none;
}

QListWidget#deviceList::item {
    color: #24242A;
    padding: 7px 10px;
    border-radius: 6px;
}

QListWidget#deviceList::item:hover {
    background: #F0F0F4;
}

QListWidget#deviceList::item:selected {
    background: #FFDB4D;
    color: #0A0A0D;
}

QDialog#settingsDialog {
    background: #F7F7FA;
}

QPushButton#settingsTab {
    background: transparent;
    border: none;
    border-radius: 10px;
    color: #5A5A64;
    font-size: 13px;
    font-weight: 600;
    padding: 8px 18px;
}

QPushButton#settingsTab:hover {
    background: #EAEAEA;
    color: #16161A;
}

QPushButton#settingsTab:checked {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#settingsTab:checked:hover {
    background: #FFE066;
    color: #0A0A0D;
}

QStackedWidget#settingsPages {
    background: transparent;
    border: none;
}

QScrollArea#settingsScroll {
    background: transparent;
    border: none;
}

QWidget#settingsScrollContent {
    background: transparent;
}

QFrame#settingsGroup {
    background: #FFFFFF;
    border: 1px solid #E0E0E8;
    border-radius: 14px;
}

QLabel#groupTitle {
    color: #16161A;
    font-size: 14.5px;
    font-weight: 700;
}

QLabel#groupHint {
    color: #5A5A64;
    font-size: 12px;
}

QLabel#fieldHint {
    color: #6E6E78;
    font-size: 12px;
}

QCheckBox#settingsCheck,
QRadioButton#settingsRadio {
    color: #1A1A1F;
    spacing: 10px;
    font-size: 13px;
    padding: 2px 0;
}

QCheckBox#settingsCheck::indicator {
    width: 10px;
    height: 10px;
    border: 1px solid #C6C6C6;
    border-radius: 5px;
    background: #FFFFFF;
}

QCheckBox#settingsCheck::indicator:checked {
    border: 1px solid #E0B800;
    border-radius: 5px;
    background: #FFDB4D;
}

QCheckBox#settingsCheck:disabled {
    color: #9A9AA4;
}

QCheckBox#settingsCheck::indicator:disabled {
    border-color: #E0E0E0;
    background: #F2F2F2;
}

QCheckBox#settingsCheck::indicator:checked:disabled {
    border-color: #E8D98A;
    background: #E8D98A;
}

QRadioButton#settingsRadio::indicator {
    width: 10px;
    height: 10px;
    border: 1px solid #C6C6C6;
    border-radius: 5px;
    background: #FFFFFF;
}

QRadioButton#settingsRadio::indicator:checked {
    border: 1px solid #E0B800;
    border-radius: 5px;
    background: #FFDB4D;
}

QLabel#previewPath {
    color: #8A6D00;
    font-family: "Consolas";
    font-size: 12.5px;
    background: #FFFDF3;
    border: 1px dashed #D6C673;
    border-radius: 8px;
    padding: 8px 10px;
}

QLineEdit#pathField,
QLineEdit#templateField {
    background: #FFFFFF;
    border: 1px solid #D8D8E0;
    border-radius: 8px;
    color: #17171C;
    padding: 8px 10px;
    font-family: "Consolas";
    font-size: 12.5px;
}

QLineEdit#pathField:focus,
QLineEdit#templateField:focus {
    border-color: #C9A800;
}

QDialog#settingsDialog QPushButton#ghostButton {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    color: #2A2A32;
}

QDialog#settingsDialog QPushButton#ghostButton:hover {
    background: #FFF3B0;
    border-color: #D6C673;
    color: #111114;
}

QDialog#settingsDialog QScrollBar:vertical {
    background: transparent;
    width: 12px;
    margin: 2px 2px 2px 0;
}

QDialog#settingsDialog QScrollBar::handle:vertical {
    background: #C6C6C6;
    border-radius: 6px;
    min-height: 40px;
}

QDialog#settingsDialog QScrollBar::handle:vertical:hover {
    background: #B2B2B2;
}

QDialog#settingsDialog QScrollBar::add-line:vertical,
QDialog#settingsDialog QScrollBar::sub-line:vertical {
    height: 0;
}

QDialog#settingsDialog QScrollBar::add-page:vertical,
QDialog#settingsDialog QScrollBar::sub-page:vertical {
    background: transparent;
}

QPushButton#chipButton {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    border-radius: 8px;
    color: #3A3A42;
    font-family: "Consolas";
    font-size: 12px;
    padding: 5px 10px;
}

QPushButton#chipButton:hover {
    background: #FFDB4D;
    border-color: #FFDB4D;
    color: #0A0A0D;
}

QComboBox#deviceCombo {
    background: #FFFFFF;
    border: 1px solid #D8D8E0;
    border-radius: 8px;
    color: #17171C;
    padding: 8px 10px;
    min-height: 20px;
}

QComboBox#deviceCombo:focus {
    border-color: #C9A800;
}

QComboBox#deviceCombo::drop-down {
    border: none;
    width: 26px;
}

QComboBox#deviceCombo QAbstractItemView {
    background: #FFFFFF;
    border: 1px solid #D8D8E0;
    color: #1A1A1F;
    selection-background-color: #FFDB4D;
    selection-color: #0A0A0D;
    padding: 4px;
    outline: none;
}


QLabel#statusLabel[error="true"] {
    color: #C04050;
}

QFrame#webFooter {
    background: #F7F7FA;
    border-top: 1px solid #E0E0E8;
}

QLineEdit {
    background: #FFFFFF;
    color: #17171C;
    border: 1px solid #D8D8E0;
    selection-background-color: #FFDB4D;
    selection-color: #111114;
}

QLineEdit:focus {
    border-color: #C9A800;
}

QFrame#playerBar {
    background: #FFFFFF;
    border: 1px solid #E0E0E8;
}

QLabel#playerTitle {
    color: #16161A;
}

QLabel#playerMeta,
QLabel#timeLabel {
    color: #74747E;
}

QLabel#pageTitle {
    color: #16161A;
}

QLabel#pageSubtitle {
    color: #6E6E78;
}

QWidget#trackRow[current="true"] {
    background: #FFE45C;
}

QLabel#trackTitle {
    color: #1A1A1F;
}

QLabel#trackTitle[current="true"] {
    color: #1A1A1F;
}

QLabel#trackMeta,
QLabel#trackDuration {
    color: #6E6E78;
}

QSlider::groove:horizontal {
    background: #DCDCE4;
}

QSlider::sub-page:horizontal {
    background: #C9A800;
}

QSlider::handle:horizontal {
    background: #3A3A42;
}

QSlider#radioSeek::groove:horizontal {
    background: #B8B8C2;
}

QSlider#radioSeek::sub-page:horizontal {
    background: #FFDB4D;
}

QSlider#radioSeek::add-page:horizontal {
    background: #B8B8C2;
}

QSlider#radioSeek::handle:horizontal {
    background: #3A3A42;
}

QSlider#volumeSeek::groove:vertical {
    width: 8px;
    background: #B8B8C2;
    border-radius: 4px;
}

QSlider#volumeSeek::sub-page:vertical {
    background: #B8B8C2;
    border-radius: 4px;
}

QSlider#volumeSeek::add-page:vertical {
    background: #FFDB4D;
    border-radius: 4px;
}

QSlider#volumeSeek::handle:vertical {
    width: 16px;
    height: 16px;
    margin: 0 -4px;
    border-radius: 8px;
    background: #3A3A42;
}

QLabel#seekHover {
    background: #FFFFFF;
    border: 1px solid #DCDCE4;
    color: #222228;
}

QProgressBar#thinProgress {
    background: #E4E4EA;
}

QScrollBar::handle:vertical {
    background: #D0D0D8;
    border-radius: 999px;
    min-height: 38px;
}

QScrollBar::handle:vertical:hover {
    background: #BEBEC8;
}

QScrollBar:vertical {
    width: 10px;
    background: transparent;
    border: none;
    margin: 2px 2px 2px 0;
}

QScrollBar::handle:vertical {
    background: #C6C6D0;
    border-radius: 999px;
    min-height: 38px;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
    width: 0;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}

QListWidget#deviceList QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 4px 3px 4px 0;
    border: none;
}

QLabel#echoHomeStatus {
    color: #5A5A64;
}

QLabel#echoSectionTitle {
    color: #16161A;
}

QWidget#echoHeroCard {
    background: #FFFFFF;
    border: 1px solid #E3E3EA;
}

QLabel#echoHeroEyebrow {
    color: #B57E00;
}

QLabel#echoHeroTitle {
    color: #111116;
}

QLabel#echoHeroSubtitle {
    color: #3A3A44;
}

QLabel#echoHeroMeta {
    color: #5A5A64;
}

QLabel#echoHeroAction {
    background: #FFDB4D;
    color: #0A0A0D;
}

QPushButton#echoChip {
    background: #FFFFFF;
    color: #3A3A44;
    border: 1px solid #E1E1E9;
}

QPushButton#echoChip:hover {
    background: #EDEDF3;
    color: #111116;
}

QPushButton#echoChip:checked {
    background: #FFDB4D;
    color: #0A0A0D;
    border-color: #FFDB4D;
}

QListWidget#deviceList QScrollBar::handle:vertical {
    background: #C6C6C6;
    border-radius: 5px;
    min-height: 28px;
}

QListWidget#deviceList QScrollBar::handle:vertical:hover {
    background: #B2B2B2;
}

QListWidget#deviceList QScrollBar::add-line:vertical,
QListWidget#deviceList QScrollBar::sub-line:vertical {
    height: 0;
    width: 0;
}

QListWidget#deviceList QScrollBar::add-page:vertical,
QListWidget#deviceList QScrollBar::sub-page:vertical {
    background: transparent;
}
"""

_DARK_STYLESHEET = STYLE
_LIGHT_STYLESHEET = STYLE + LIGHT_OVERRIDES

_current_theme = "dark"


def current_theme() -> str:
    return _current_theme


def is_light() -> bool:
    return _current_theme == "light"


class NotificationToolTip(QLabel):
    """Единая стильная плашка для всех всплывающих подсказок."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.ToolTip)
        self.setObjectName("notificationToolTip")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setWordWrap(False)
        self.setContentsMargins(12, 7, 12, 7)
        font = QFont("Segoe UI")
        font.setPixelSize(12)
        font.setBold(False)
        self.setFont(font)
        self.setStyleSheet("background: transparent; border: none;")
        self.hide()

    def show_message(self, text: str, global_pos: QPoint) -> None:
        self.setText(text)
        color = "#222228" if is_light() else "#E8E8EE"
        self.setStyleSheet(
            f"background: transparent; border: none; color: {color}; font-weight: normal;"
        )
        self.adjustSize()
        self.resize(self.sizeHint())
        x = global_pos.x() + 14
        y = global_pos.y() + 18
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 4, min(x, geo.right() - self.width() - 4))
            y = max(geo.top() + 4, min(y, geo.bottom() - self.height() - 4))
        self.move(x, y)
        self.show()
        self.raise_()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        if light:
            background = QColor(255, 255, 255, 240)
            border = QColor(0, 0, 0, 22)
        else:
            background = QColor(22, 22, 30, 238)
            border = QColor(255, 255, 255, 24)
        painter.setPen(border)
        painter.setBrush(background)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.drawRoundedRect(rect, 15, 15)
        painter.end()
        super().paintEvent(event)


class NotificationTooltipFilter(QObject):
    """Перехватывает нативные QToolTip и показывает уведомление в стиле приложения."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tooltip = NotificationToolTip()
        self._active_widget: QWidget | None = None
        self._active_text = ""

    def _hide_tooltip(self) -> None:
        self._active_widget = None
        self._active_text = ""
        try:
            self._tooltip.hide()
        except RuntimeError:
            pass

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        event_type = event.type()
        if event_type not in {
            QEvent.Type.ToolTip,
            QEvent.Type.Leave,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.KeyPress,
            QEvent.Type.FocusOut,
            QEvent.Type.WindowDeactivate,
            QEvent.Type.ApplicationDeactivate,
            QEvent.Type.Close,
        }:
            return False
        if QApplication.closingDown() or watched is self._tooltip:
            return False
        if event_type == QEvent.Type.ToolTip:
            widget = watched if isinstance(watched, QWidget) else None
            if widget is None:
                return False
            text = widget.toolTip()
            if not text.strip():
                self._hide_tooltip()
                return True
            # Повторные QEvent.ToolTip от того же виджета не двигают плашку:
            # она выставляется один раз и не бегает за курсором.
            if (
                self._tooltip.isVisible()
                and self._active_widget is widget
                and self._active_text == text
            ):
                return True
            get_global_pos = getattr(event, "globalPos", None)
            global_pos = get_global_pos() if callable(get_global_pos) else QCursor.pos()
            self._active_widget = widget
            self._active_text = text
            self._tooltip.show_message(text, global_pos)
            return True
        self._hide_tooltip()
        return False


def apply_theme(app: QApplication, theme: str = "dark") -> None:
    global _current_theme
    theme = "light" if theme == "light" else "dark"
    _current_theme = theme
    if app.style().name().lower() != "fusion":
        app.setStyle("Fusion")
    palette = QPalette()
    if theme == "light":
        window = QColor("#F3F3F7")
        base = QColor("#FFFFFF")
        text = QColor("#17171C")
        button = QColor("#FFFFFF")
        placeholder = QColor("#7A7A84")
    else:
        window = QColor(BG)
        base = QColor(CARD)
        text = QColor(TEXT)
        button = QColor(CARD)
        placeholder = QColor(MUTED)
    palette.setColor(QPalette.ColorRole.Window, window)
    palette.setColor(QPalette.ColorRole.Base, base)
    palette.setColor(QPalette.ColorRole.Text, text)
    palette.setColor(QPalette.ColorRole.WindowText, text)
    palette.setColor(QPalette.ColorRole.Button, button)
    palette.setColor(QPalette.ColorRole.ButtonText, text)
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#0A0A0D"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, placeholder)
    app.setPalette(palette)
    app.setStyleSheet(
        _LIGHT_STYLESHEET if theme == "light" else _DARK_STYLESHEET
    )
    if not hasattr(app, "_notification_tooltip_filter"):
        app._notification_tooltip_filter = NotificationTooltipFilter(app)
        app.installEventFilter(app._notification_tooltip_filter)
    font = QFont("Segoe UI", 10)
    if app.font() != font:
        app.setFont(font)


def set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            f"{APP_ID}.App.1"
        )
    except Exception:
        pass


def apply_title_bar(widget: QWidget, dark: bool = True) -> None:
    """Цвет заголовка окна под текущую тему (Windows 10/11)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        value = ctypes.c_int(1 if dark else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        caption = ctypes.c_int(0x00000000 if dark else 0x00F7F3F3)
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
        text = ctypes.c_int(0x00F5F2F2 if dark else 0x00181414)
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text), ctypes.sizeof(text))
        border = ctypes.c_int(0x002B2222 if dark else 0x00E2DADA)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border), ctypes.sizeof(border))
        # Без этого Windows при ресайзе показывает растянутый и размытый
        # снимок окна, из-за чего по граням бегут белые полосы.
        transitions = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(
            hwnd, 3, ctypes.byref(transitions), ctypes.sizeof(transitions)
        )
    except Exception:
        pass


def enable_dark_title_bar(widget: QWidget) -> None:
    """Совместимость: тёмный заголовок окна."""
    apply_title_bar(widget, True)


def restyle(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
