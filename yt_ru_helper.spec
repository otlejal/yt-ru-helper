# -*- mode: python ; coding: utf-8 -*-
# Сборка .exe:  powershell -ExecutionPolicy Bypass -File build.ps1
# или вручную:  pyinstaller --noconfirm --clean --upx-dir <папка с upx.exe> yt_ru_helper.spec
from pathlib import Path

ROOT = Path(SPECPATH).resolve()

# Модули, которые тянут стандартные библиотеки, но приложению не нужны.
# Их исключение заметно уменьшает .exe (см. README, раздел «Сборка»).
EXCLUDES = [
    # числа/статистика/текст
    "decimal", "_decimal", "_pydecimal", "statistics", "fractions", "csv",
    "difflib", "pprint", "pickle", "_compat_pickle", "gettext", "calendar",
    # архивы (нужен только zipfile — он остаётся).
    # ВАЖНО: "compression" исключать нельзя — его импортирует gzip (Python 3.14),
    # через который ставится ffmpeg; bz2/lzma/zstd в zipfile обёрнуты в try/except.
    "tarfile", "bz2", "_bz2", "lzma", "_lzma", "_zstd",
    # сеть/CLI-утилиты
    "argparse", "netrc", "ftplib",
    # то, чего в приложении точно нет
    "unittest", "doctest", "pydoc", "pdb", "asyncio", "multiprocessing", "concurrent",
    "sqlite3", "_sqlite3", "xml", "xmlrpc", "curses", "turtle", "idlelib", "lib2to3",
    "ensurepip", "venv", "pip", "distutils", "setuptools", "test",
    "tkinter.test", "tkinter.tix", "tkinter.dnd",
]

a = Analysis(
    [str(ROOT / "yt_helper.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / "assets" / "icon.ico"), "assets")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=2,          # -OO: выкидываем docstring'и и assert'ы из байткода
)


def _is_windows_crt(entry):
    """ucrtbase.dll и api-ms-win-crt-*.dll — системные компоненты Windows 10/11,
    дублировать их внутри exe незачем (экономия ~1.5 МБ)."""
    name = entry[0].lower().replace("\\", "/").rsplit("/", 1)[-1]
    return name == "ucrtbase.dll" or name.startswith("api-ms-win-crt-")


a.binaries = [b for b in a.binaries if not _is_windows_crt(b)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="YT-RU-Helper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(ROOT / "assets" / "icon.ico")],
    version=str(ROOT / "version_info.txt"),
)
