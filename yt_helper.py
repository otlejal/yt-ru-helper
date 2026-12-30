#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YT-RU-Helper — скачивание видео с YouTube вместе с нужной языковой дорожкой
(в первую очередь — русским автодубляжем), на базе yt-dlp + ffmpeg.

Умеет: очередь с параллельными загрузками, только звук, обрезку по времени,
вырезание фрагментов из готовых файлов.

Запуск: двойной клик по «Запустить.bat» (или: python yt_helper.py).
Проверка логики без окна: python yt_helper.py --selftest <url>
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path

APP_NAME = "YT-RU-Helper"
APP_VERSION = "1.2.0"
if getattr(sys, "frozen", False):
    # запущено как .exe (PyInstaller): exe лежит рядом с папкой bin, а ресурсы — во временной распаковке
    APP_DIR = Path(sys.executable).resolve().parent
    RES_DIR = Path(getattr(sys, "_MEIPASS", str(APP_DIR)))
else:
    APP_DIR = Path(__file__).resolve().parent
    RES_DIR = APP_DIR
YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
CONFIG_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = CONFIG_DIR / "app.log"
LOCAL_FALLBACK_BIN = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) \
    / APP_NAME / "bin"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULT_FOLDER = str(Path.home() / "Downloads" / "yt")


def _writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_bytes(b"ok")
        probe.unlink()
        return True
    except OSError:
        return False


def _pick_bin_dir() -> Path:
    """bin рядом с программой; если туда писать нельзя (Program Files и т.п.) —
    %LOCALAPPDATA%\\YT-RU-Helper\\bin."""
    for cand in (APP_DIR / "bin", LOCAL_FALLBACK_BIN):
        if _writable_dir(cand):
            return cand
    return APP_DIR / "bin"


BIN_DIR = _pick_bin_dir()
YTDLP = BIN_DIR / "yt-dlp.exe"


def resource_path(rel: str) -> Path:
    p = RES_DIR / rel
    return p if p.exists() else APP_DIR / rel

# ── оформление ────────────────────────────────────────────────────────────────
BG = "#0e1116"
CARD = "#161a21"
FIELD = "#212734"
FIELD_HOVER = "#2b3242"
FG = "#e8ecf3"
MUTED = "#93a0b4"
ACCENT = "#4c8bf5"
ACCENT_HOVER = "#6aa1ff"
GOOD = "#3ecf8e"
WARN = "#f5a524"
BAD = "#ff6b7a"
BORDER = "#2a3140"
SELECT = "#263a5c"
TAB_IDLE = "#1c222c"
LOGC = "#0a0d12"

LANG_NAMES = {
    "ru": "Русский", "uk": "Украинский", "en": "Английский", "ar": "Арабский",
    "bn": "Бенгальский", "de": "Немецкий", "es": "Испанский", "fil": "Филиппинский",
    "fr": "Французский", "hi": "Хинди", "id": "Индонезийский", "it": "Итальянский",
    "iw": "Иврит", "ja": "Японский", "ko": "Корейский", "ml": "Малаялам",
    "ms": "Малайский", "nl": "Нидерландский", "pa": "Панджаби", "pl": "Польский",
    "pt": "Португальский", "ta": "Тамильский", "te": "Телугу", "th": "Тайский",
    "tr": "Турецкий", "vi": "Вьетнамский", "zh-Hans": "Китайский (упр.)",
    "zh-Hant": "Китайский (трад.)",
}

PROG_TPL = (
    "download:@P|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
    "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s|"
    "%(progress.fragment_index)s|%(progress.fragment_count)s|%(info.format_id)s"
)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Windows VK-коды: одинаковы для любой раскладки (V=86 даже когда на клавише «м»)
VK_ACTIONS = {65: "all", 67: "copy", 86: "paste", 88: "cut"}
# запасной вариант — по символу, если код клавиши не пришёл
KEYSYM_ACTIONS = {
    "v": "paste", "cyrillic_em": "paste", "cyrillic_ve": "paste",
    "c": "copy", "cyrillic_es": "copy", "cyrillic_tse": "copy",
    "x": "cut", "cyrillic_che": "cut",
    "a": "all", "cyrillic_ef": "all",
}

# ffmpeg пишет тег языка только трёхбуквенным кодом ISO 639-2/B
ISO639_2 = {
    "ru": "rus", "uk": "ukr", "en": "eng", "ar": "ara", "bn": "ben", "de": "deu",
    "es": "spa", "fil": "fil", "fr": "fra", "hi": "hin", "id": "ind", "it": "ita",
    "iw": "heb", "he": "heb", "ja": "jpn", "ko": "kor", "ml": "mal", "ms": "msa",
    "nl": "nld", "pa": "pan", "pl": "pol", "pt": "por", "ta": "tam", "te": "tel",
    "th": "tha", "tr": "tur", "vi": "vie", "zh": "zho",
}


def iso639_2(code: str) -> str:
    base = str(code or "").split("-")[0].lower()
    return ISO639_2.get(base, base) or "und"


# ── утилиты ───────────────────────────────────────────────────────────────────
def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, (code or "—").upper())


def fmt_bytes(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def fmt_dur(sec) -> str:
    try:
        sec = int(float(sec))
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_eta(sec) -> str:
    try:
        sec = int(float(sec))
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_tc(seconds: float) -> str:
    """Секунды → 1:02:03.500 / 2:03.500 (для ffmpeg -ss и подписей)."""
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:06.3f}" if h else f"{m}:{s:06.3f}"


def parse_timecode(text: str, allow_empty: bool = True) -> float | None:
    """'90' | '1:30' | '1:02:03.5' → секунды. Пустая строка → None."""
    raw = (text or "").strip().replace(",", ".").replace(" ", "")
    if not raw:
        if allow_empty:
            return None
        raise ValueError("Время не задано")
    parts = raw.split(":")
    if len(parts) > 3:
        raise ValueError(f"Не понял время «{text}». Примеры: 90 · 1:30 · 1:02:03")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"Не понял время «{text}». Примеры: 90 · 1:30 · 1:02:03") from None
    total = 0.0
    for n in nums:
        if n < 0:
            raise ValueError(f"Время не может быть отрицательным: «{text}»")
        total = total * 60 + n
    return total


def ffprobe_exe() -> str | None:
    exe = shutil.which("ffprobe")
    if exe:
        return exe
    _ff, ffdir = find_ffmpeg()
    if ffdir:
        candidate = Path(ffdir) / "ffprobe.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def probe_media(path) -> dict:
    """Длительность и потоки файла. Пустой словарь, если ffprobe не смог."""
    probe = ffprobe_exe()
    if not probe:
        return {}
    try:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries",
             "format=duration,format_name:stream=index,codec_type,codec_name,width,height,"
             "channels:stream_tags=language",
             "-of", "json", str(path)],
            capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=120)
        data = json.loads(out.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    res = {"duration": 0.0, "video": None, "audio": None, "audio_count": 0,
           "video_count": 0, "container": fmt.get("format_name") or ""}
    try:
        res["duration"] = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        res["duration"] = 0.0
    for st in streams:
        kind = st.get("codec_type")
        if kind == "video":
            res["video_count"] += 1
            if not res["video"]:
                res["video"] = st
        elif kind == "audio":
            res["audio_count"] += 1
            if not res["audio"]:
                res["audio"] = st
    return res


def describe_media(path) -> str:
    info = probe_media(path)
    if not info:
        return "не удалось прочитать файл (нет ffprobe?)"
    bits = []
    if info["duration"]:
        bits.append(fmt_dur(info["duration"]))
    v = info["video"]
    if v:
        bits.append(f"видео {(v.get('codec_name') or '?').upper()} "
                    f"{v.get('width', '?')}×{v.get('height', '?')}")
    a = info["audio"]
    if a:
        lang = ((a.get("tags") or {}).get("language") or "").lower()
        lang_s = f", {lang}" if lang and lang != "und" else ""
        bits.append(f"звук {(a.get('codec_name') or '?').upper()} "
                    f"{a.get('channels', '?')}ch{lang_s}")
        if info["audio_count"] > 1:
            bits.append(f"дорожек: {info['audio_count']}")
    return " · ".join(bits)


def find_ffmpeg() -> tuple[str | None, str | None]:
    """Возвращает (путь к ffmpeg, папка с ним)."""
    candidates = []
    exe = shutil.which("ffmpeg")
    if exe:
        candidates.append(Path(exe))
    candidates += [
        BIN_DIR / "ffmpeg.exe",
        LOCAL_FALLBACK_BIN / "ffmpeg.exe",
        Path(r"C:\ProgramData\chocolatey\bin\ffmpeg.exe"),
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
    ]
    for c in candidates:
        try:
            if c.is_file():
                return str(c), str(c.parent)
        except OSError:
            pass
    return None, None


def load_config() -> dict:
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    # папка могла быть удалена (или это был временный каталог) — не наследуем мусор
    folder = cfg.get("folder")
    try:
        folder_ok = bool(folder) and Path(str(folder)).is_dir()
    except OSError:
        folder_ok = False
    if not folder_ok:
        cfg["folder"] = DEFAULT_FOLDER
    if cfg.get("mode") not in ("av", "audio"):
        cfg["mode"] = "av"
    if not cfg.get("cookies"):
        cfg["cookies"] = "нет"
    try:
        par = int(cfg.get("parallel", 2))
    except (TypeError, ValueError):
        par = 2
    cfg["parallel"] = max(1, min(6, par))
    try:
        th = int(cfg.get("aria_threads", 0))
    except (TypeError, ValueError):
        th = 0
    cfg["aria_threads"] = th if th in ARIA2_THREADS else 0
    # контейнер и обрезку не запоминаем: они зависят от выбора в конкретной сессии
    for key in ("container", "trim_start", "trim_end", "trim_precise"):
        cfg.pop(key, None)
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def codec_family(vcodec: str) -> str:
    v = (vcodec or "").lower()
    if v.startswith("avc1"):
        return "H.264"
    if v.startswith("av01"):
        return "AV1"
    if v.startswith("vp09") or v.startswith("vp9"):
        return "VP9"
    if v.startswith("vp8"):
        return "VP8"
    return (vcodec or "").split(".")[0].upper() or "?"


def spawn(args: list[str]) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        env=env,
        creationflags=CREATE_NO_WINDOW,
        bufsize=0,
    )


def kill_tree(proc: subprocess.Popen) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
        else:
            proc.kill()
    except OSError:
        pass


def ensure_ytdlp(log=print) -> bool:
    """Скачивает yt-dlp.exe при первом запуске (в папку bin рядом со скриптом)."""
    if YTDLP.is_file():
        return True
    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"Не удалось создать папку {BIN_DIR}: {exc}")
        return False
    log(f"Скачиваю yt-dlp.exe → {YTDLP}")
    try:
        req = urllib.request.Request(YTDLP_URL, headers={"User-Agent": f"{APP_NAME}/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(str(YTDLP) + ".tmp", "wb") as fh:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            last = -1
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                fh.write(chunk)
                got += len(chunk)
                if total:
                    step = got * 100 // total
                    if step >= last + 10:
                        last = step
                        log(f"  yt-dlp.exe: {step}% ({fmt_bytes(got)} из {fmt_bytes(total)})")
        os.replace(str(YTDLP) + ".tmp", YTDLP)
        log("✓ yt-dlp готов")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"Не удалось скачать yt-dlp: {exc}")
        return False


# компактные .gz-сборки (FFmpeg 6.1.1, по ~28 МБ каждая) — основной источник
FFMPEG_GZ = {
    "ffmpeg.exe": "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/ffmpeg-win32-x64.gz",
    "ffprobe.exe": "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/ffprobe-win32-x64.gz",
}
# запасные zip-сборки (свежий FFmpeg, ~114–190 МБ, берём из них только 2 exe)
FFMPEG_ZIP_URLS = (
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
)


def _download_file(url: str, dest: Path, log, label: str, timeout: int = 40) -> int:
    """Качает url в dest с логом прогресса каждые 10%. Возвращает число байт."""
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
        size = int(resp.headers.get("Content-Length") or 0)
        got = 0
        last = -1
        while True:
            chunk = resp.read(1 << 18)
            if not chunk:
                break
            fh.write(chunk)
            got += len(chunk)
            if size:
                step = got * 100 // size
                if step >= last + 10:
                    last = step
                    log(f"  {label}: {step}% ({fmt_bytes(got)} из {fmt_bytes(size)})")
    return got


def install_ffmpeg(log=print) -> tuple[str | None, str | None]:
    """Ставит ffmpeg.exe и ffprobe.exe в папку bin рядом с программой.

    Права администратора не нужны, ничего не прописывается в систему.
    Сначала пробует компактные .gz с GitHub, затем zip-сборки (gyan.dev / BtbN).
    Возвращает (путь к ffmpeg, папка) или (None, None).
    """
    if os.name != "nt":
        return None, None
    import gzip
    import tempfile
    import zipfile

    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"✗ Не удалось создать папку {BIN_DIR}: {exc}")
        return None, None
    tmp_dir = Path(tempfile.gettempdir())
    ff_exe = BIN_DIR / "ffmpeg.exe"
    fp_exe = BIN_DIR / "ffprobe.exe"

    def works() -> bool:
        if not ff_exe.is_file():
            return False
        try:
            res = subprocess.run([str(ff_exe), "-version"], capture_output=True,
                                 creationflags=CREATE_NO_WINDOW, timeout=30)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def cleanup() -> None:
        for p in (ff_exe, fp_exe):
            try:
                p.unlink()
            except OSError:
                pass

    # 1) компактные .gz (ffmpeg + ffprobe, ~56 МБ суммарно)
    for attempt in (1, 2):
        try:
            suffix = f" (попытка {attempt})" if attempt > 1 else ""
            log(f"Скачиваю ffmpeg → {BIN_DIR}{suffix}")
            for i, (name, url) in enumerate(FFMPEG_GZ.items(), 1):
                gz = tmp_dir / f"ytrh_{name}.gz"
                try:
                    _download_file(url, gz, log, f"{name} ({i}/2)")
                    with gzip.open(gz, "rb") as src, open(BIN_DIR / name, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                finally:
                    try:
                        gz.unlink()
                    except OSError:
                        pass
            if works():
                log("✓ ffmpeg установлен" + (" (+ ffprobe)" if fp_exe.is_file() else ""))
                return str(ff_exe), str(BIN_DIR)
            log("скачанный ffmpeg не запускается — пробую другой источник")
        except Exception as exc:  # noqa: BLE001
            log(f"Не удалось скачать ffmpeg с GitHub: {exc}")
        cleanup()

    # 2) zip-сборки (свежий FFmpeg с gyan.dev, зеркало BtbN)
    tmp_zip = tmp_dir / "yt_ru_helper_ffmpeg.zip"
    for url in FFMPEG_ZIP_URLS:
        try:
            log(f"Скачиваю ffmpeg (zip) → {BIN_DIR}")
            _download_file(url, tmp_zip, log, "ffmpeg zip")
            found: dict[str, str] = {}
            with zipfile.ZipFile(tmp_zip) as zf:
                for name in zf.namelist():
                    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
                    if base in ("ffmpeg.exe", "ffprobe.exe") and base not in found:
                        found[base] = name
                for base, member in found.items():
                    with zf.open(member) as src, open(BIN_DIR / base, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            try:
                tmp_zip.unlink()
            except OSError:
                pass
            if works():
                log("✓ ffmpeg установлен" + (" (+ ffprobe)" if fp_exe.is_file() else ""))
                log(f"  папка: {BIN_DIR}")
                return str(ff_exe), str(BIN_DIR)
            log("в архиве нет рабочего ffmpeg.exe")
        except Exception as exc:  # noqa: BLE001
            log(f"Не удалось скачать ffmpeg ({url}): {exc}")
        cleanup()
    log("✗ ffmpeg установить не удалось. Проверьте интернет (GitHub / gyan.dev) "
        "и нажмите «Установить ffmpeg» в футере ещё раз.")
    return None, None


def ffmpeg_version(path: str | None = None) -> str:
    """'6.1.1-essentials_build-...' из `ffmpeg -version` или '' при ошибке."""
    exe = path or find_ffmpeg()[0]
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, "-version"], capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=20)
        txt = (out.stdout or b"").decode("utf-8", "replace")
        first = txt.splitlines()[0] if txt else ""
        first = first.split(" Copyright")[0].strip()
        return first.replace("ffmpeg version", "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


ARIA2_URL = "https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip"
ARIA2 = BIN_DIR / "aria2c.exe"
ARIA2_THREADS = (0, 4, 8, 16)          # 0 = обычная загрузка встроенным загрузчиком
ARIA2_LABELS = ["обычная (1 соединение)", "×4 · aria2c", "×8 · aria2c", "×16 · aria2c"]


def ensure_aria2c(log=print) -> str | None:
    """Скачивает aria2c.exe (многопоточный загрузчик, ~2,4 МБ zip) в папку bin."""
    if ARIA2.is_file():
        return str(ARIA2)
    import tempfile
    import zipfile

    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"Не удалось создать папку {BIN_DIR}: {exc}")
        return None
    tmp = Path(tempfile.gettempdir()) / "ytrh_aria2.zip"
    try:
        log(f"Скачиваю aria2c → {BIN_DIR}")
        _download_file(ARIA2_URL, tmp, log, "aria2c.zip")
        member = None
        with zipfile.ZipFile(tmp) as zf:
            for name in zf.namelist():
                if name.replace("\\", "/").rsplit("/", 1)[-1].lower() == "aria2c.exe":
                    member = name
                    break
            if not member:
                log("в архиве aria2 нет aria2c.exe")
                return None
            with zf.open(member) as src, open(ARIA2, "wb") as dst:
                shutil.copyfileobj(src, dst)
        try:
            tmp.unlink()
        except OSError:
            pass
        res = subprocess.run([str(ARIA2), "--version"], capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=20)
        if res.returncode == 0:
            log("✓ aria2c готов (ускорение включится для новых задач)")
            return str(ARIA2)
        log("скачанный aria2c не запускается")
    except Exception as exc:  # noqa: BLE001
        log(f"Не удалось скачать aria2c: {exc}")
    try:
        ARIA2.unlink()
    except OSError:
        pass
    return None


# ── JS-рантайм для YouTube (n-challenge / PO token) ───────────────────────────
QUICKJS_URL = "https://github.com/quickjs-ng/quickjs/releases/download/v0.19.0/qjs-windows-x86_64.exe"
QUICKJS = BIN_DIR / "qjs.exe"
EJS_ARGS = ["--remote-components", "ejs:github"]


def _js_candidates() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in ("node", "deno"):
        exe = shutil.which(name)
        if exe:
            out.append((name, exe))
            seen.add(str(Path(exe)).lower())
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    for name, p in (
            ("node", Path(pf) / "nodejs" / "node.exe"),
            ("node", Path(local) / "Programs" / "nodejs" / "node.exe"),
            ("deno", Path(pf) / "Deno" / "deno.exe"),
            ("deno", Path.home() / ".deno" / "bin" / "deno.exe")):
        try:
            if p.is_file() and str(p).lower() not in seen:
                out.append((name, str(p)))
                seen.add(str(p).lower())
        except OSError:
            pass
    return out


def find_js_runtime() -> list[str]:
    """Аргументы yt-dlp для JS-рантайма: Node/Deno, если есть, иначе QuickJS."""
    for name, exe in _js_candidates():
        return ["--js-runtimes", f"{name}:{exe}"] + EJS_ARGS
    if QUICKJS.is_file():
        return ["--js-runtimes", f"quickjs:{QUICKJS}"] + EJS_ARGS
    return []


def js_runtime_label(args: list[str]) -> str:
    if not args or len(args) < 2:
        return ""
    spec = args[1]
    name, _, path = spec.partition(":")
    return f"{name} ({path})" if path else name


def ensure_quickjs(log=print) -> bool:
    """Скачивает QuickJS (~1,9 МБ) в bin — запасной JS-рантайм, если нет Node/Deno."""
    if QUICKJS.is_file():
        return True
    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"Не удалось создать папку {BIN_DIR}: {exc}")
        return False
    try:
        log(f"Скачиваю QuickJS → {QUICKJS}")
        _download_file(QUICKJS_URL, QUICKJS, log, "qjs.exe")
        res = subprocess.run([str(QUICKJS), "-e", "print(1)"], capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=20)
        if res.stdout.strip() == b"1":
            log("✓ QuickJS готов (JS-рантайм для YouTube)")
            return True
        log("скачанный QuickJS не запускается")
    except Exception as exc:  # noqa: BLE001
        log(f"Не удалось скачать QuickJS: {exc}")
    try:
        QUICKJS.unlink()
    except OSError:
        pass
    return False


# ── cookies из Яндекс.Браузера (Chromium, но yt-dlp не знает имени "yandex") ───
YANDEX_USER_DATA = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) \
    / "Yandex" / "YandexBrowser" / "User Data"
YANDEX_COOKIES = CONFIG_DIR / "yandex_cookies.txt"
YANDEX_COOKIES_TTL = 12 * 3600


def yandex_profile_dir() -> Path | None:
    """Профиль Яндекс.Браузера со свежей базой cookies (обычно Default)."""
    best: tuple[Path, float] | None = None
    try:
        entries = list(YANDEX_USER_DATA.iterdir())
    except OSError:
        return None
    for prof in entries:
        if not prof.is_dir():
            continue
        ck = prof / "Network" / "Cookies"
        if not ck.is_file():
            ck = prof / "Cookies"
        try:
            if ck.is_file():
                mt = ck.stat().st_mtime
                if best is None or mt > best[1]:
                    best = (prof, mt)
        except OSError:
            pass
    return best[0] if best else None


def yandex_cookies_file_ok() -> bool:
    try:
        return (YANDEX_COOKIES.is_file() and YANDEX_COOKIES.stat().st_size > 4096
                and time.time() - YANDEX_COOKIES.stat().st_mtime < YANDEX_COOKIES_TTL)
    except OSError:
        return False


def yandex_cookies_locked(profile: Path) -> bool:
    ck = profile / "Network" / "Cookies"
    if not ck.is_file():
        ck = profile / "Cookies"
    try:
        with open(ck, "rb") as fh:
            fh.read(16)
        return False
    except OSError:
        return True


def find_yandex_exe() -> str | None:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    for p in (Path(pf) / "Yandex" / "YandexBrowser" / "Application" / "browser.exe",
              Path(pf86) / "Yandex" / "YandexBrowser" / "Application" / "browser.exe",
              Path(local) / "Yandex" / "YandexBrowser" / "Application" / "browser.exe"):
        try:
            if p.is_file():
                return str(p)
        except OSError:
            pass
    return None


def _image_running(image_name: str) -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/NH"],
                             capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return image_name.lower().encode() in out.stdout.lower()


def close_browser_gracefully(image_name: str = "browser.exe", wait_sec: float = 12.0) -> bool:
    """Закрывает браузер: сначала вежливо (taskkill без /F), потом принудительно."""
    if not _image_running(image_name):
        return True
    try:
        subprocess.run(["taskkill", "/IM", image_name], capture_output=True,
                       creationflags=CREATE_NO_WINDOW, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    end = time.time() + wait_sec
    while time.time() < end:
        if not _image_running(image_name):
            return True
        time.sleep(0.4)
    try:
        subprocess.run(["taskkill", "/F", "/IM", image_name], capture_output=True,
                       creationflags=CREATE_NO_WINDOW, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    time.sleep(0.8)
    return not _image_running(image_name)


def ytdlp_version() -> str:
    try:
        out = subprocess.run([str(YTDLP), "--version"], capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=25)
        return out.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return "—"


def update_ytdlp() -> tuple[bool, str]:
    """Обновляет yt-dlp.exe его собственным механизмом `-U`.

    Возвращает (обновился_ли, сообщение). Сообщение пустое, если версия свежая.
    """
    if not YTDLP.is_file():
        return False, "yt-dlp.exe не найден"
    try:
        out = subprocess.run([str(YTDLP), "-U"], capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=180)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"не удалось проверить обновление: {exc}"
    raw = (out.stdout or b"") + (out.stderr or b"")
    lines = [ANSI_RE.sub("", ln).strip() for ln in raw.decode("utf-8", "replace").splitlines()]
    lines = [ln for ln in lines if ln]
    joined = "\n".join(lines)
    low = joined.lower()
    if "updated yt-dlp to version" in low or "updated yt-dlp to" in low:
        hit = [ln for ln in lines if "updated" in ln.lower()]
        return True, (hit[-1] if hit else "yt-dlp обновлён")
    if "is up to date" in low:
        return False, ""
    if out.returncode != 0:
        tail = lines[-1] if lines else f"код {out.returncode}"
        return False, f"обновление не удалось: {tail[:200]}"
    return False, ""


# ── разбор метаданных ─────────────────────────────────────────────────────────
def analyze(url: str, cookie_args: list[str] | None = None, progress=print,
            extra_args: list[str] | None = None) -> dict:
    """Возвращает словарь с видео/аудио вариантами. Бросает RuntimeError при ошибке."""
    args = [str(YTDLP), "-J", "--no-warnings", "--no-playlist", "--no-check-formats",
            "--encoding", "utf-8"]
    if cookie_args:
        args += cookie_args
    if extra_args:
        args += extra_args
    args.append(url)

    proc = spawn(args)
    raw, _ = proc.communicate()
    text = raw.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not text.startswith("{"):
        tail = "\n".join(ANSI_RE.sub("", ln) for ln in text.splitlines()[-12:])
        raise RuntimeError(tail or f"yt-dlp завершился с кодом {proc.returncode}")

    info = json.loads(text)
    formats = info.get("formats") or []
    duration = info.get("duration") or 0

    # ── видео ──
    # HLS-варианты (m3u8) у YouTube часто дублируют те же потоки, но с завышенным
    # битрейтом в метаданных, поэтому по умолчанию работаем с обычными DASH-форматами.
    dash_formats = [f for f in formats if not str(f.get("protocol", "")).startswith("m3u8")]

    def collect_video(pool: list[dict]) -> list[dict]:
        best: dict[tuple[int, str], dict] = {}
        for f in pool:
            vcodec = f.get("vcodec") or "none"
            height = f.get("height") or 0
            if vcodec == "none" or not height:
                continue
            key = (int(height), codec_family(vcodec))
            if key not in best or (f.get("tbr") or 0) > (best[key].get("tbr") or 0):
                best[key] = f
        out = []
        for (height, fam), f in best.items():
            tbr = f.get("tbr") or 0
            size = f.get("filesize") or f.get("filesize_approx")
            if not size and tbr and duration:
                size = tbr * 1000 / 8 * duration
            hls = str(f.get("protocol", "")).startswith("m3u8")
            label = f"{height}p · {fam} · {tbr / 1000:.2f} Мбит/с"
            if size:
                label += f" · ~{fmt_bytes(size)}"
            if hls:
                label += " · HLS"
            out.append({
                "id": f["format_id"], "height": height, "tbr": tbr,
                "family": fam, "hls": hls, "est": size or 0, "label": label,
            })
        out.sort(key=lambda c: (-c["height"], -c["tbr"]))
        return out

    video_choices = collect_video(dash_formats) or collect_video(formats)

    # ── аудио ──
    per_lang: dict[str, list[dict]] = {}
    for f in formats:
        if (f.get("acodec") or "none") == "none":
            continue
        if (f.get("vcodec") or "none") != "none":
            continue
        note = f.get("format_note") or ""
        if "storyboard" in note.lower():
            continue
        code = f.get("language") or "und"
        is_orig = ("(default)" in note) or ("original" in note.lower())
        per_lang.setdefault(code, []).append({
            "id": f["format_id"], "code": code, "ext": f.get("ext") or "m4a",
            "abr": f.get("abr") or f.get("tbr") or 0, "note": note, "orig": is_orig,
            "size": f.get("filesize") or f.get("filesize_approx") or 0,
        })

    # если дорожка всего одна — она и есть оригинал, даже без пометки "(default)"
    if len(per_lang) == 1 and not any(i["orig"] for v in per_lang.values() for i in v):
        for items in per_lang.values():
            for i in items:
                i["orig"] = True

    audio_choices = []
    for code, items in per_lang.items():
        # предпочитаем m4a (AAC) и максимальный битрейт
        pick = sorted(items, key=lambda i: (i["ext"] == "m4a", i["abr"]))[-1]
        orig = any(i["orig"] for i in items)
        if code in ("und", "", None):
            orig = True
            label = (f"Звук (язык не указан) · {pick['ext'].upper()} · "
                     f"{pick['abr']:.0f} кбит/с")
        else:
            kind = "оригинал" if orig else "автодубляж"
            label = (f"{lang_name(code)} — {kind} · {pick['ext'].upper()} · "
                     f"{pick['abr']:.0f} кбит/с")
        audio_choices.append({**pick, "orig": orig, "label": label})
    audio_choices.sort(key=lambda a: (0 if a["code"] == "ru" else 1 if a["orig"] else 2,
                                      lang_name(a["code"])))

    return {
        "id": info.get("id"),
        "title": info.get("title") or "(без названия)",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": duration,
        "is_live": info.get("live_status") not in (None, "not_live"),
        "video_choices": video_choices,
        "audio_choices": audio_choices,
    }


def pick_default_video(choices: list[dict]) -> int:
    """По умолчанию: самый высокий H.264, где есть — предпочтительно 1080p и не HLS."""
    if not choices:
        return -1
    h264 = [c for c in choices if c["family"] == "H.264"]
    pool = h264 or choices
    # сначала 1080p, иначе максимальная высота
    for want_hls in (False, True):
        for want_h in (1080, 1440, 720, 2160, 480):
            for idx, c in enumerate(choices):
                if c in pool and c["height"] == want_h and c["hls"] is want_hls:
                    return idx
    return choices.index(pool[0])


def pick_default_audio(choices: list[dict]) -> int:
    for idx, a in enumerate(choices):
        if a["code"] == "ru":
            return idx
    for idx, a in enumerate(choices):
        if a["orig"]:
            return idx
    return 0 if choices else -1


# ── GUI ───────────────────────────────────────────────────────────────────────
try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:  # pragma: no cover
    tk = None


class App(tk.Tk if tk else object):  # type: ignore[misc]
    def __init__(self):
        super().__init__()
        self.title("YT-RU-Helper — видео, звук, очередь")
        self.geometry("1060x940")
        self.minsize(940, 760)
        self.configure(bg=BG)

        self.cfg = load_config()
        self.info: dict | None = None
        self.analyzing = False
        self._pending_url: str | None = None

        # очередь загрузок
        self.tasks: dict[int, dict] = {}
        self.task_order: list[int] = []
        self._next_tid = 1

        # вырезание из файла
        self.cut_busy = False
        self.cut_proc: subprocess.Popen | None = None
        self._cut_stopping = False
        self.cut_last_file: Path | None = None

        self.q: queue.Queue = queue.Queue()
        self.last_file: Path | None = None
        self.ffmpeg_path, self.ffmpeg_dir = find_ffmpeg()

        self.parallel_var = tk.StringVar(value=str(self.cfg.get("parallel", 2)))
        self._updating_ytdlp = False
        self._installing_ffmpeg = False
        self._installing_aria = False
        self.aria2_path: str | None = str(ARIA2) if ARIA2.is_file() else None
        self.js_args: list[str] = find_js_runtime()
        self._quickjs_installing = False

        try:
            icon = resource_path("assets/icon.ico")
            if icon.is_file():
                self.iconbitmap(default=str(icon))
        except tk.TclError:
            pass

        self._style()
        self._build()
        self._session_log_start()
        self.bind("<Control-KeyPress>", self._window_ctrl)
        self.after(120, self._poll)
        threading.Thread(target=self._boot, daemon=True).start()

    # ── журнал (в окне и в файле) ────────────────────────────────────────────
    def _session_log_start(self) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > 512 * 1024:
                old = LOG_FILE.with_name("app.old.log")
                try:
                    old.unlink()
                except OSError:
                    pass
                LOG_FILE.replace(old)
        except OSError:
            pass
        self.write_log(f"=== {APP_NAME} v{APP_VERSION} · {time.strftime('%d.%m.%Y %H:%M:%S')} ===")
        self.write_log(f"программа: {APP_DIR}")
        self.write_log(f"bin: {BIN_DIR}")
        if self.ffmpeg_path:
            ver = ffmpeg_version(self.ffmpeg_path)
            self.write_log(f"ffmpeg: {self.ffmpeg_path}" + (f" ({ver})" if ver else ""))
        else:
            self.write_log("ffmpeg: не найден — установлю автоматически")
        self.write_log(f"журнал: {LOG_FILE}")
        lbl = js_runtime_label(self.js_args)
        if lbl:
            self.write_log(f"JS-рантайм YouTube: {lbl}")

    def open_log_file(self) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            if not LOG_FILE.exists():
                LOG_FILE.write_text("", encoding="utf-8")
            os.startfile(str(LOG_FILE))  # noqa: S606
        except OSError as exc:
            self.status(f"Не удалось открыть журнал: {exc}", WARN)

    # ── внешний вид ──────────────────────────────────────────────────────────
    def _style(self) -> None:
        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass
        s = self.style
        f = ("Segoe UI", 10)
        small = ("Segoe UI", 9)

        s.configure(".", background=BG, foreground=FG, font=f, borderwidth=0)
        s.configure("TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD)
        s.configure("TLabel", background=BG, foreground=FG, font=f)
        s.configure("Card.TLabel", background=CARD, foreground=FG, font=f)
        s.configure("Muted.TLabel", background=BG, foreground=MUTED, font=small)
        s.configure("CardMuted.TLabel", background=CARD, foreground=MUTED, font=small)
        s.configure("H1.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 18))
        s.configure("H2.TLabel", background=CARD, foreground=FG, font=("Segoe UI Semibold", 11))
        s.configure("Section.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 11))

        # кнопки
        s.configure("TButton", background=FIELD, foreground=FG, font=f, padding=(12, 7),
                    borderwidth=0, focusthickness=0, relief="flat")
        s.map("TButton",
              background=[("disabled", "#1a2029"), ("pressed", "#323d4f"), ("active", FIELD_HOVER)],
              foreground=[("disabled", "#5c687c"), ("active", FG)])
        s.configure("Sm.TButton", background=FIELD, foreground=FG, font=small, padding=(10, 5),
                    borderwidth=0, focusthickness=0, relief="flat")
        s.map("Sm.TButton",
              background=[("disabled", "#1a2029"), ("pressed", "#323d4f"), ("active", FIELD_HOVER)],
              foreground=[("disabled", "#566275"), ("active", FG)])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    font=("Segoe UI Semibold", 10), padding=(18, 9), borderwidth=0,
                    focusthickness=0, relief="flat")
        s.map("Accent.TButton",
              background=[("disabled", "#263650"), ("pressed", "#3d76dc"), ("active", ACCENT_HOVER)],
              foreground=[("disabled", "#7089ad")])

        # поля ввода
        s.configure("TEntry", fieldbackground=FIELD, foreground=FG, insertcolor=FG,
                    bordercolor=BORDER, lightcolor=FIELD, darkcolor=FIELD,
                    padding=8, relief="flat")
        s.map("TEntry", bordercolor=[("focus", ACCENT)])
        s.configure("TCombobox", fieldbackground=FIELD, background=FIELD, foreground=FG,
                    arrowcolor=MUTED, bordercolor=BORDER, lightcolor=FIELD, darkcolor=FIELD,
                    padding=6, arrowsize=14)
        s.map("TCombobox",
              fieldbackground=[("readonly", FIELD), ("disabled", "#1a2029")],
              foreground=[("readonly", FG), ("disabled", "#5c687c")],
              background=[("active", FIELD_HOVER), ("disabled", "#1a2029")],
              arrowcolor=[("disabled", "#4d5868"), ("active", FG)],
              bordercolor=[("focus", ACCENT)])

        # радиокнопки и чекбоксы — на тёмном фоне карточек и окна
        # в clam-теме Tk 9 цвет индикатора задаётся indicatorbackground/indicatorforeground
        for name, bgc in (("TCheckbutton", BG), ("Card.TCheckbutton", CARD)):
            s.configure(name, background=bgc, foreground=FG, font=f, padding=2,
                        indicatorbackground=FIELD, indicatorforeground=ACCENT,
                        upperbordercolor=BORDER, lowerbordercolor=BORDER)
            s.map(name,
                  background=[("active", bgc)],
                  foreground=[("active", FG)],
                  indicatorbackground=[("selected", ACCENT), ("active", FIELD_HOVER),
                                       ("disabled", "#1a2029")],
                  indicatorforeground=[("selected", "#ffffff"), ("disabled", "#5c687c")],
                  upperbordercolor=[("selected", ACCENT), ("active", "#43506a"),
                                    ("disabled", "#232a36")],
                  lowerbordercolor=[("selected", ACCENT), ("active", "#43506a"),
                                    ("disabled", "#232a36")])
        for name, bgc in (("TRadiobutton", BG), ("Card.TRadiobutton", CARD)):
            s.configure(name, background=bgc, foreground=FG, font=f, padding=2,
                        indicatorbackground=FIELD, indicatorforeground=ACCENT,
                        upperbordercolor=BORDER, lowerbordercolor=BORDER)
            s.map(name,
                  background=[("active", bgc)],
                  foreground=[("active", FG)],
                  indicatorbackground=[("selected", ACCENT), ("active", FIELD_HOVER),
                                       ("disabled", "#1a2029")],
                  indicatorforeground=[("selected", "#ffffff"), ("disabled", "#5c687c")],
                  upperbordercolor=[("selected", ACCENT), ("active", "#43506a"),
                                    ("disabled", "#232a36")],
                  lowerbordercolor=[("selected", ACCENT), ("active", "#43506a"),
                                    ("disabled", "#232a36")])

        # вкладки: активная — синяя с белым текстом, остальные — тёмные с серым
        s.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        s.configure("TNotebook.Tab", background=TAB_IDLE, foreground=MUTED,
                    padding=(20, 10), font=("Segoe UI Semibold", 10),
                    borderwidth=0, lightcolor=TAB_IDLE, darkcolor=TAB_IDLE, bordercolor=TAB_IDLE)
        s.map("TNotebook.Tab",
              background=[("selected", ACCENT), ("active", "#2a3342")],
              foreground=[("selected", "#ffffff"), ("active", FG)],
              lightcolor=[("selected", ACCENT)], darkcolor=[("selected", ACCENT)],
              bordercolor=[("selected", ACCENT)])

        # прогресс и таблица очереди
        s.configure("TProgressbar", background=ACCENT, troughcolor=FIELD,
                    bordercolor=FIELD, lightcolor=ACCENT, darkcolor=ACCENT, thickness=8)
        s.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=FG,
                    rowheight=28, bordercolor=BORDER, borderwidth=0, font=("Segoe UI", 9))
        s.map("Treeview",
              background=[("selected", SELECT)],
              foreground=[("selected", "#ffffff")])
        s.configure("Treeview.Heading", background="#1b222d", foreground=MUTED,
                    font=("Segoe UI Semibold", 9), padding=(8, 7), relief="flat",
                    borderwidth=0, lightcolor="#1b222d", darkcolor="#1b222d")
        s.map("Treeview.Heading", background=[("active", "#232b39")], foreground=[("active", FG)])

        # скроллбары
        s.configure("Vertical.TScrollbar", background=FIELD, troughcolor=BG, bordercolor=BG,
                    arrowcolor=MUTED, lightcolor=FIELD, darkcolor=FIELD, gripcount=0,
                    borderwidth=0)
        s.map("Vertical.TScrollbar", background=[("active", "#36445c"), ("disabled", "#171c24")],
              arrowcolor=[("disabled", "#3a4352")])
        s.configure("Horizontal.TScrollbar", background=FIELD, troughcolor=BG, bordercolor=BG,
                    arrowcolor=MUTED, lightcolor=FIELD, darkcolor=FIELD, gripcount=0,
                    borderwidth=0)

        # выпадающие списки combobox (классический Listbox внутри)
        self.option_add("*TCombobox*Listbox.background", FIELD)
        self.option_add("*TCombobox*Listbox.foreground", FG)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.font", f)
        self.option_add("*Menu.background", FIELD)
        self.option_add("*Menu.foreground", FG)
        self.option_add("*Menu.activeBackground", ACCENT)
        self.option_add("*Menu.activeForeground", "#ffffff")

    # ── карточка с тонкой рамкой ─────────────────────────────────────────────
    def _card(self, parent):
        outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
        inner = ttk.Frame(outer, style="Card.TFrame", padding=(14, 12))
        inner.pack(fill="both", expand=True)
        return outer, inner

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=(20, 14, 20, 10))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        head = ttk.Frame(outer)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(1, weight=1)
        tk.Frame(head, bg=ACCENT, width=4, height=40).grid(row=0, column=0, rowspan=2, sticky="ns",
                                                            padx=(0, 12))
        titlerow = ttk.Frame(head)
        titlerow.grid(row=0, column=1, sticky="w")
        ttk.Label(titlerow, text="YT-RU-Helper", style="H1.TLabel").pack(side="left")
        ttk.Label(titlerow, text=f"v{APP_VERSION}", style="Muted.TLabel").pack(
            side="left", padx=(10, 0), pady=(9, 0))
        ttk.Label(head, text="YouTube: нужная языковая дорожка, только звук, обрезка и очередь "
                             "загрузок",
                  style="Muted.TLabel").grid(row=1, column=1, sticky="w", pady=(2, 0))

        self.nb = ttk.Notebook(outer)
        self.nb.grid(row=2, column=0, sticky="nsew", pady=(12, 0))

        self.tab_dl = ttk.Frame(self.nb, padding=(2, 12, 2, 2))
        self.tab_cut = ttk.Frame(self.nb, padding=(2, 12, 2, 2))
        self.nb.add(self.tab_dl, text="   Скачать с YouTube   ")
        self.nb.add(self.tab_cut, text="   Вырезать из файла   ")
        self._build_download_tab(self.tab_dl)
        self._build_cut_tab(self.tab_cut)

        # лог
        logwrap = ttk.Frame(outer)
        logwrap.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        logwrap.columnconfigure(0, weight=1)
        self.log = tk.Text(logwrap, height=6, bg=LOGC, fg="#b9c4d6", insertbackground=FG,
                           relief="flat", wrap="word", font=("Consolas", 9), padx=10, pady=8,
                           highlightbackground=BORDER, highlightthickness=1, bd=0)
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(logwrap, command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.log.configure(yscrollcommand=sb.set, state="disabled")

        foot = ttk.Frame(outer)
        foot.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        foot.columnconfigure(0, weight=1)
        self.lbl_status = ttk.Label(foot, text="Готов к работе", style="Muted.TLabel")
        self.lbl_status.grid(row=0, column=0, sticky="w")
        self.btn_log = ttk.Button(foot, text="Журнал", style="Sm.TButton",
                                  command=self.open_log_file)
        self.btn_log.grid(row=0, column=1, sticky="e", padx=(0, 6))
        self.btn_upd_yt = ttk.Button(foot, text="⟳ yt-dlp", style="Sm.TButton",
                                     command=self.manual_update_ytdlp)
        self.btn_upd_yt.grid(row=0, column=2, sticky="e", padx=(0, 6))
        self.btn_ffmpeg = ttk.Button(foot, text="Установить ffmpeg", style="Sm.TButton",
                                     command=self.manual_install_ffmpeg)
        self.btn_ffmpeg.grid(row=0, column=3, sticky="e", padx=(0, 10))
        if self.ffmpeg_path:
            self.btn_ffmpeg.configure(text="ffmpeg есть", state="disabled")
        self.lbl_footer = ttk.Label(foot, text="", style="Muted.TLabel")
        self.lbl_footer.grid(row=0, column=4, sticky="e")

    # ── вкладка «скачать» ────────────────────────────────────────────────────
    def _build_download_tab(self, t: ttk.Frame) -> None:
        t.columnconfigure(0, weight=1)
        t.rowconfigure(6, weight=1)

        # ссылка
        row = ttk.Frame(t)
        row.grid(row=0, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)
        self.url_var = tk.StringVar()
        self.entry = ttk.Entry(row, textvariable=self.url_var, font=("Segoe UI", 11))
        self.entry.grid(row=0, column=0, sticky="ew", ipady=2)
        self.entry.bind("<Return>", lambda _e: self.start_analyze())
        self.entry.bind("<<Paste>>", lambda _e: self._after_url_paste())
        self._bind_editing(self.entry, then=self._after_url_paste)
        ttk.Button(row, text="Вставить", command=lambda: self._paste_into(
            self.entry, self._after_url_paste)).grid(row=0, column=1, padx=(8, 0))
        self.btn_check = ttk.Button(row, text="Проверить", command=self.start_analyze)
        self.btn_check.grid(row=0, column=2, padx=(6, 0))

        # карточка видео
        card_outer, card = self._card(t)
        card_outer.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        card.columnconfigure(0, weight=1)
        self.lbl_title = ttk.Label(card, text="Ссылка ещё не проверена",
                                   style="H2.TLabel", wraplength=840, justify="left")
        self.lbl_title.grid(row=0, column=0, sticky="w")
        self.lbl_meta = ttk.Label(card, text="Вставьте ссылку на YouTube — анализ запустится сам",
                                  style="CardMuted.TLabel")
        self.lbl_meta.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.lbl_lang = ttk.Label(card, text="", style="CardMuted.TLabel")
        self.lbl_lang.grid(row=2, column=0, sticky="w", pady=(4, 0))

        # параметры
        opt_outer, opts = self._card(t)
        opt_outer.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        opts.columnconfigure(1, weight=3)
        opts.columnconfigure(3, weight=2)

        def lab(text, r, c, parent=opts, pady=6):
            ttk.Label(parent, text=text, style="CardMuted.TLabel").grid(
                row=r, column=c, sticky="w", padx=(0, 10), pady=pady)

        self.video_var = tk.StringVar()
        self.audio_var = tk.StringVar()
        self.container_var = tk.StringVar(value="mp4")
        self.folder_var = tk.StringVar(value=self.cfg.get("folder", DEFAULT_FOLDER))
        self.cookies_var = tk.StringVar(value=self.cfg.get("cookies", "нет"))
        self.mode_var = tk.StringVar(value=self.cfg.get("mode", "av"))
        self.trim_start_var = tk.StringVar(value="")
        self.trim_end_var = tk.StringVar(value="")
        self.trim_precise_var = tk.BooleanVar(value=False)
        _th = int(self.cfg.get("aria_threads", 0) or 0)
        self.aria_var = tk.StringVar(
            value=ARIA2_LABELS[ARIA2_THREADS.index(_th) if _th in ARIA2_THREADS else 0])

        lab("Что сохранить", 0, 0)
        modes = ttk.Frame(opts, style="Card.TFrame")
        modes.grid(row=0, column=1, columnspan=3, sticky="w", pady=4)
        ttk.Radiobutton(modes, text="Видео + звук", value="av", variable=self.mode_var,
                        style="Card.TRadiobutton", command=self.on_mode_change).grid(
            row=0, column=0, padx=(0, 22))
        ttk.Radiobutton(modes, text="Только звук (без видео)", value="audio",
                        variable=self.mode_var, style="Card.TRadiobutton",
                        command=self.on_mode_change).grid(row=0, column=1)

        lab("Качество видео", 1, 0)
        self.cb_video = ttk.Combobox(opts, textvariable=self.video_var, state="readonly")
        self.cb_video.grid(row=1, column=1, sticky="ew", pady=6, padx=(0, 16))
        self.cb_video.bind("<<ComboboxSelected>>", self.on_video_selected)

        lab("Формат", 1, 2)
        self.cb_container = ttk.Combobox(opts, textvariable=self.container_var, state="readonly",
                                         values=["mp4", "mkv"], width=9)
        self.cb_container.grid(row=1, column=3, sticky="w", pady=6)

        lab("Язык звука", 2, 0)
        self.cb_audio = ttk.Combobox(opts, textvariable=self.audio_var, state="readonly")
        self.cb_audio.grid(row=2, column=1, sticky="ew", pady=6, padx=(0, 16))

        lab("Cookies", 2, 2)
        ckrow = ttk.Frame(opts, style="Card.TFrame")
        ckrow.grid(row=2, column=3, sticky="w", pady=6)
        self.cb_cookies = ttk.Combobox(ckrow, textvariable=self.cookies_var, state="readonly",
                                       values=["нет", "chrome", "edge", "firefox", "opera",
                                               "brave", "chromium", "yandex"], width=9)
        self.cb_cookies.grid(row=0, column=0, sticky="w")
        self.btn_cookies_refresh = ttk.Button(ckrow, text="↻ cookies", style="Sm.TButton",
                                              command=self.refresh_cookies_now)
        self.btn_cookies_refresh.grid(row=0, column=1, padx=(6, 0))

        lab("Обрезка", 3, 0)
        tr = ttk.Frame(opts, style="Card.TFrame")
        tr.grid(row=3, column=1, columnspan=3, sticky="w", pady=6)
        ttk.Label(tr, text="с", style="CardMuted.TLabel").grid(row=0, column=0, padx=(0, 4))
        e1 = ttk.Entry(tr, textvariable=self.trim_start_var, width=10)
        e1.grid(row=0, column=1)
        ttk.Label(tr, text="по", style="CardMuted.TLabel").grid(row=0, column=2, padx=(10, 4))
        e2 = ttk.Entry(tr, textvariable=self.trim_end_var, width=10)
        e2.grid(row=0, column=3)
        ttk.Checkbutton(tr, text="точная (перекодировать концы)", variable=self.trim_precise_var,
                        style="Card.TCheckbutton").grid(row=0, column=4, padx=(16, 0))
        ttk.Label(tr, text="пусто = без обрезки · 90, 1:30, 1:02:03", style="CardMuted.TLabel").grid(
            row=0, column=5, padx=(14, 0))

        lab("Скорость", 4, 0)
        sp = ttk.Frame(opts, style="Card.TFrame")
        sp.grid(row=4, column=1, columnspan=3, sticky="w", pady=6)
        self.cb_aria = ttk.Combobox(sp, textvariable=self.aria_var, state="readonly",
                                    values=ARIA2_LABELS, width=24)
        self.cb_aria.grid(row=0, column=0, sticky="w")
        self.cb_aria.bind("<<ComboboxSelected>>", self.on_aria_changed)
        ttk.Label(sp, text="один файл качается в несколько соединений (aria2c — скачается сам)",
                  style="CardMuted.TLabel").grid(row=0, column=1, padx=(12, 0))

        lab("Папка", 5, 0)
        folder_row = ttk.Frame(opts, style="Card.TFrame")
        folder_row.grid(row=5, column=1, columnspan=3, sticky="ew", pady=6)
        folder_row.columnconfigure(0, weight=1)
        ttk.Entry(folder_row, textvariable=self.folder_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(folder_row, text="Обзор", command=self.pick_folder).grid(
            row=0, column=1, padx=(8, 0))

        # действие
        actions = ttk.Frame(t)
        actions.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        actions.columnconfigure(1, weight=1)
        self.btn_dl = ttk.Button(actions, text="Скачать  →  в очередь", style="Accent.TButton",
                                 command=self.start_download, state="disabled")
        self.btn_dl.grid(row=0, column=0)
        self.lbl_hint_dl = ttk.Label(
            actions, text="После добавления поле очистится — можно сразу вставлять следующую ссылку",
            style="Muted.TLabel")
        self.lbl_hint_dl.grid(row=0, column=1, sticky="w", padx=(12, 0))

        # очередь
        qhead = ttk.Frame(t)
        qhead.grid(row=4, column=0, sticky="ew", pady=(16, 6))
        qhead.columnconfigure(3, weight=1)
        ttk.Label(qhead, text="Очередь загрузок", style="Section.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(qhead, text="Одновременно:", style="Muted.TLabel").grid(
            row=0, column=1, sticky="e", padx=(14, 6))
        self.cb_parallel = ttk.Combobox(qhead, textvariable=self.parallel_var, state="readonly",
                                        values=["1", "2", "3", "4", "6"], width=3)
        self.cb_parallel.grid(row=0, column=2, sticky="w")
        self.cb_parallel.bind("<<ComboboxSelected>>", self.on_parallel_changed)

        qbtns = ttk.Frame(qhead)
        qbtns.grid(row=0, column=4, sticky="e")
        for text, cmd in (("Остановить", self.stop_selected), ("Повторить", self.retry_selected),
                          ("Убрать", self.remove_selected), ("Очистить", self.clear_finished),
                          ("Открыть папку", self.open_folder)):
            ttk.Button(qbtns, text=text, style="Sm.TButton", command=cmd).pack(
                side="left", padx=(6, 0))

        treewrap = ttk.Frame(t)
        treewrap.grid(row=5, column=0, sticky="nsew")
        t.grid_rowconfigure(5, weight=1)
        treewrap.columnconfigure(0, weight=1)
        treewrap.rowconfigure(0, weight=1)
        cols = ("num", "title", "what", "progress", "status")
        self.tree = ttk.Treeview(treewrap, columns=cols, show="headings", selectmode="extended",
                                 height=7)
        for col, text, width, stretch, anchor in (
                ("num", "#", 34, False, "center"),
                ("title", "Название", 280, True, "w"),
                ("what", "Формат", 180, False, "w"),
                ("progress", "Прогресс", 116, False, "w"),
                ("status", "Статус", 300, True, "w")):
            self.tree.heading(col, text=text, anchor=anchor)
            self.tree.column(col, width=width, minwidth=min(width, 240), stretch=stretch, anchor=anchor)
        self.tree.grid(row=0, column=0, sticky="nsew")
        tsb = ttk.Scrollbar(treewrap, command=self.tree.yview)
        tsb.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.tree.configure(yscrollcommand=tsb.set)
        self.tree.tag_configure("queued", foreground=MUTED)
        self.tree.tag_configure("running", foreground=FG)
        self.tree.tag_configure("done", foreground=GOOD)
        self.tree.tag_configure("error", foreground=BAD)
        self.tree.tag_configure("stopped", foreground=WARN)
        self.tree.bind("<Double-1>", self._on_tree_double)
        self.tree.bind("<Button-3>", self._on_tree_menu)
        self._tree_menu = tk.Menu(self, tearoff=0, bg=FIELD, fg=FG, activebackground=ACCENT,
                                  activeforeground="#ffffff", bd=0, relief="flat")
        self._tree_menu.add_command(label="Остановить", command=self.stop_selected)
        self._tree_menu.add_command(label="Повторить", command=self.retry_selected)
        self._tree_menu.add_command(label="Убрать из очереди", command=self.remove_selected)
        self._tree_menu.add_separator()
        self._tree_menu.add_command(label="Открыть файл", command=self.open_selected_file)
        self._tree_menu.add_command(label="Открыть папку", command=self.open_folder)

        self.lbl_queue_info = ttk.Label(t, text="Очередь пуста", style="Muted.TLabel")
        self.lbl_queue_info.grid(row=6, column=0, sticky="w", pady=(6, 0))
        self._build_tree_scroll_cleanup = None
        self.on_mode_change()

    # ── вкладка «вырезать из файла» ──────────────────────────────────────────
    def _build_cut_tab(self, t: ttk.Frame) -> None:
        t.columnconfigure(0, weight=1)

        src = ttk.Frame(t)
        src.grid(row=0, column=0, sticky="ew")
        src.columnconfigure(0, weight=1)
        self.file_var = tk.StringVar()
        self.entry_file = ttk.Entry(src, textvariable=self.file_var, font=("Segoe UI", 10))
        self.entry_file.grid(row=0, column=0, sticky="ew", ipady=2)
        self.entry_file.bind("<Return>", self.on_file_selected)
        self.entry_file.bind("<FocusOut>", self.on_file_selected)
        self._bind_editing(self.entry_file)
        ttk.Button(src, text="Вставить", command=lambda: self._paste_into(
            self.entry_file, self.on_file_selected)).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(src, text="Выбрать файл", command=self.pick_file).grid(
            row=0, column=2, padx=(6, 0))

        self.lbl_file = ttk.Label(t, text="Видео или аудиофайл на диске — mp4, mkv, webm, m4a, mp3…",
                                  style="Muted.TLabel")
        self.lbl_file.grid(row=1, column=0, sticky="w", pady=(8, 0))

        cut_outer, cut = self._card(t)
        cut_outer.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        cut.columnconfigure(3, weight=1)

        ttk.Label(cut, text="С", style="CardMuted.TLabel").grid(row=0, column=0, sticky="w",
                                                                padx=(0, 8))
        self.cut_start_var = tk.StringVar()
        ttk.Entry(cut, textvariable=self.cut_start_var, width=12).grid(row=0, column=1, sticky="w")
        ttk.Label(cut, text="По", style="CardMuted.TLabel").grid(row=0, column=2, sticky="w",
                                                                 padx=(18, 8))
        self.cut_end_var = tk.StringVar()
        ttk.Entry(cut, textvariable=self.cut_end_var, width=12).grid(row=0, column=3, sticky="w")
        ttk.Label(cut, text="пусто = до конца · 90, 1:30, 1:02:03", style="CardMuted.TLabel").grid(
            row=0, column=4, sticky="w", padx=(14, 0))

        ttk.Label(cut, text="Сохранить", style="CardMuted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(14, 0), padx=(0, 8))
        self.cut_what_var = tk.StringVar(value="av")
        self.cb_cut_what = ttk.Combobox(
            cut, textvariable=self.cut_what_var, state="readonly",
            values=["Видео + звук (как есть)", "Только звук → M4A", "Только звук → MP3",
                    "Только видео (без звука)"])
        self.cb_cut_what.current(0)
        self.cb_cut_what.grid(row=1, column=1, columnspan=3, sticky="ew", pady=(14, 0))

        self.cut_precise_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(cut, text="Точная резка (перекодировать — медленнее, но кадр в кадр)",
                        variable=self.cut_precise_var, style="Card.TCheckbutton").grid(
            row=2, column=0, columnspan=5, sticky="w", pady=(14, 0))
        ttk.Label(cut, text="Без перекодирования резка идёт по ключевым кадрам: быстро, "
                            "но начало может сместиться на 1–3 секунды.",
                  style="CardMuted.TLabel", wraplength=780).grid(
            row=3, column=0, columnspan=5, sticky="w", pady=(8, 0))

        actions = ttk.Frame(t)
        actions.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        actions.columnconfigure(2, weight=1)
        self.btn_cut = ttk.Button(actions, text="Вырезать", style="Accent.TButton",
                                  command=self.start_cut)
        self.btn_cut.grid(row=0, column=0)
        self.btn_cut_stop = ttk.Button(actions, text="Остановить", command=self.stop_cut,
                                       state="disabled")
        self.btn_cut_stop.grid(row=0, column=1, padx=(8, 0))
        self.lbl_hint_cut = ttk.Label(actions, text="", style="Muted.TLabel")
        self.lbl_hint_cut.grid(row=0, column=2, sticky="w", padx=(12, 0))

        self.cut_pb = ttk.Progressbar(t, mode="determinate", maximum=1000)
        self.cut_pb.grid(row=4, column=0, sticky="ew", pady=(16, 6))
        self.lbl_cut_status = ttk.Label(t, text="Фрагмент сохранится рядом с исходным файлом, "
                                               "с суффиксом «(фрагмент)».",
                                        style="Muted.TLabel")
        self.lbl_cut_status.grid(row=5, column=0, sticky="w")

    # ── ввод: в Tk 9 у ttk.Entry нет Ctrl+V/C/X/A и меню по правой кнопке ──────
    def _paste_into(self, widget, then=None) -> str:
        """Вставляет текст из буфера в позицию курсора."""
        try:
            data = self.clipboard_get()
        except tk.TclError:
            self.status("В буфере обмена пусто или он занят другим приложением", WARN)
            return "break"
        data = " ".join(str(data).split())  # убираем переводы строк из ссылок
        if not data:
            return "break"
        try:
            if widget.selection_present():
                widget.delete("sel.first", "sel.last")
            widget.insert("insert", data)
            widget.icursor("end")
            widget.xview_moveto(1.0)
        except tk.TclError:
            pass
        if then:
            then()
        return "break"

    def _cursor_to(self, widget, where) -> str:
        try:
            widget.icursor(where)
            widget.xview_moveto(0.0 if where == 0 else 1.0)
        except tk.TclError:
            pass
        return "break"

    def _bind_editing(self, widget, then=None) -> None:
        """Горячие клавиши ввода, не зависящие от раскладки (RU/EN/...)."""
        widget.bind("<Control-KeyPress>", lambda e, w=widget: self._on_ctrl(e, w, then))
        widget.bind("<Shift-Insert>", lambda _e, w=widget: self._paste_into(w, then))
        widget.bind("<Control-Insert>",
                    lambda _e, w=widget: (w.event_generate("<<Copy>>"), "break")[1])
        widget.bind("<Home>", lambda _e, w=widget: self._cursor_to(w, 0))
        widget.bind("<End>", lambda _e, w=widget: self._cursor_to(w, "end"))

        menu = tk.Menu(self, tearoff=0, bg=FIELD, fg=FG, activebackground=ACCENT,
                       activeforeground="#ffffff", bd=0, relief="flat")
        menu.add_command(label="Вставить", command=lambda: self._paste_into(widget, then))
        menu.add_command(label="Копировать",
                         command=lambda: widget.event_generate("<<Copy>>"))
        menu.add_command(label="Вырезать", command=lambda: widget.event_generate("<<Cut>>"))
        menu.add_separator()
        menu.add_command(label="Выделить всё",
                         command=lambda: widget.event_generate("<<SelectAll>>"))

        def popup(event, m=menu):
            try:
                m.tk_popup(event.x_root, event.y_root)
            finally:
                m.grab_release()
            return "break"

        widget.bind("<Button-3>", popup)
        widget._ctx_menu = menu  # держим ссылку, иначе меню соберёт сборщик мусора

    def _window_ctrl(self, event):
        """Ctrl+V, нажатый «где-то в окне», вставляет ссылку в поле URL."""
        w = self.focus_get()
        if w is not None and w.winfo_class() in ("TEntry", "Entry", "Text", "TCombobox"):
            return None  # виджет обработает сам
        action = VK_ACTIONS.get(getattr(event, "keycode", None)) or \
            KEYSYM_ACTIONS.get(str(getattr(event, "keysym", "")).lower())
        if action == "paste":
            try:
                self.nb.select(self.tab_dl)
            except tk.TclError:
                pass
            self.entry.focus_set()
            return self._paste_into(self.entry, self._after_url_paste)
        return None

    def _on_ctrl(self, event, widget, then=None):
        """Ctrl+V/C/X/A по физической клавише: работает и на русской раскладке."""
        action = VK_ACTIONS.get(getattr(event, "keycode", None))
        if action is None:
            action = KEYSYM_ACTIONS.get(str(getattr(event, "keysym", "")).lower())
        if action == "paste":
            return self._paste_into(widget, then)
        if action == "copy":
            widget.event_generate("<<Copy>>")
            return "break"
        if action == "cut":
            widget.event_generate("<<Cut>>")
            return "break"
        if action == "all":
            widget.event_generate("<<SelectAll>>")
            return "break"
        return None

    # ── лог / статус ─────────────────────────────────────────────────────────
    def write_log(self, text: str) -> None:
        text = str(text)
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%H:%M:%S ")
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                for line in (text.rstrip("\n").splitlines() or [""]):
                    fh.write(stamp + line + "\n")
        except OSError:
            pass
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 800:
            self.log.delete("1.0", "300.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def status(self, text: str, color: str = MUTED) -> None:
        self.lbl_status.configure(text=text, foreground=color)

    # ── запуск ───────────────────────────────────────────────────────────────
    def _footer_text(self) -> str:
        try:
            ver = ytdlp_version()
        except Exception:  # noqa: BLE001
            ver = "—"
        ff = "нет — установится сам" if not self.ffmpeg_path else self.ffmpeg_path
        return f"yt-dlp {ver}   ·   ffmpeg: {ff}"

    def _ff_log(self, msg: str) -> None:
        """Лог установки ffmpeg: строка в журнал + прогресс в статус-бар."""
        self.q.put(("log", msg))
        if "%" in msg:
            self.q.put(("status", "Установка ffmpeg · " + msg.strip(), ACCENT))

    def _boot(self) -> None:
        try:
            self._boot_impl()
        except Exception as exc:  # noqa: BLE001
            self.q.put(("log", "⚠ Ошибка при запуске: " + repr(exc)))
            self.q.put(("log", traceback.format_exc()))

    def _boot_impl(self) -> None:
        # JS-рантайм для YouTube (n-challenge / PO token): Node/Deno, иначе QuickJS (~2 МБ)
        js_args = find_js_runtime()
        if not js_args:
            self.q.put(("log", "JS-рантайм для YouTube (Node/Deno) не найден — "
                               "ставлю QuickJS (~2 МБ)…"))
            self.q.put(("status", "Устанавливаю QuickJS…", ACCENT))
            if ensure_quickjs(lambda m: self.q.put(("log", m))):
                js_args = find_js_runtime()
        self.q.put(("js_runtime", js_args))
        # yt-dlp
        if not YTDLP.is_file():
            self.q.put(("status", "Устанавливаю yt-dlp…", ACCENT))
        ok = ensure_ytdlp(lambda m: self.q.put(("log", m)))
        if not ok:
            self.q.put(("log", "✗ yt-dlp не установлен — проверьте интернет и перезапустите программу."))
        self.q.put(("footer", self._footer_text()))
        # автообновление yt-dlp — не чаще раза в сутки
        if ok:
            try:
                last = float(self.cfg.get("ytdlp_checked") or 0)
            except (TypeError, ValueError):
                last = 0.0
            if time.time() - last > 24 * 3600:
                self.q.put(("log", f"— проверяю обновление yt-dlp (сейчас {ytdlp_version()})…"))
                changed, msg = update_ytdlp()
                self.cfg["ytdlp_checked"] = time.time()
                save_config(self.cfg)
                self.q.put(("ytdlp_result", changed, msg, True))
        # ffmpeg: если не найден — ставим сами (один раз)
        if not self.ffmpeg_path:
            self.q.put(("log", "FFMPEG НЕ НАЙДЕН — устанавливаю автоматически "
                               "(один раз, ~56 МБ, в папку bin)…"))
            self.q.put(("status", "Устанавливаю ffmpeg…", ACCENT))
            ff, ffdir = install_ffmpeg(self._ff_log)
            self.q.put(("ffmpeg_installed", ff, ffdir))
            self.q.put(("footer", self._footer_text()))
        # aria2c — если в прошлой сессии включили ускорение
        try:
            want_threads = int(self.cfg.get("aria_threads") or 0)
        except (TypeError, ValueError):
            want_threads = 0
        if want_threads > 0 and not self.aria2_path and not self._installing_aria:
            self._installing_aria = True
            self.q.put(("log", f"Ускорение включено ({want_threads} соединений) — ставлю aria2c…"))
            self.q.put(("status", "Устанавливаю aria2c…", ACCENT))
            path = ensure_aria2c(self._aria_log)
            self.q.put(("aria_installed", path))

    def manual_update_ytdlp(self) -> None:
        if self._updating_ytdlp:
            return
        if not YTDLP.is_file():
            self.status("yt-dlp ещё не скачан", WARN)
            return
        self._updating_ytdlp = True
        self.btn_upd_yt.configure(state="disabled", text="Проверяю…")
        self.write_log(f"— проверяю обновление yt-dlp (сейчас {ytdlp_version()})…")

        def work():
            changed, msg = update_ytdlp()
            self.q.put(("ytdlp_result", changed, msg, False))

        threading.Thread(target=work, daemon=True).start()

    def manual_install_ffmpeg(self) -> None:
        if self.ffmpeg_path:
            self.status("ffmpeg уже установлен: " + self.ffmpeg_path, GOOD)
            return
        if self._installing_ffmpeg:
            return
        self._installing_ffmpeg = True
        self.btn_ffmpeg.configure(state="disabled", text="Скачиваю…")
        self.write_log("— устанавливаю ffmpeg…")
        self.status("Устанавливаю ffmpeg…", ACCENT)
        threading.Thread(target=self._install_ffmpeg_worker, daemon=True).start()

    def _install_ffmpeg_worker(self) -> None:
        ff, ffdir = install_ffmpeg(self._ff_log)
        self._installing_ffmpeg = False
        self.q.put(("ffmpeg_installed", ff, ffdir))

    def _poll(self) -> None:
        try:
            while True:
                ev = self.q.get_nowait()
                kind = ev[0]
                if kind == "log":
                    self.write_log(ev[1])
                elif kind == "footer":
                    self.lbl_footer.configure(text=ev[1])
                elif kind == "status":
                    self.status(ev[1], ev[2] if len(ev) > 2 else MUTED)
                elif kind == "analyzed":
                    self.on_analyzed(ev[1])
                elif kind == "analyze_error":
                    self.analyzing = False
                    self.info = None
                    self._update_analysis_ui()
                    self.lbl_title.configure(text="Не удалось прочитать видео")
                    self.lbl_meta.configure(text="Подробности в логе ниже")
                    self.lbl_lang.configure(text="")
                    self.status("Ошибка", BAD)
                    self.write_log(ev[1])
                    messagebox.showerror(APP_NAME, ev[1][:1500])
                elif kind == "task":
                    self._apply_task_patch(ev[1], ev[2])
                elif kind == "cut_prog":
                    self.cut_pb["value"] = max(0, min(1000, ev[1] * 10))
                    self.lbl_cut_status.configure(text=ev[2], foreground=ACCENT)
                elif kind == "cut_done":
                    self._on_cut_done(ev[1])
                elif kind == "cut_error":
                    self._on_cut_error(ev[1])
                elif kind == "aria_installed":
                    self._installing_aria = False
                    path = ev[1]
                    if path:
                        self.aria2_path = path
                        self.status("aria2c установлен — новые задачи пойдут с ускорением", GOOD)
                    else:
                        self.status("aria2c не установлен — качаю обычным способом", WARN)
                elif kind == "js_runtime":
                    self.js_args = ev[1] or []
                    lbl = js_runtime_label(self.js_args)
                    if lbl:
                        self.write_log(f"JS-рантайм YouTube: {lbl}")
                    else:
                        self.write_log("⚠ JS-рантайм для YouTube не найден — часть видео может "
                                       "не открыться (нужен Node.js/Deno или QuickJS)")
                elif kind == "ytdlp_result":
                    changed, msg, auto = ev[1], ev[2], ev[3]
                    self._updating_ytdlp = False
                    self.btn_upd_yt.configure(state="normal", text="⟳ yt-dlp")
                    if changed:
                        self.write_log("⟳ " + msg)
                        self.status("yt-dlp обновлён", GOOD)
                    elif not auto and msg:
                        self.write_log("yt-dlp: " + msg)
                        self.status("yt-dlp: обновление не удалось", WARN)
                    elif not auto:
                        self.write_log("yt-dlp уже последней версии")
                        self.status("yt-dlp уже последней версии", GOOD)
                    self.lbl_footer.configure(text=self._footer_text())
                elif kind == "ffmpeg_installed":
                    ff, ffdir = ev[1], ev[2]
                    self._installing_ffmpeg = False
                    if ff:
                        self.ffmpeg_path, self.ffmpeg_dir = ff, ffdir
                        self.btn_ffmpeg.configure(text="ffmpeg есть", state="disabled")
                        ver = ffmpeg_version(ff)
                        self.write_log(f"  ffmpeg: {ff}" + (f" — версия {ver}" if ver else ""))
                        self.status("ffmpeg установлен — можно скачивать", GOOD)
                    else:
                        self.btn_ffmpeg.configure(text="Установить ffmpeg", state="normal")
                        self.status("ffmpeg не установлен — доступно «Только звук (M4A)»", WARN)
                    self.lbl_footer.configure(text=self._footer_text())
        except queue.Empty:
            pass
        self._pump_tasks()
        self._maybe_pending_analyze()
        self.after(120, self._poll)

    def _maybe_pending_analyze(self) -> None:
        if not self.analyzing and self._pending_url:
            url = self._pending_url
            self._pending_url = None
            self.url_var.set(url)
            self.start_analyze()

    # ── анализ ссылки ────────────────────────────────────────────────────────
    def _after_url_paste(self) -> None:
        """После вставки ссылки сразу запускаем проверку."""
        if self.analyzing:
            return
        if "youtu" in self.url_var.get().strip().lower():
            self.after(120, self.start_analyze)

    def _update_analysis_ui(self) -> None:
        busy = self.analyzing
        self.btn_check.configure(state="disabled" if busy else "normal")
        self.btn_dl.configure(state="disabled" if busy or not self.info else "normal")

    def start_analyze(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            return
        if "youtu" not in url.lower():
            self.status("Это не похоже на ссылку YouTube", WARN)
            return
        if not YTDLP.is_file():
            messagebox.showerror(APP_NAME, "yt-dlp не найден. Подождите загрузку при старте "
                                           "или положите yt-dlp.exe в папку bin.")
            return
        if self.analyzing:
            self._pending_url = url
            return
        if self.cookies_var.get() == "yandex":
            if not self._prepare_yandex_cookies(force=False):
                self.status("Без cookies Яндекс.Браузера видео может не открыться", WARN)
                return
        try:
            cookie_args = self._cookie_args()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, str(exc))
            return
        extra_args = self.js_args or find_js_runtime()
        self.analyzing = True
        self._pending_url = None
        self.info = None
        self._update_analysis_ui()
        self.lbl_title.configure(text="Читаю метаданные…")
        self.lbl_meta.configure(text="—")
        self.lbl_lang.configure(text="")
        self.status("Читаю метаданные…", ACCENT)
        self.write_log(f"— проверяю {url}")
        threading.Thread(target=self._analyze_worker,
                         args=(url, cookie_args, extra_args), daemon=True).start()

    # ── cookies: yt-dlp + Яндекс.Браузер (через chromium-профиль) ───────────────
    def _ensure_js_args_now(self) -> list[str]:
        args = find_js_runtime()
        if args and not self.js_args:
            self.js_args = args
        return args

    def _cookie_args(self) -> list[str]:
        """Аргументы yt-dlp для выбранного источника cookies."""
        c = self.cookies_var.get()
        if c == "нет":
            return []
        if c == "yandex":
            if not YANDEX_COOKIES.is_file():
                raise RuntimeError("Cookies Яндекс.Браузера ещё не получены — нажмите «Проверить» "
                                   "с выбранным «yandex» или кнопку «↻ cookies».")
            return ["--cookies", str(YANDEX_COOKIES)]
        return ["--cookies-from-browser", c]

    def refresh_cookies_now(self) -> None:
        """Кнопка «↻ cookies»: перечитать cookies (для Яндекса — заново из профиля)."""
        if self.cookies_var.get() != "yandex":
            self.status("Кнопка «↻ cookies» нужна для источника «yandex»", MUTED)
            return
        if self._prepare_yandex_cookies(force=True):
            self.status("Cookies из Яндекс.Браузера обновлены", GOOD)

    def _export_yandex_cookies(self, profile: Path) -> bool:
        """Экспортирует cookies профиля Яндекс.Браузера в Netscape-файл силами yt-dlp."""
        try:
            YANDEX_COOKIES.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
        args = [str(YTDLP), "--no-warnings", "--no-playlist", "--skip-download",
                "--ignore-no-formats-error",
                "--cookies-from-browser", f"chromium:{profile}",
                "--cookies", str(YANDEX_COOKIES), url]
        try:
            proc = spawn(args)
            proc.communicate(timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            self.write_log(f"⚠ экспорт cookies: {exc}")
        try:
            return YANDEX_COOKIES.is_file() and YANDEX_COOKIES.stat().st_size > 4096
        except OSError:
            return False

    def _prepare_yandex_cookies(self, force: bool = False) -> bool:
        """Готовит файл cookies из Яндекс.Браузера. Если браузер открыт — предлагает
        закрыть его на несколько секунд и открывает обратно."""
        if not force and yandex_cookies_file_ok():
            return True
        prof = yandex_profile_dir()
        if not prof:
            messagebox.showerror(APP_NAME,
                                 "Яндекс.Браузер не найден на этом компьютере.\n"
                                 "Выберите другой браузер в поле «Cookies» или «нет».")
            return False
        browser_exe = None
        if yandex_cookies_locked(prof):
            if not messagebox.askyesno(
                    APP_NAME,
                    "Яндекс.Браузер сейчас открыт и не отдаёт файл cookies.\n\n"
                    "Закрыть его на несколько секунд, чтобы взять cookies?\n"
                    "Программа сама откроет браузер обратно — вкладки восстановятся."):
                return False
            browser_exe = find_yandex_exe()
            self.status("Закрываю Яндекс.Браузер для чтения cookies…", ACCENT)
            self.write_log("— закрываю Яндекс.Браузер на время чтения cookies…")
            self.update()
            close_browser_gracefully("browser.exe", 12.0)
            time.sleep(0.8)
        try:
            self.status("Читаю cookies из Яндекс.Браузера…", ACCENT)
            self.update()
            ok = self._export_yandex_cookies(prof)
        finally:
            if browser_exe:
                try:
                    subprocess.Popen([browser_exe], close_fds=True)
                    self.write_log("— Яндекс.Браузер открыт снова")
                except OSError as exc:
                    self.write_log(f"⚠ не удалось открыть Яндекс.Браузер обратно: {exc}")
        if ok:
            try:
                size = YANDEX_COOKIES.stat().st_size
            except OSError:
                size = 0
            self.write_log(f"✓ cookies из Яндекс.Браузера получены ({fmt_bytes(size)})")
            return True
        self.status("Не удалось получить cookies", BAD)
        messagebox.showerror(APP_NAME,
                             "Не удалось прочитать cookies из Яндекс.Браузера.\n"
                             "Проверьте, что браузер закрыт, и нажмите «↻ cookies» ещё раз.")
        return False

    def _analyze_worker(self, url: str, cookie_args: list[str], extra_args: list[str]) -> None:
        try:
            info = analyze(url, cookie_args, lambda m: self.q.put(("log", m)), extra_args)
            self.q.put(("analyzed", info))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("analyze_error", f"Не удалось прочитать видео:\n{exc}"))

    def on_analyzed(self, info: dict) -> None:
        self.analyzing = False
        self.info = info
        self._update_analysis_ui()
        self.lbl_title.configure(text=info["title"])
        meta = " · ".join(x for x in [info["uploader"], fmt_dur(info["duration"])] if x)
        if info.get("is_live"):
            meta += " · ПРЯМОЙ ЭФИР (может не скачаться корректно)"
        self.lbl_meta.configure(text=meta or "—")

        v = info["video_choices"]
        a = info["audio_choices"]
        self.cb_video["values"] = [c["label"] for c in v]
        self.cb_audio["values"] = [c["label"] for c in a]

        vi, ai = pick_default_video(v), pick_default_audio(a)
        if vi >= 0:
            self.cb_video.current(vi)
            self.on_video_selected()
        if ai >= 0:
            self.cb_audio.current(ai)

        ru = [c for c in a if c["code"] == "ru"]
        if ru:
            kind = "оригинал" if ru[0]["orig"] else "автодубляж"
            self.lbl_lang.configure(
                text=f"✓ Русская дорожка есть ({kind}, {ru[0]['ext'].upper()} "
                     f"{ru[0]['abr']:.0f} кбит/с) — выбрана по умолчанию",
                foreground=GOOD)
            self.write_log(f"Русская дорожка: {ru[0]['id']} ({ru[0]['ext']}, "
                           f"{ru[0]['abr']:.0f} кбит/с) — {kind}")
        else:
            self.lbl_lang.configure(
                text="⚠ Русского автодубляжа у этого видео нет — доступны другие дорожки",
                foreground=WARN)
            self.write_log("Русской дорожки не найдено.")

        self.write_log(f"Найдено дорожек: {len(a)}; вариантов качества: {len(v)}")
        self.status("Проверено. Выберите параметры и нажмите «Скачать → в очередь»", GOOD)
        self._update_analysis_ui()

    # ── параметры ────────────────────────────────────────────────────────────
    def pick_folder(self) -> None:
        d = filedialog.askdirectory(initialdir=self.folder_var.get() or DEFAULT_FOLDER)
        if d:
            self.folder_var.set(d)

    def on_video_selected(self, _event=None) -> None:
        """Для VP9/VP8 лучше MKV: mp4 с ними совместим не везде."""
        if self.mode_var.get() != "av" or not self.info:
            return
        i = self.cb_video.current()
        if i < 0:
            return
        fam = self.info["video_choices"][i]["family"]
        want = "mkv" if fam in ("VP9", "VP8") else "mp4"
        if self.container_var.get() != want:
            self.container_var.set(want)
            self.write_log(f"контейнер → {want} (кодек {fam})")

    def on_mode_change(self) -> None:
        if self.mode_var.get() == "audio":
            self.cb_container["values"] = ["m4a", "mp3"]
            if self.container_var.get() not in ("m4a", "mp3"):
                self.container_var.set("m4a")
            self.cb_video.configure(state="disabled")
        else:
            self.cb_container["values"] = ["mp4", "mkv"]
            if self.container_var.get() not in ("mp4", "mkv"):
                self.container_var.set("mp4")
            self.cb_video.configure(state="readonly")
            self.on_video_selected()

    def on_parallel_changed(self, _event=None) -> None:
        try:
            par = int(self.parallel_var.get())
        except ValueError:
            par = 2
        self.cfg["parallel"] = par
        save_config(self.cfg)
        self._pump_tasks()

    # ── ускорение загрузки (aria2c, несколько соединений на файл) ────────────
    def aria_threads(self) -> int:
        try:
            return ARIA2_THREADS[ARIA2_LABELS.index(self.aria_var.get())]
        except (ValueError, AttributeError):
            return 0

    def on_aria_changed(self, _event=None) -> None:
        th = self.aria_threads()
        self.cfg["aria_threads"] = th
        save_config(self.cfg)
        if th > 0:
            self.write_log(f"— ускорение: {th} соединений на файл (aria2c)")
            if not self.aria2_path and not self._installing_aria:
                self._start_aria_install()
            elif self.aria2_path:
                self.status(f"Ускорение: {th} соединений на файл (aria2c)", GOOD)
        else:
            self.write_log("— ускорение выключено (обычная загрузка)")

    def _aria_log(self, msg: str) -> None:
        self.q.put(("log", msg))
        if "%" in msg:
            self.q.put(("status", "Установка aria2c · " + msg.strip(), ACCENT))

    def _start_aria_install(self) -> None:
        if self._installing_aria or self.aria2_path:
            return
        self._installing_aria = True

        def work():
            path = ensure_aria2c(self._aria_log)
            self.q.put(("aria_installed", path))

        threading.Thread(target=work, daemon=True).start()

    def trim_range(self) -> tuple[float | None, float | None]:
        start = parse_timecode(self.trim_start_var.get())
        end = parse_timecode(self.trim_end_var.get())
        if start is not None and end is not None and end <= start:
            raise ValueError("Конец обрезки должен быть позже начала")
        return start, end

    def build_cmd(self) -> tuple[list[str], dict]:
        v = self.info["video_choices"][self.cb_video.current()] if self.cb_video.current() >= 0 else None
        a = self.info["audio_choices"][self.cb_audio.current()] if self.cb_audio.current() >= 0 else None
        if not a:
            raise RuntimeError("Не выбрана звуковая дорожка")
        folder = Path(self.folder_var.get() or DEFAULT_FOLDER)
        folder.mkdir(parents=True, exist_ok=True)

        start, end = self.trim_range()
        trimmed = start is not None or end is not None
        name = "%(title).150B [%(id)s] (фрагмент).%(ext)s" if trimmed \
            else "%(title).150B [%(id)s].%(ext)s"

        cmd = [str(YTDLP), "--no-warnings", "--no-playlist", "--no-simulate", "--newline",
               "--encoding", "utf-8",
               "--progress", "--progress-template", PROG_TPL,
               "--print", "after_move:@DONE|%(filepath)s",
               "-o", str(folder / name)]
        if self.ffmpeg_dir:
            cmd += ["--ffmpeg-location", self.ffmpeg_dir]
        cmd += self._cookie_args()
        cmd += (self.js_args or self._ensure_js_args_now())

        if trimmed:
            section = f"*{'0' if start is None else fmt_tc(start)}-" \
                      f"{'inf' if end is None else fmt_tc(end)}"
            cmd += ["--download-sections", section]
            if self.trim_precise_var.get():
                cmd += ["--force-keyframes-at-cuts"]

        audio_only = self.mode_var.get() == "audio"
        set_lang = a["code"] not in ("und", "", None)
        if not self.ffmpeg_path:
            if not audio_only:
                raise RuntimeError(
                    "Для «Видео + звук» нужен ffmpeg.\n\n"
                    "Без него YouTube отдаёт дорожки отдельными файлами, и склеить их "
                    "в один MP4 невозможно — приложение сохранило бы видео и звук "
                    "двумя файлами.\n\n"
                    "Поставьте ffmpeg (choco install ffmpeg) или выберите "
                    "«Только звук (без видео)».")
            if self.container_var.get() == "mp3":
                raise RuntimeError(
                    "Для MP3 нужен ffmpeg (перекодирование).\n"
                    "Поставьте ffmpeg или выберите формат M4A — он сохраняется без "
                    "перекодирования.")
        if audio_only:
            container = self.container_var.get()
            cmd += ["-f", a["id"], "--extract-audio", "--audio-format", container,
                    "--audio-quality", "0"]
            if set_lang:
                cmd += ["--postprocessor-args",
                        f"ExtractAudio:-metadata:s:a:0 language={iso639_2(a['code'])}"]
        else:
            if not v:
                raise RuntimeError("Не выбрано качество видео")
            container = "mkv" if v["family"] == "VP9" else self.container_var.get()
            cmd += ["-f", f"{v['id']}+{a['id']}", "--merge-output-format", container]
            if set_lang:
                cmd += ["--postprocessor-args",
                        f"Merger:-metadata:s:a:0 language={iso639_2(a['code'])}"]
        threads = self.aria_threads()
        aria = None
        if threads > 0 and self.aria2_path and Path(self.aria2_path).is_file():
            aria = self.aria2_path
        if aria:
            cmd += ["--downloader", f"aria2c:{aria}",
                    "--downloader-args",
                    f"aria2c:-x {threads} -s {threads} -k 1M --console-log-level=error "
                    f"--summary-interval=0"]
        cmd.append(self.url_var.get().strip())
        return cmd, {"video": v, "audio": a, "container": container,
                     "trim": (start, end), "aria": threads if aria else 0,
                     "aria_wanted": threads}

    # ── очередь загрузок ─────────────────────────────────────────────────────
    def start_download(self) -> None:
        """Добавляет текущую проверенную ссылку в очередь и очищает поле для следующей."""
        if self.analyzing or not self.info:
            return
        try:
            cmd, sel = self.build_cmd()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, str(exc))
            return
        self.cfg.update({"folder": self.folder_var.get(), "cookies": self.cookies_var.get(),
                         "mode": self.mode_var.get(), "aria_threads": self.aria_threads()})
        save_config(self.cfg)

        tid = self._next_tid
        self._next_tid += 1
        mode = self.mode_var.get()
        a = sel["audio"]
        v = sel["video"]
        code = a["code"]
        lang = "RU" if code == "ru" else (code.upper()[:3] if code and code != "und" else "—")
        if mode == "av" and v:
            what = f"Видео {v['height']}p · {sel['container'].upper()}"
        else:
            what = f"Аудио {sel['container'].upper()}"
        what += f" · {lang}"

        ctx = {"folder": self.folder_var.get() or DEFAULT_FOLDER,
               "audio_only": mode == "audio", "mode": mode,
               "vid": (self.info or {}).get("id")}
        stale = self._cleanup_fragments(ctx)
        if stale:
            self.write_log(f"— подчистил остатки прошлых попыток: {stale}")

        task = {
            "tid": tid, "num": tid, "title": self.info["title"], "what": what,
            "mode": mode, "container": sel["container"], "sel": sel, "cmd": cmd, "ctx": ctx,
            "state": "queued", "phase": "", "pct": 0.0, "text": "", "path": None,
            "error": "", "proc": None, "started": False, "stop_requested": False,
            "last_file": None,
        }
        self.tasks[tid] = task
        self.task_order.append(tid)
        self.tree.insert("", "end", iid=str(tid), values=self._row_values(task), tags=("queued",))
        self.write_log(f"＋ [{tid}] в очередь: {self.info['title'][:70]}")
        if mode == "audio":
            self.write_log(f"   [{tid}] только звук → {sel['container']} · "
                           f"{a['label']} (формат {a['id']})")
        else:
            self.write_log(f"   [{tid}] {v['label'] if v else 'видео'} + {a['label']} "
                           f"(потоки {v['id'] if v else '?'}+{a['id']})")
        t0, t1 = sel["trim"]
        if t0 is not None or t1 is not None:
            self.write_log(f"   [{tid}] обрезка: {'начало' if t0 is None else fmt_tc(t0)} … "
                           f"{'конец' if t1 is None else fmt_tc(t1)}"
                           f"{' (точная)' if self.trim_precise_var.get() else ''}")
        if sel.get("aria"):
            self.write_log(f"   [{tid}] ускорение: aria2c ×{sel['aria']} соединений на файл")
        elif sel.get("aria_wanted"):
            self.write_log(f"   [{tid}] ⚠ aria2c ещё не установлен — качаю в 1 соединение")
            self._start_aria_install()

        # готовим поле под следующую ссылку
        self.url_var.set("")
        self.info = None
        self.lbl_title.configure(text="Ссылка ещё не проверена")
        self.lbl_meta.configure(text="Вставьте следующую ссылку — анализ запустится сам")
        self.lbl_lang.configure(text="")
        self.cb_video["values"] = []
        self.cb_audio["values"] = []
        self.cb_video.set("")
        self.cb_audio.set("")
        self._update_analysis_ui()
        self.entry.focus_set()
        self._pump_tasks()
        self._update_queue_info()
        self.status(f"Добавлено в очередь. Идёт: {self._running_count()}. "
                    f"Можно сразу вставлять следующую ссылку.", GOOD)

    def _parallel_limit(self) -> int:
        try:
            return max(1, int(self.parallel_var.get()))
        except (TypeError, ValueError):
            return 2

    def _running_count(self) -> int:
        return sum(1 for t in self.tasks.values() if t["state"] == "running")

    def _pump_tasks(self) -> None:
        limit = self._parallel_limit()
        running = self._running_count()
        for tid in self.task_order:
            if running >= limit:
                break
            t = self.tasks.get(tid)
            if t and t["state"] == "queued" and not t.get("started"):
                t["started"] = True
                t["state"] = "running"
                t["phase"] = "Запуск…"
                t["pct"] = 0.0
                self._update_row(t)
                threading.Thread(target=self._task_worker, args=(tid,), daemon=True).start()
                running += 1
        self._update_queue_info()

    def _task_worker(self, tid: int) -> None:
        t = self.tasks.get(tid)
        if not t:
            return
        sel = t["sel"]
        ctx = t["ctx"]
        cmd = t["cmd"]
        tag = f"[{t['num']}] "
        proc = None
        try:
            proc = spawn(cmd)
            t["proc"] = proc
            if t.get("stop_requested"):
                kill_tree(proc)
            for raw in iter(proc.stdout.readline, b""):
                line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
                if not line:
                    continue
                if line.startswith("@P|"):
                    pct, text = self._parse_dl_progress(line[3:].split("|"))
                    self.q.put(("task", tid, {"pct": pct, "text": text, "phase": "Скачивание"}))
                elif line.startswith("@DONE|"):
                    t["last_file"] = Path(line[6:].strip())
                else:
                    if "[Merger]" in line or "Merging formats" in line:
                        self.q.put(("task", tid, {"phase": "Склейка"}))
                    elif "[ExtractAudio]" in line:
                        self.q.put(("task", tid, {"phase": "Извлечение звука"}))
                    self.q.put(("log", tag + line))
            rc = proc.wait()
            if rc == 0:
                path = t.get("last_file")
                if not (path and Path(path).exists()):
                    path = self._find_output(ctx)
                ok = bool(path and Path(path).exists())
                if ok:
                    self._tag_and_report(path, sel, tag)
                    ok = self._verify_output(path, ctx, tag)
                if ok:
                    dropped = self._cleanup_fragments(ctx, keep=path)
                    if dropped:
                        self.q.put(("log", tag + f"убрано служебных файлов: {dropped}"))
                else:
                    left = self._find_fragments(ctx)
                    if left:
                        self.q.put(("log", tag + "⚠ Потоки остались отдельными файлами: "
                                                   + ", ".join(p.name for p in left)))
                if ok:
                    self.q.put(("task", tid, {"state": "done", "pct": 100.0, "phase": "Готово",
                                              "path": path, "text": ""}))
                else:
                    self.q.put(("task", tid, {"state": "error", "phase": "Ошибка",
                                              "error": "склейка не удалась"}))
                    self.q.put(("log", tag + "⚠ Не удалось получить один файл с видео и звуком"))
            elif t.get("stop_requested"):
                dropped = self._cleanup_fragments(ctx)
                self.q.put(("log", tag + "остановлено" + (
                    f", удалено недокачанных файлов: {dropped}" if dropped else "")))
                self.q.put(("task", tid, {"state": "stopped", "phase": "Остановлено",
                                          "pct": t.get("pct", 0.0), "text": ""}))
            else:
                self.q.put(("task", tid, {"state": "error", "phase": "Ошибка",
                                          "error": f"yt-dlp код {rc}", "text": ""}))
                self.q.put(("log", tag + f"⚠ yt-dlp завершился с кодом {rc} — "
                                           f"подробности в логе выше"))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("task", tid, {"state": "error", "phase": "Ошибка", "error": str(exc),
                                      "text": ""}))
            self.q.put(("log", tag + f"⚠ сбой загрузки: {exc}"))
        finally:
            t["proc"] = None
            t["started"] = False
            try:
                if proc and proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass

    def _parse_dl_progress(self, parts: list[str]) -> tuple[float, str]:
        def num(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return 0.0

        downloaded = num(parts[0])
        total = num(parts[1]) or num(parts[2])
        speed = num(parts[3])
        eta = parts[4] if len(parts) > 4 else ""
        frag_i, frag_n = num(parts[5]), num(parts[6])

        if total > 0:
            pct = downloaded / total * 100
        elif frag_n > 0:
            pct = frag_i / frag_n * 100
        else:
            pct = 0.0
        bits = []
        if speed:
            bits.append(f"{fmt_bytes(speed)}/с")
        e = fmt_eta(eta)
        if e:
            bits.append(e)
        return max(0.0, min(100.0, pct)), " · ".join(bits)

    @staticmethod
    def _bar(pct: float, width: int = 8) -> str:
        pct = max(0.0, min(100.0, float(pct or 0)))
        filled = int(round(pct / 100 * width))
        return "█" * filled + "░" * (width - filled)

    def _row_values(self, t: dict) -> tuple:
        state = t.get("state", "queued")
        pct = float(t.get("pct") or 0.0)
        if state == "queued":
            prog = "—"
            st = "В очереди"
        else:
            prog = f"{self._bar(pct)} {pct:3.0f}%"
            if state == "running":
                st = t.get("phase") or "Скачивание"
                if t.get("text"):
                    st += " · " + t["text"]
            elif state == "done":
                st = "Готово"
            elif state == "stopped":
                st = "Остановлено"
            else:
                reason = t.get("error") or ""
                if len(reason) > 26:
                    reason = reason[:25] + "…"
                st = "Ошибка" + (f": {reason}" if reason else "")
        title = t.get("title") or ""
        return (t["num"], title, t.get("what", ""), prog, st)

    def _update_row(self, t: dict) -> None:
        iid = str(t["tid"])
        if not self.tree.exists(iid):
            return
        try:
            self.tree.item(iid, values=self._row_values(t), tags=(t.get("state", "queued"),))
        except tk.TclError:
            pass

    def _apply_task_patch(self, tid: int, patch: dict) -> None:
        t = self.tasks.get(tid)
        if not t:
            return
        t.update(patch)
        if patch.get("state") == "done" and t.get("path"):
            self.last_file = Path(t["path"])
            if not self.file_var.get().strip():
                self.file_var.set(str(t["path"]))
                self.on_file_selected()
        self._update_row(t)
        self._update_queue_info()

    def _update_queue_info(self) -> None:
        ts = list(self.tasks.values())
        if not ts:
            self.lbl_queue_info.configure(text="Очередь пуста — проверьте ссылку и нажмите "
                                               "«Скачать → в очередь»")
            return
        run = sum(1 for t in ts if t["state"] == "running")
        q = sum(1 for t in ts if t["state"] == "queued")
        done = sum(1 for t in ts if t["state"] == "done")
        err = sum(1 for t in ts if t["state"] == "error")
        stop = sum(1 for t in ts if t["state"] == "stopped")
        parts = [f"всего: {len(ts)}"]
        if run:
            parts.append(f"идёт: {run}")
        if q:
            parts.append(f"в очереди: {q}")
        if done:
            parts.append(f"готово: {done}")
        if err:
            parts.append(f"ошибок: {err}")
        if stop:
            parts.append(f"остановлено: {stop}")
        self.lbl_queue_info.configure(text="  ·  ".join(parts))

    def _selected_tids(self) -> list[int]:
        out = []
        for iid in self.tree.selection():
            try:
                out.append(int(iid))
            except ValueError:
                pass
        return out

    def stop_selected(self) -> None:
        tids = self._selected_tids()
        if not tids:
            self.status("Выберите задачу в очереди (клик по строке)", WARN)
            return
        for tid in tids:
            t = self.tasks.get(tid)
            if not t:
                continue
            if t["state"] == "running":
                t["stop_requested"] = True
                proc = t.get("proc")
                if proc:
                    kill_tree(proc)
                self.write_log(f"[{t['num']}] — останавливаю…")
            elif t["state"] == "queued":
                t["state"] = "stopped"
                t["phase"] = "Остановлено"
                self._update_row(t)
        self._update_queue_info()

    def retry_selected(self) -> None:
        tids = self._selected_tids()
        n = 0
        for tid in tids:
            t = self.tasks.get(tid)
            if t and t["state"] in ("error", "stopped"):
                t.update({"state": "queued", "phase": "", "pct": 0.0, "text": "", "path": None,
                          "error": "", "started": False, "stop_requested": False,
                          "last_file": None})
                self._update_row(t)
                n += 1
        if not n:
            self.status("Нет выбранных остановленных или ошибочных задач", MUTED)
            return
        self.write_log(f"— повторяю задач: {n}")
        self._pump_tasks()
        self._update_queue_info()

    def remove_selected(self) -> None:
        tids = self._selected_tids()
        if not tids:
            return
        for tid in tids:
            t = self.tasks.get(tid)
            if t:
                if t["state"] == "running":
                    t["stop_requested"] = True
                    proc = t.get("proc")
                    if proc:
                        kill_tree(proc)
                    self._cleanup_fragments(t["ctx"])
            self.tasks.pop(tid, None)
            if tid in self.task_order:
                self.task_order.remove(tid)
            if self.tree.exists(str(tid)):
                self.tree.delete(str(tid))
        self.write_log(f"— убрано из очереди: {len(tids)}")
        self._pump_tasks()
        self._update_queue_info()

    def clear_finished(self) -> None:
        removed = 0
        for tid in list(self.task_order):
            t = self.tasks.get(tid)
            if t and t["state"] in ("done", "error", "stopped"):
                self.tasks.pop(tid, None)
                self.task_order.remove(tid)
                if self.tree.exists(str(tid)):
                    self.tree.delete(str(tid))
                removed += 1
        if removed:
            self.write_log(f"— очищено завершённых задач: {removed}")
            self._update_queue_info()

    def open_selected_file(self) -> None:
        tids = self._selected_tids()
        for tid in tids:
            t = self.tasks.get(tid)
            path = (t or {}).get("path")
            if path and Path(path).exists():
                try:
                    os.startfile(str(path))  # noqa: S606
                except OSError as exc:
                    self.write_log(f"Не удалось открыть файл: {exc}")
                return
        self.status("У выбранной задачи ещё нет готового файла", MUTED)

    def open_folder(self) -> None:
        target = None
        tids = self._selected_tids()
        if tids:
            p = (self.tasks.get(tids[0]) or {}).get("path")
            if p and Path(p).exists():
                target = Path(p).parent
        if target is None and self.last_file and Path(self.last_file).exists():
            target = Path(self.last_file).parent
        if target is None:
            target = Path(self.folder_var.get() or DEFAULT_FOLDER)
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))  # noqa: S606
        except OSError as exc:
            self.write_log(f"Не удалось открыть папку: {exc}")

    def _on_tree_double(self, _event=None) -> None:
        self.open_selected_file()

    def _on_tree_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            try:
                self._tree_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self._tree_menu.grab_release()
        return "break"

    def _find_output(self, ctx: dict) -> Path | None:
        folder = Path(ctx["folder"])
        vid = ctx.get("vid") or ""
        audio_only = bool(ctx.get("audio_only"))
        needle = f"[{vid}]"
        candidates = []
        try:
            entries = list(folder.iterdir())
        except OSError:
            return None
        for p in entries:
            if not p.is_file() or p.suffix.lower() in (".part", ".ytdl", ".temp"):
                continue
            if re.search(r"\.f[\d-]+\.", p.name):  # отдельный поток, а не склейка
                continue
            if vid and needle not in p.name:
                continue
            suffix = p.suffix.lower()
            if audio_only and suffix not in (".m4a", ".mp3", ".opus", ".ogg"):
                continue
            if not audio_only and suffix not in (".mp4", ".mkv", ".webm"):
                continue
            candidates.append(p)
        return max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None

    # ── служебные файлы yt-dlp (отдельные потоки) ────────────────────────────
    def _find_fragments(self, ctx: dict, keep: Path | None = None) -> list[Path]:
        """Недокачанные части и раздельные потоки (foo.f137.mp4, *.part, *.ytdl)."""
        folder = Path(ctx.get("folder") or DEFAULT_FOLDER)
        vid = ctx.get("vid") or ""
        keep_name = Path(keep).name if keep else None
        found: list[Path] = []
        try:
            entries = list(folder.iterdir())
        except OSError:
            return found
        for p in entries:
            if not p.is_file() or p.name == keep_name:
                continue
            if vid and f"[{vid}]" not in p.name:
                continue
            if p.suffix.lower() in (".part", ".ytdl", ".temp") or re.search(r"\.f[\d-]+\.", p.name):
                found.append(p)
        return found

    def _cleanup_fragments(self, ctx: dict, keep: Path | None = None) -> int:
        removed = 0
        for p in self._find_fragments(ctx, keep):
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    def _verify_output(self, path: Path, ctx: dict, tag: str = "") -> bool:
        """Проверяет, что получился один файл с нужным набором дорожек."""
        media = probe_media(path)
        if not media:
            return True  # нет ffprobe — не мешаем работать
        if ctx.get("mode") == "audio":
            if media.get("video"):
                self.q.put(("log", tag + "⚠ В файле оказалось видео — ожидался только звук"))
            return True
        if not media.get("video") or not media.get("audio"):
            missing = "видео" if not media.get("video") else "звука"
            self.q.put(("log", tag + f"⚠ В итоговом файле нет {missing} — склейка не удалась"))
            return False
        return True

    def _tag_and_report(self, path: Path, sel: dict, tag: str = "") -> None:
        code = sel["audio"]["code"]
        size = path.stat().st_size if path.exists() else 0
        self.q.put(("log", tag + f"✓ {path.name}  ({fmt_bytes(size)})"))
        probe = shutil.which("ffprobe")
        if probe and path.suffix.lower() in (".mp4", ".mkv", ".m4a", ".webm", ".mp3"):
            try:
                out = subprocess.run(
                    [probe, "-v", "error", "-select_streams", "a:0",
                     "-show_entries", "stream_tags=language:stream=codec_name,channels",
                     "-of", "default=noprint_wrappers=1", str(path)],
                    capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60)
                txt = out.stdout.decode("utf-8", "replace")
                tag_l = re.search(r"TAG:language=(\S+)", txt)
                have = tag_l.group(1) if tag_l else "—"
                mark = ""
                if code not in ("und", "", None):
                    want3 = iso639_2(code)
                    mark = "  ✓" if have == want3 or have.startswith(code[:2]) else "  ⚠"
                self.q.put(("log", tag + f"  звук: {codec_guess(txt)}, тег языка: {have}{mark}"))
            except (OSError, subprocess.SubprocessError):
                pass

    # ── вырезание фрагмента из файла ─────────────────────────────────────────
    def pick_file(self) -> None:
        start_dir = self.folder_var.get() or DEFAULT_FOLDER
        if not Path(start_dir).is_dir():
            start_dir = str(Path.home())
        chosen = filedialog.askopenfilename(
            initialdir=start_dir,
            filetypes=[("Видео и аудио",
                        "*.mp4 *.mkv *.webm *.mov *.m4a *.mp3 *.opus *.ogg *.aac *.flac *.wav"),
                       ("Все файлы", "*.*")])
        if chosen:
            self.file_var.set(chosen)
            self.on_file_selected()

    def on_file_selected(self, _event=None) -> None:
        path = Path(self.file_var.get().strip())
        if not path.is_file():
            self.lbl_file.configure(text="Файл не найден", foreground=BAD)
            return
        size = fmt_bytes(path.stat().st_size)
        self.lbl_file.configure(
            text=f"{path.name}  ·  {size}  ·  {describe_media(path)}", foreground=FG)
        self.lbl_hint_cut.configure(text="", foreground=MUTED)

    def build_cut_cmd(self, src: Path, start: float, end: float | None,
                      what: str, precise: bool, media: dict) -> tuple[list[str], Path]:
        ff = self.ffmpeg_path
        if not ff:
            raise RuntimeError("ffmpeg не найден — без него вырезать нельзя.\n"
                               "Установите: choco install ffmpeg")
        ext = src.suffix.lower().lstrip(".")
        vcodec = ((media.get("video") or {}).get("codec_name") or "").lower()
        acodec = ((media.get("audio") or {}).get("codec_name") or "").lower()
        has_video = bool(media.get("video"))
        has_audio = bool(media.get("audio"))

        if what in ("av", "v") and not has_video:
            raise ValueError("В этом файле нет видеодорожки — выберите «Только звук»")
        if what in ("av", "a_m4a", "a_mp3") and not has_audio:
            raise ValueError("В этом файле нет звуковой дорожки")

        if what in ("av", "v"):
            out_ext = "mkv" if ext in ("mkv", "webm") else "mp4"
        elif what == "a_m4a":
            out_ext = "m4a"
        else:
            out_ext = "mp3"

        base_stem = re.sub(r"\s*\(фрагмент(?: \d+)?\)$", "", src.stem)
        out = src.with_name(f"{base_stem} (фрагмент).{out_ext}")
        n = 2
        while out.exists():
            out = src.with_name(f"{base_stem} (фрагмент {n}).{out_ext}")
            n += 1
        args = [ff, "-hide_banner", "-v", "error", "-nostdin", "-y",
                "-ss", fmt_tc(start), "-i", str(src)]
        duration = (end - start) if end else None
        if duration:
            args += ["-t", f"{duration:.3f}"]

        if what == "av":
            args += ["-map", "0:v:0", "-map", "0:a:0"]
        elif what == "v":
            args += ["-map", "0:v:0", "-an"]
        else:
            args += ["-map", "0:a:0", "-vn"]

        if what in ("av", "v"):
            if precise or (what == "v" and vcodec in ("vp9", "av1", "vp8")):
                args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                         "-pix_fmt", "yuv420p"]
            else:
                args += ["-c:v", "copy"]
        if what == "av":
            if precise:
                args += ["-c:a", "aac", "-b:a", "192k"]
            else:
                args += ["-c:a", "copy"]
        elif what == "a_m4a":
            if precise or acodec not in ("aac", "alac"):
                args += ["-c:a", "aac", "-b:a", "192k"]
            else:
                args += ["-c:a", "copy"]
        elif what == "a_mp3":
            args += ["-c:a", "libmp3lame", "-b:a", "192k"]

        if out_ext in ("mp4", "m4a"):
            args += ["-movflags", "+faststart"]
        args += ["-progress", "pipe:1", "-nostats", str(out)]
        return args, out

    def start_cut(self) -> None:
        if self.cut_busy:
            return
        try:
            src = Path(self.file_var.get().strip())
            if not src.is_file():
                raise ValueError("Выберите файл для обрезки")
            start = parse_timecode(self.cut_start_var.get()) or 0.0
            end = parse_timecode(self.cut_end_var.get())
            if end is not None and end <= start:
                raise ValueError("«По» должно быть позже «С»")
            media = probe_media(src)
            dur = float(media.get("duration") or 0)
            if dur and start >= dur:
                raise ValueError(f"«С» ({fmt_tc(start)}) за пределами файла "
                                 f"(длительность {fmt_dur(dur)})")
            if end is None:
                end = dur or None
            if dur and end and end > dur + 0.5:
                raise ValueError(f"«По» ({fmt_tc(end)}) больше длительности файла "
                                 f"({fmt_dur(dur)})")
            idx = self.cb_cut_what.current()
            what = {0: "av", 1: "a_m4a", 2: "a_mp3", 3: "v"}.get(idx, "av")
            args, out = self.build_cut_cmd(src, start, end, what, self.cut_precise_var.get(), media)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, str(exc))
            return

        self.cut_busy = True
        self._cut_stopping = False
        self.cut_target = out
        self._update_cut_ui()
        self.cut_pb["value"] = 0
        self.lbl_cut_status.configure(text="Вырезаю фрагмент…", foreground=ACCENT)
        self.write_log(f"— вырезаю {fmt_tc(start)} … {fmt_tc(end) if end else 'конец'} "
                       f"→ {out.name}")
        threading.Thread(target=self._cut_worker,
                         args=(args, out, (end - start) if end else dur), daemon=True).start()

    def _update_cut_ui(self) -> None:
        self.btn_cut.configure(state="disabled" if self.cut_busy else "normal")
        self.btn_cut_stop.configure(state="normal" if self.cut_busy else "disabled")

    def _cut_worker(self, args: list[str], out: Path, duration: float) -> None:
        proc = None
        try:
            proc = spawn(args)
            self.cut_proc = proc
            for raw in iter(proc.stdout.readline, b""):
                line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
                if not line:
                    continue
                key, _, value = line.partition("=")
                if key in ("out_time_us", "out_time_ms") and duration > 0:
                    try:
                        sec = float(value) / (1_000_000 if key == "out_time_us" else 1_000)
                    except ValueError:
                        continue
                    sec = min(sec, duration)
                    pct = sec / duration * 100
                    self.q.put(("cut_prog", pct,
                                f"{pct:5.1f}% · {fmt_dur(sec)} / {fmt_dur(duration)}"))
                elif key == "progress":
                    if value == "end":
                        self.q.put(("cut_prog", 100.0, "100% · готово"))
                elif "=" not in line:
                    self.q.put(("log", line))
            rc = proc.wait()
            if rc == 0 and out.exists():
                self.q.put(("log", f"✓ {out.name}  ({fmt_bytes(out.stat().st_size)})"))
                self.q.put(("cut_done", out))
            elif self._cut_stopping:
                self.q.put(("log", "(обрезка прервана пользователем)"))
                self.q.put(("cut_error", "Остановлено"))
            else:
                self.q.put(("cut_error", f"ffmpeg завершился с кодом {rc}. "
                                         f"Подробности в логе выше."))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("cut_error", f"Сбой обрезки: {exc}"))
        finally:
            self.cut_proc = None

    def _on_cut_done(self, path) -> None:
        self.cut_busy = False
        self._update_cut_ui()
        self.cut_last_file = Path(path)
        self.last_file = Path(path)
        self.cut_pb["value"] = 1000
        self.lbl_cut_status.configure(text=f"Готово: {Path(path).name}", foreground=GOOD)
        self.status(f"Фрагмент сохранён: {Path(path).name}", GOOD)
        if not self.file_var.get().strip():
            self.file_var.set(str(path))
            self.on_file_selected()

    def _on_cut_error(self, msg: str) -> None:
        self.cut_busy = False
        self._update_cut_ui()
        if self._cut_stopping:
            self.lbl_cut_status.configure(text="Остановлено", foreground=WARN)
            return
        self.lbl_cut_status.configure(text="Ошибка", foreground=BAD)
        self.write_log(msg)
        messagebox.showerror(APP_NAME, msg[:1500])

    def stop_cut(self) -> None:
        if self.cut_proc:
            self._cut_stopping = True
            self.write_log("— останавливаю обрезку…")
            kill_tree(self.cut_proc)
            target = getattr(self, "cut_target", None)
            if target:
                try:
                    Path(target).unlink(missing_ok=True)
                except OSError:
                    pass
        self.cut_busy = False
        self._update_cut_ui()


def codec_guess(txt: str) -> str:
    m = re.search(r"codec_name=(\S+)", txt)
    ch = re.search(r"channels=(\d+)", txt)
    name = (m.group(1) if m else "?").upper()
    return f"{name}/{ch.group(1)}ch" if ch else name


# ── CLI-режим для проверки логики ────────────────────────────────────────────
def selftest(url: str, out_path: str | None = None) -> int:
    lines: list[str] = []

    def out(text: str = "") -> None:
        lines.append(text)
        print(text)

    if not YTDLP.is_file():
        ensure_ytdlp(lambda m: None)  # скачает yt-dlp.exe в bin рядом с exe/скриптом
    if not YTDLP.is_file():
        out("yt-dlp.exe не найден: " + str(YTDLP))
        _write_report(out_path, lines)
        return 1
    try:
        out("Анализ: " + url)
        info = analyze(url, None)
        out("\nНазвание: " + info["title"])
        out(f"Автор:    {info['uploader']}   Длительность: {fmt_dur(info['duration'])}")

        out("\nВидео:")
        dv = pick_default_video(info["video_choices"])
        for i, c in enumerate(info["video_choices"]):
            out(f"  [{'*' if i == dv else ' '}] {i:2d}. {c['label']}   (id={c['id']})")

        out("\nАудио:")
        da = pick_default_audio(info["audio_choices"])
        for i, c in enumerate(info["audio_choices"]):
            out(f"  [{'*' if i == da else ' '}] {i:2d}. {c['label']}   (id={c['id']}, "
                f"lang={c['code']})")
        if not info["audio_choices"]:
            raise RuntimeError("не найдено ни одной звуковой дорожки")
        _write_report(out_path, lines)
        return 0
    except Exception as exc:  # noqa: BLE001
        out("SELFTEST ERROR: " + repr(exc))
        _write_report(out_path, lines)
        return 1


def _write_report(out_path: str | None, lines: list[str]) -> None:
    if not out_path:
        return
    try:
        Path(out_path).write_text("\n".join(lines), encoding="utf-8")
    except OSError:
        pass


def enable_dpi_awareness() -> None:
    """Чтобы шрифты не были мыльными на мониторах с масштабом >100%."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    # у оконного .exe нет консоли: print() не должен падать
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if "--selftest" in sys.argv:
        idx = sys.argv.index("--selftest")
        if len(sys.argv) <= idx + 1:
            print("usage: yt_helper.py --selftest <url> [report.txt]")
            return 2
        out_path = sys.argv[idx + 2] if len(sys.argv) > idx + 2 else None
        return selftest(sys.argv[idx + 1], out_path)
    if tk is None:
        print("tkinter не установлен — GUI недоступен.")
        return 1
    ensure_ytdlp(lambda m: print(m))
    enable_dpi_awareness()
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
