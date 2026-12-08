"""PyInstaller hook: yandex_music без необязательного ynison."""

from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules(
    "yandex_music",
    filter=lambda name: name != "yandex_music.ynison",
)
