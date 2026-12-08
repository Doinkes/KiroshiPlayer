# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['kiroshi_player.py'],
    pathex=[],
    binaries=[],
    datas=[('assets/icon.ico', 'assets'), ('third_party/bass', 'bass')],
    hiddenimports=['Crypto.Cipher.AES', 'mutagen.id3'],
    hookspath=['hooks'],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['yandex_music.ynison'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='KiroshiPlayer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir='%LOCALAPPDATA%/KiroshiPlayer/runtime',
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/icon.ico'],
)
