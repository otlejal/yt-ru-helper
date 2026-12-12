#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YT-RU-Helper — скачивание видео с YouTube вместе с нужной языковой дорожкой
(в первую очередь — русским автодубляжем), на базе yt-dlp + ffmpeg.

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
import urllib.request
from pathlib import Path

APP_NAME = "YT-RU-Helper"
APP_DIR = Path(__file__).resolve().parent
BIN_DIR = APP_DIR / "bin"
YTDLP = BIN_DIR / "yt-dlp.exe"
YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
CONFIG_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULT_FOLDER = str(Path.home() / "Downloads" / "yt")

# ── оформление ────────────────────────────────────────────────────────────────
BG = "#14161a"
CARD = "#1b1f27"
FIELD = "#232833"
FG = "#e7eaf0"
MUTED = "#98a2b3"
ACCENT = "#4c8bf5"
ACCENT_HOVER = "#5f97f7"
GOOD = "#3ecf8e"
WARN = "#f5a524"
BAD = "#f0616d"
BORDER = "#2c323d"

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
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    log(f"Скачиваю yt-dlp.exe → {YTDLP}")
    try:
        req = urllib.request.Request(YTDLP_URL, headers={"User-Agent": f"{APP_NAME}/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(str(YTDLP) + ".tmp", "wb") as fh:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                fh.write(chunk)
                got += len(chunk)
                if total:
                    log(f"  {got * 100 // total}%")
        os.replace(str(YTDLP) + ".tmp", YTDLP)
        log("yt-dlp готов.")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"Не удалось скачать yt-dlp: {exc}")
        return False


def ytdlp_version() -> str:
    try:
        out = subprocess.run([str(YTDLP), "--version"], capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=25)
        return out.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return "—"


# ── разбор метаданных ─────────────────────────────────────────────────────────
def analyze(url: str, cookies: str | None, progress=print) -> dict:
    """Возвращает словарь с видео/аудио вариантами. Бросает RuntimeError при ошибке."""
    args = [str(YTDLP), "-J", "--no-warnings", "--no-playlist", "--no-check-formats",
            "--encoding", "utf-8"]
    if cookies:
        args += ["--cookies-from-browser", cookies]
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
        self.title("YT-RU-Helper — видео + русская дорожка")
        self.geometry("880x760")
        self.minsize(760, 620)
        self.configure(bg=BG)

        self.cfg = load_config()
        self.info: dict | None = None
        self.proc: subprocess.Popen | None = None
        self.q: queue.Queue = queue.Queue()
        self.last_file: Path | None = None
        self.ctx: dict | None = None
        self._stopping = False
        self.busy = False
        self.ffmpeg_path, self.ffmpeg_dir = find_ffmpeg()

        self._style()
        self._build()
        self.bind("<Control-KeyPress>", self._window_ctrl)
        self.after(120, self._poll)
        threading.Thread(target=self._boot, daemon=True).start()

    # ── внешний вид ──────────────────────────────────────────────────────────
    def _style(self) -> None:
        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass
        f = ("Segoe UI", 10)
        self.style.configure(".", background=BG, foreground=FG, font=f, borderwidth=0)
        self.style.configure("TFrame", background=BG)
        self.style.configure("Card.TFrame", background=CARD)
        self.style.configure("TLabel", background=BG, foreground=FG, font=f)
        self.style.configure("Card.TLabel", background=CARD, foreground=FG, font=f)
        self.style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 9))
        self.style.configure("CardMuted.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 9))
        self.style.configure("H1.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 16))
        self.style.configure("H2.TLabel", background=CARD, foreground=FG, font=("Segoe UI Semibold", 11))
        self.style.configure("TButton", background=FIELD, foreground=FG, font=f, padding=(12, 7),
                             borderwidth=0, focusthickness=0)
        self.style.map("TButton",
                       background=[("active", "#2c3444"), ("disabled", "#1e232c")],
                       foreground=[("disabled", "#5c6473")])
        self.style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                             font=("Segoe UI Semibold", 10), padding=(16, 9))
        self.style.map("Accent.TButton",
                       background=[("active", ACCENT_HOVER), ("disabled", "#2b3a52")],
                       foreground=[("disabled", "#7d8ca3")])
        self.style.configure("TEntry", fieldbackground=FIELD, foreground=FG, insertcolor=FG,
                             bordercolor=BORDER, lightcolor=FIELD, darkcolor=FIELD, padding=8)
        self.style.configure("TCombobox", fieldbackground=FIELD, background=FIELD, foreground=FG,
                             arrowcolor=FG, bordercolor=BORDER, padding=6)
        self.style.map("TCombobox",
                       fieldbackground=[("readonly", FIELD)],
                       foreground=[("readonly", FG)])
        self.style.configure("TCheckbutton", background=BG, foreground=FG, font=f)
        self.style.map("TCheckbutton", background=[("active", BG)], foreground=[("active", FG)])
        self.style.configure("TProgressbar", background=ACCENT, troughcolor=FIELD,
                             bordercolor=FIELD, lightcolor=ACCENT, darkcolor=ACCENT, thickness=10)
        self.option_add("*TCombobox*Listbox.background", FIELD)
        self.option_add("*TCombobox*Listbox.foreground", FG)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.font", f)

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=(18, 12, 18, 10))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        ttk.Label(outer, text="YouTube: скачать · вырезать · только звук",
                  style="H1.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(outer, text="Нужная языковая дорожка (по умолчанию русский автодубляж), "
                             "обрезка по времени, извлечение звука.",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 10))

        self.nb = ttk.Notebook(outer)
        self.nb.grid(row=2, column=0, sticky="nsew")

        self.tab_dl = ttk.Frame(self.nb, padding=(2, 12, 2, 2))
        self.tab_cut = ttk.Frame(self.nb, padding=(2, 12, 2, 2))
        self.nb.add(self.tab_dl, text="   Скачать с YouTube   ")
        self.nb.add(self.tab_cut, text="   Вырезать из файла   ")
        self._build_download_tab(self.tab_dl)
        self._build_cut_tab(self.tab_cut)

        # общий низ: управление процессом
        low = ttk.Frame(outer)
        low.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        low.columnconfigure(1, weight=1)
        self.btn_stop = ttk.Button(low, text="Остановить", command=self.stop,
                                   state="disabled", width=12)
        self.btn_stop.grid(row=0, column=0)
        self.lbl_status = ttk.Label(low, text="Готов к работе", style="Muted.TLabel")
        self.lbl_status.grid(row=0, column=1, sticky="w", padx=(12, 8))
        self.btn_open = ttk.Button(low, text="Открыть папку", command=self.open_folder)
        self.btn_open.grid(row=0, column=2)

        self.pb = ttk.Progressbar(outer, mode="determinate", maximum=1000)
        self.pb.grid(row=4, column=0, sticky="ew", pady=(6, 4))

        logwrap = ttk.Frame(outer)
        logwrap.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        logwrap.columnconfigure(0, weight=1)
        self.log = tk.Text(logwrap, height=7, bg="#0f1115", fg="#c3ccdb", insertbackground=FG,
                           relief="flat", wrap="word", font=("Consolas", 9), padx=10, pady=8)
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(logwrap, command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=sb.set, state="disabled")

        self.lbl_footer = ttk.Label(outer, text="", style="Muted.TLabel")
        self.lbl_footer.grid(row=6, column=0, sticky="w", pady=(8, 0))

    # ── вкладка «скачать» ────────────────────────────────────────────────────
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
        widget.bind("<Control-Insert>", lambda _e, w=widget: (w.event_generate("<<Copy>>"), "break")[1])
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

    def _build_download_tab(self, t: ttk.Frame) -> None:
        t.columnconfigure(0, weight=1)

        row = ttk.Frame(t)
        row.grid(row=0, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)
        self.url_var = tk.StringVar()
        self.entry = ttk.Entry(row, textvariable=self.url_var, font=("Segoe UI", 11))
        self.entry.grid(row=0, column=0, sticky="ew")
        self.entry.bind("<Return>", lambda _e: self.start_analyze())
        self.entry.bind("<<Paste>>", lambda _e: self._after_url_paste())
        self._bind_editing(self.entry, then=self._after_url_paste)
        ttk.Button(row, text="Вставить", command=lambda: self._paste_into(
            self.entry, self._after_url_paste)).grid(row=0, column=1, padx=(8, 0))
        self.btn_check = ttk.Button(row, text="Проверить", command=self.start_analyze)
        self.btn_check.grid(row=0, column=2, padx=(6, 0))

        card = ttk.Frame(t, style="Card.TFrame", padding=14)
        card.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        card.columnconfigure(0, weight=1)
        self.lbl_title = ttk.Label(card, text="Ссылка ещё не проверена",
                                   style="H2.TLabel", wraplength=800, justify="left")
        self.lbl_title.grid(row=0, column=0, sticky="w")
        self.lbl_meta = ttk.Label(card, text="—", style="CardMuted.TLabel")
        self.lbl_meta.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.lbl_lang = ttk.Label(card, text="", style="CardMuted.TLabel")
        self.lbl_lang.grid(row=2, column=0, sticky="w", pady=(4, 0))

        opts = ttk.Frame(t, style="Card.TFrame", padding=14)
        opts.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        opts.columnconfigure(1, weight=1)
        opts.columnconfigure(3, weight=1)

        def lab(text, r, c):
            ttk.Label(opts, text=text, style="CardMuted.TLabel").grid(
                row=r, column=c, sticky="w", padx=(0, 10), pady=6)

        self.video_var = tk.StringVar()
        self.audio_var = tk.StringVar()
        self.container_var = tk.StringVar(value="mp4")
        self.folder_var = tk.StringVar(value=self.cfg.get("folder", DEFAULT_FOLDER))
        self.cookies_var = tk.StringVar(value=self.cfg.get("cookies", "нет"))
        self.mode_var = tk.StringVar(value=self.cfg.get("mode", "av"))

        lab("Что сохранить", 0, 0)
        modes = ttk.Frame(opts, style="Card.TFrame")
        modes.grid(row=0, column=1, columnspan=3, sticky="w", pady=6)
        ttk.Radiobutton(modes, text="Видео + звук", value="av", variable=self.mode_var,
                        command=self.on_mode_change).grid(row=0, column=0, padx=(0, 18))
        ttk.Radiobutton(modes, text="Только звук (без видео)", value="audio",
                        variable=self.mode_var, command=self.on_mode_change).grid(row=0, column=1)

        lab("Качество видео", 1, 0)
        self.cb_video = ttk.Combobox(opts, textvariable=self.video_var, state="readonly")
        self.cb_video.grid(row=1, column=1, sticky="ew", pady=6)
        self.cb_video.bind("<<ComboboxSelected>>", self.on_video_selected)

        lab("Формат", 1, 2)
        self.cb_container = ttk.Combobox(opts, textvariable=self.container_var, state="readonly",
                                         values=["mp4", "mkv"], width=10)
        self.cb_container.grid(row=1, column=3, sticky="ew", padx=(0, 8), pady=6)

        lab("Язык звука", 2, 0)
        self.cb_audio = ttk.Combobox(opts, textvariable=self.audio_var, state="readonly")
        self.cb_audio.grid(row=2, column=1, sticky="ew", pady=6)

        lab("Cookies", 2, 2)
        self.cb_cookies = ttk.Combobox(opts, textvariable=self.cookies_var, state="readonly",
                                       values=["нет", "chrome", "edge", "firefox", "opera",
                                               "brave", "chromium", "yandex"], width=10)
        self.cb_cookies.grid(row=2, column=3, sticky="ew", padx=(0, 8), pady=6)

        lab("Папка", 3, 0)
        folder_row = ttk.Frame(opts, style="Card.TFrame")
        folder_row.grid(row=3, column=1, columnspan=3, sticky="ew", pady=6)
        folder_row.columnconfigure(0, weight=1)
        ttk.Entry(folder_row, textvariable=self.folder_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(folder_row, text="Обзор", command=self.pick_folder).grid(row=0, column=1, padx=(8, 0))

        # обрезка при скачивании
        trim = ttk.Frame(t, style="Card.TFrame", padding=14)
        trim.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        trim.columnconfigure(4, weight=1)
        ttk.Label(trim, text="Обрезка по времени", style="H2.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 12))
        self.trim_start_var = tk.StringVar(value="")
        self.trim_end_var = tk.StringVar(value="")
        self.trim_precise_var = tk.BooleanVar(value=False)

        ttk.Label(trim, text="с", style="CardMuted.TLabel").grid(row=0, column=1, padx=(0, 4))
        e1 = ttk.Entry(trim, textvariable=self.trim_start_var, width=11)
        e1.grid(row=0, column=2)
        ttk.Label(trim, text="по", style="CardMuted.TLabel").grid(row=0, column=3, padx=(10, 4))
        e2 = ttk.Entry(trim, textvariable=self.trim_end_var, width=11)
        e2.grid(row=0, column=4, sticky="w")
        ttk.Checkbutton(trim, text="точная (перекодировать концы)",
                        variable=self.trim_precise_var).grid(row=0, column=5, padx=(14, 0))
        ttk.Label(trim, text="пусто = без обрезки · можно 90, 1:30, 1:02:03",
                  style="CardMuted.TLabel").grid(row=1, column=0, columnspan=6, sticky="w",
                                                 pady=(8, 0))

        actions = ttk.Frame(t)
        actions.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        actions.columnconfigure(1, weight=1)
        self.btn_dl = ttk.Button(actions, text="Скачать", style="Accent.TButton",
                                 command=self.start_download, state="disabled")
        self.btn_dl.grid(row=0, column=0)
        self.lbl_hint_dl = ttk.Label(actions, text="", style="Muted.TLabel")
        self.lbl_hint_dl.grid(row=0, column=1, sticky="w", padx=(12, 0))
        self.on_mode_change()

    # ── вкладка «вырезать из файла» ──────────────────────────────────────────
    def _build_cut_tab(self, t: ttk.Frame) -> None:
        t.columnconfigure(0, weight=1)

        src = ttk.Frame(t)
        src.grid(row=0, column=0, sticky="ew")
        src.columnconfigure(0, weight=1)
        self.file_var = tk.StringVar()
        self.entry_file = ttk.Entry(src, textvariable=self.file_var, font=("Segoe UI", 10))
        self.entry_file.grid(row=0, column=0, sticky="ew")
        self.entry_file.bind("<Return>", self.on_file_selected)
        self.entry_file.bind("<FocusOut>", self.on_file_selected)
        self._bind_editing(self.entry_file)
        ttk.Button(src, text="Вставить", command=lambda: self._paste_into(
            self.entry_file, self.on_file_selected)).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(src, text="Выбрать файл", command=self.pick_file).grid(row=0, column=2, padx=(6, 0))

        self.lbl_file = ttk.Label(t, text="Видео или аудиофайл на диске — mp4, mkv, webm, m4a, mp3…",
                                  style="Muted.TLabel")
        self.lbl_file.grid(row=1, column=0, sticky="w", pady=(6, 0))

        cut = ttk.Frame(t, style="Card.TFrame", padding=14)
        cut.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        cut.columnconfigure(1, weight=1)

        ttk.Label(cut, text="С", style="CardMuted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.cut_start_var = tk.StringVar()
        ttk.Entry(cut, textvariable=self.cut_start_var, width=12).grid(row=0, column=1, sticky="w")
        ttk.Label(cut, text="По", style="CardMuted.TLabel").grid(row=0, column=2, sticky="w", padx=(14, 8))
        self.cut_end_var = tk.StringVar()
        ttk.Entry(cut, textvariable=self.cut_end_var, width=12).grid(row=0, column=3, sticky="w")
        ttk.Label(cut, text="пусто = до конца", style="CardMuted.TLabel").grid(
            row=0, column=4, sticky="w", padx=(10, 0))

        ttk.Label(cut, text="Сохранить", style="CardMuted.TLabel").grid(row=1, column=0, sticky="w",
                                                                       pady=(12, 0), padx=(0, 8))
        self.cut_what_var = tk.StringVar(value="av")
        self.cb_cut_what = ttk.Combobox(
            cut, textvariable=self.cut_what_var, state="readonly",
            values=["Видео + звук (как есть)", "Только звук → M4A", "Только звук → MP3",
                    "Только видео (без звука)"])
        self.cb_cut_what.current(0)
        self.cb_cut_what.grid(row=1, column=1, columnspan=3, sticky="ew", pady=(12, 0))

        self.cut_precise_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(cut, text="Точная резка (перекодировать — медленнее, но кадр в кадр)",
                        variable=self.cut_precise_var).grid(row=2, column=0, columnspan=5,
                                                           sticky="w", pady=(12, 0))
        ttk.Label(cut, text="Без перекодирования резка идёт по ключевым кадрам: быстро, "
                            "но начало может сместиться на 1–3 секунды.",
                  style="CardMuted.TLabel", wraplength=760).grid(row=3, column=0, columnspan=5,
                                                                sticky="w", pady=(8, 0))

        actions = ttk.Frame(t)
        actions.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        actions.columnconfigure(1, weight=1)
        self.btn_cut = ttk.Button(actions, text="Вырезать", style="Accent.TButton",
                                  command=self.start_cut, state="disabled")
        self.btn_cut.grid(row=0, column=0)
        self.lbl_hint_cut = ttk.Label(actions, text="", style="Muted.TLabel")
        self.lbl_hint_cut.grid(row=0, column=1, sticky="w", padx=(12, 0))

    # ── лог / статус ─────────────────────────────────────────────────────────
    def write_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        # ограничиваем историю
        if int(self.log.index("end-1c").split(".")[0]) > 800:
            self.log.delete("1.0", "300.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def status(self, text: str, color: str = MUTED) -> None:
        self.lbl_status.configure(text=text, foreground=color)

    # ── запуск ───────────────────────────────────────────────────────────────
    def _boot(self) -> None:
        ok = ensure_ytdlp(lambda m: self.q.put(("log", m)))
        ver = ytdlp_version() if ok else "—"
        ff = "нет (нужен для склейки!)" if not self.ffmpeg_path else self.ffmpeg_path
        self.q.put(("footer", f"yt-dlp {ver}   ·   ffmpeg: {ff}"))
        if not ok:
            self.q.put(("log", "YT-DLP НЕ НАЙДЕН — положите yt-dlp.exe в папку bin рядом со скриптом."))
        if not self.ffmpeg_path:
            self.q.put(("log", "FFMPEG НЕ НАЙДЕН — без него не склеить видео и звук. "
                               "Поставьте: choco install ffmpeg (или положите ffmpeg.exe в bin)."))

    def _poll(self) -> None:
        try:
            while True:
                kind, *payload = self.q.get_nowait()
                if kind == "log":
                    self.write_log(payload[0])
                elif kind == "footer":
                    self.lbl_footer.configure(text=payload[0])
                elif kind == "status":
                    self.status(payload[0], payload[1] if len(payload) > 1 else MUTED)
                elif kind == "prog":
                    pct, text = payload[0], payload[1]
                    self.pb["value"] = max(0, min(1000, pct * 10))
                    self.status(text, ACCENT)
                elif kind == "analyzed":
                    self.on_analyzed(payload[0])
                elif kind == "error":
                    self.busy = False
                    self.set_busy(False)
                    if self._stopping:
                        self.write_log(payload[0])
                        self.status("Остановлено", WARN)
                    else:
                        self.status("Ошибка", BAD)
                        self.write_log(payload[0])
                        messagebox.showerror(APP_NAME, payload[0][:1500])
                elif kind == "done":
                    self.busy = False
                    self.set_busy(False)
                    self.last_file = payload[0]
                    self.on_finished(payload[0])
        except queue.Empty:
            pass
        self.after(120, self._poll)

    def set_busy(self, value: bool) -> None:
        self.busy = value
        self.btn_check.configure(state="disabled" if value else "normal")
        self.btn_dl.configure(state="disabled" if value or not self.info else "normal")
        self.btn_cut.configure(state="disabled" if value else "normal")
        self.btn_stop.configure(state="normal" if value else "disabled")

    # ── анализ ───────────────────────────────────────────────────────────────
    def _after_url_paste(self) -> None:
        """После вставки ссылки сразу запускаем проверку."""
        if self.busy:
            return
        if "youtu" in self.url_var.get().strip().lower():
            self.after(120, self.start_analyze)

    def start_analyze(self) -> None:
        if self.busy:
            return
        url = self.url_var.get().strip()
        if not url:
            return
        if "youtu" not in url:
            self.status("Это не похоже на ссылку YouTube", WARN)
            return
        if not YTDLP.is_file():
            messagebox.showerror(APP_NAME, "yt-dlp не найден. Подождите загрузку при старте "
                                           "или положите yt-dlp.exe в папку bin.")
            return
        self.info = None
        self.set_busy(True)
        self.status("Читаю метаданные…", ACCENT)
        self.write_log(f"— проверяю {url}")
        cookies = None if self.cookies_var.get() == "нет" else self.cookies_var.get()
        threading.Thread(target=self._analyze_worker, args=(url, cookies), daemon=True).start()

    def _analyze_worker(self, url: str, cookies: str | None) -> None:
        try:
            info = analyze(url, cookies, lambda m: self.q.put(("log", m)))
            self.q.put(("analyzed", info))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("error", f"Не удалось прочитать видео:\n{exc}"))

    def on_analyzed(self, info: dict) -> None:
        self.info = info
        self.set_busy(False)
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
        self.status("Проверено. Выберите параметры и нажмите «Скачать»", GOOD)
        self.btn_dl.configure(state="normal")

    # ── скачивание ───────────────────────────────────────────────────────────
    def pick_folder(self) -> None:
        d = filedialog.askdirectory(initialdir=self.folder_var.get() or DEFAULT_FOLDER)
        if d:
            self.folder_var.set(d)

    def open_folder(self) -> None:
        target = Path(self.folder_var.get() or DEFAULT_FOLDER)
        if self.last_file and self.last_file.exists():
            target = self.last_file.parent
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))  # noqa: S606
        except OSError as exc:
            self.write_log(f"Не удалось открыть папку: {exc}")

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
        if self.cookies_var.get() != "нет":
            cmd += ["--cookies-from-browser", self.cookies_var.get()]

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
        cmd.append(self.url_var.get().strip())
        return cmd, {"video": v, "audio": a, "container": container,
                     "trim": (start, end)}

    def start_download(self) -> None:
        if self.busy or not self.info:
            return
        try:
            cmd, sel = self.build_cmd()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, str(exc))
            return
        if not self.ffmpeg_path:
            if not messagebox.askyesno(
                    APP_NAME,
                    "ffmpeg не найден. Без него нельзя склеить видео со звуком "
                    "и проставить тег языка.\n\nВсё равно продолжить?"):
                return
        if not self.ffmpeg_path and self.mode_var.get() != "audio":
            messagebox.showerror(
                APP_NAME,
                "ffmpeg не найден — склеить видео со звуком в один файл нельзя.\n\n"
                "Поставьте ffmpeg: choco install ffmpeg\n"
                "или выберите «Только звук (без видео)».")
            return
        self.cfg.update({"folder": self.folder_var.get(), "cookies": self.cookies_var.get(),
                         "mode": self.mode_var.get()})
        save_config(self.cfg)

        self.last_file = None
        self._stopping = False
        self.set_busy(True)
        self.pb["value"] = 0
        self.status("Запускаю загрузку…", ACCENT)
        desc = "только звук" if self.mode_var.get() == "audio" else (
            sel["video"]["label"] if sel["video"] else "видео")
        self.write_log(f"— скачиваю: {desc}")
        self.write_log(f"— звук: {sel['audio']['label']}  →  формат {sel['audio']['id']}")
        t0, t1 = sel["trim"]
        if t0 is not None or t1 is not None:
            self.write_log(f"— обрезка: {'начало' if t0 is None else fmt_tc(t0)} … "
                           f"{'конец' if t1 is None else fmt_tc(t1)}"
                           f"{' (точная)' if self.trim_precise_var.get() else ''}")
        ctx = {"folder": self.folder_var.get() or DEFAULT_FOLDER,
               "audio_only": self.mode_var.get() == "audio",
               "mode": self.mode_var.get(),
               "vid": (self.info or {}).get("id")}
        self.ctx = ctx
        stale = self._cleanup_fragments(ctx)
        if stale:
            self.write_log(f"— подчистил остатки прошлых попыток: {stale}")
        threading.Thread(target=self._download_worker, args=(cmd, sel, ctx), daemon=True).start()

    def _download_worker(self, cmd: list[str], sel: dict, ctx: dict) -> None:
        proc = None
        try:
            proc = spawn(cmd)
            self.proc = proc
            for raw in iter(proc.stdout.readline, b""):
                line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
                if not line:
                    continue
                if line.startswith("@P|"):
                    self._on_progress(line[3:].split("|"))
                elif line.startswith("@DONE|"):
                    self.last_file = Path(line[6:].strip())
                    self.q.put(("log", f"✓ сохранено: {self.last_file.name}"))
                else:
                    self.q.put(("log", line))
            rc = proc.wait()
            if rc == 0:
                path = self.last_file
                if not (path and Path(path).exists()):
                    path = self._find_output(ctx)
                ok = bool(path and Path(path).exists())
                if ok:
                    self._tag_and_report(path, sel)
                    ok = self._verify_output(path, ctx)
                if ok:
                    dropped = self._cleanup_fragments(ctx, keep=path)
                    if dropped:
                        self.q.put(("log", f"  убрано служебных файлов: {dropped}"))
                else:
                    left = self._find_fragments(ctx)
                    if left:
                        self.q.put(("log", "⚠ Потоки остались отдельными файлами: "
                                           + ", ".join(p.name for p in left)))
                        self.q.put(("log", "  включите ffmpeg и повторите загрузку — "
                                           "либо удалите эти файлы вручную"))
                self.q.put(("done", path))
            elif self._stopping:
                self.q.put(("log", "(загрузка прервана пользователем)"))
            else:
                self.q.put(("error", f"yt-dlp завершился с кодом {rc}. "
                                     f"Подробности в логе выше."))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("error", f"Сбой загрузки: {exc}"))
        finally:
            self.proc = None
            try:
                if proc and proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass

    def _on_progress(self, parts: list[str]) -> None:
        def num(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return 0.0

        downloaded = num(parts[0])
        total = num(parts[1]) or num(parts[2])
        speed = num(parts[3])
        eta = parts[4]
        frag_i, frag_n = num(parts[5]), num(parts[6])
        fmt_id = parts[7] if len(parts) > 7 else ""

        if total > 0:
            pct = downloaded / total * 100
        elif frag_n > 0:
            pct = frag_i / frag_n * 100
        else:
            pct = 0
        bits = []
        if fmt_id and fmt_id != "NA":
            bits.append(f"поток {fmt_id}")
        bits.append(f"{pct:5.1f}%")
        if downloaded:
            bits.append(f"{fmt_bytes(downloaded)}{' / ' + fmt_bytes(total) if total else ''}")
        if speed:
            bits.append(f"{fmt_bytes(speed)}/с")
        e = fmt_eta(eta)
        if e:
            bits.append(f"осталось {e}")
        self.q.put(("prog", pct, " · ".join(bits)))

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

    def _verify_output(self, path: Path, ctx: dict) -> bool:
        """Проверяет, что получился один файл с нужным набором дорожек."""
        media = probe_media(path)
        if not media:
            return True  # нет ffprobe — не мешаем работать
        if ctx.get("mode") == "audio":
            if media.get("video"):
                self.q.put(("log", "⚠ В файле оказалось видео — ожидался только звук"))
            return True
        if not media.get("video") or not media.get("audio"):
            missing = "видео" if not media.get("video") else "звука"
            self.q.put(("log", f"⚠ В итоговом файле нет {missing} — склейка не удалась"))
            return False
        return True

    def _tag_and_report(self, path: Path, sel: dict) -> None:
        code = sel["audio"]["code"]
        size = path.stat().st_size if path.exists() else 0
        self.q.put(("log", f"✓ {path.name}  ({fmt_bytes(size)})"))
        probe = shutil.which("ffprobe")
        if probe and path.suffix.lower() in (".mp4", ".mkv", ".m4a", ".webm", ".mp3"):
            try:
                out = subprocess.run(
                    [probe, "-v", "error", "-select_streams", "a:0",
                     "-show_entries", "stream_tags=language:stream=codec_name,channels",
                     "-of", "default=noprint_wrappers=1", str(path)],
                    capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60)
                txt = out.stdout.decode("utf-8", "replace")
                tag = re.search(r"TAG:language=(\S+)", txt)
                have = tag.group(1) if tag else "—"
                mark = ""
                if code not in ("und", "", None):
                    want3 = iso639_2(code)
                    mark = "  ✓" if have == want3 or have.startswith(code[:2]) else "  ⚠"
                self.q.put(("log", f"  звук: {codec_guess(txt)}, тег языка: {have}{mark}"))
            except (OSError, subprocess.SubprocessError):
                pass

    def on_finished(self, path: Path | None) -> None:
        self.pb["value"] = 1000
        if path and Path(path).exists():
            self.status(f"Готово: {Path(path).name}", GOOD)
            if not self.file_var.get().strip():
                self.file_var.set(str(path))
                self.on_file_selected()
        else:
            self.status("Готово", GOOD)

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

        if what == "av":
            out_ext = "mkv" if ext in ("mkv", "webm") else "mp4"
        elif what == "v":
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

        reencode_video = precise or (what == "v" and vcodec in ("vp9", "av1", "vp8"))
        if what in ("av", "v"):
            if precise or (what == "v" and reencode_video):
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
        if self.busy:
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

        self.last_file = out
        self._stopping = False
        self.ctx = None
        self.set_busy(True)
        self.pb["value"] = 0
        self.status("Вырезаю фрагмент…", ACCENT)
        self.write_log(f"— вырезаю {fmt_tc(start)} … {fmt_tc(end) if end else 'конец'} "
                       f"→ {out.name}")
        threading.Thread(target=self._cut_worker,
                         args=(args, out, (end - start) if end else dur), daemon=True).start()

    def _cut_worker(self, args: list[str], out: Path, duration: float) -> None:
        proc = None
        try:
            proc = spawn(args)
            self.proc = proc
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
                    self.q.put(("prog", pct,
                                f"{pct:5.1f}% · {fmt_dur(sec)} / {fmt_dur(duration)}"))
                elif key == "speed" and value and value != "N/A":
                    self._cut_speed = value
                elif key == "progress":
                    if value == "end":
                        self.q.put(("prog", 100.0, "100.0% · готово"))
                elif "=" not in line:
                    self.q.put(("log", line))
            rc = proc.wait()
            if rc == 0 and out.exists():
                self.q.put(("log", f"✓ {out.name}  ({fmt_bytes(out.stat().st_size)})"))
                self.q.put(("done", out))
            elif self._stopping:
                self.q.put(("log", "(обрезка прервана пользователем)"))
            else:
                self.q.put(("error", f"ffmpeg завершился с кодом {rc}. "
                                     f"Подробности в логе выше."))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("error", f"Сбой обрезки: {exc}"))
        finally:
            self.proc = None
            try:
                if proc and proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass

    def stop(self) -> None:
        if self.proc:
            self._stopping = True
            self.write_log("— останавливаю…")
            kill_tree(self.proc)
            ctx = getattr(self, "ctx", None)
            if ctx:
                removed = self._cleanup_fragments(ctx)
                if removed:
                    self.write_log(f"— удалено недокачанных файлов: {removed}")
        self.set_busy(False)
        self.status("Остановлено", WARN)


def codec_guess(txt: str) -> str:
    m = re.search(r"codec_name=(\S+)", txt)
    ch = re.search(r"channels=(\d+)", txt)
    name = (m.group(1) if m else "?").upper()
    return f"{name}/{ch.group(1)}ch" if ch else name


# ── CLI-режим для проверки логики ────────────────────────────────────────────
def selftest(url: str) -> int:
    if not YTDLP.is_file():
        print("yt-dlp.exe не найден:", YTDLP)
        return 1
    print("Анализ:", url)
    info = analyze(url, None)
    print(f"\nНазвание: {info['title']}")
    print(f"Автор:    {info['uploader']}   Длительность: {fmt_dur(info['duration'])}")

    print("\nВидео:")
    dv = pick_default_video(info["video_choices"])
    for i, c in enumerate(info["video_choices"]):
        print(f"  [{'*' if i == dv else ' '}] {i:2d}. {c['label']}   (id={c['id']})")

    print("\nАудио:")
    da = pick_default_audio(info["audio_choices"])
    for i, c in enumerate(info["audio_choices"]):
        print(f"  [{'*' if i == da else ' '}] {i:2d}. {c['label']}   (id={c['id']}, "
              f"lang={c['code']})")
    return 0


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
    if "--selftest" in sys.argv:
        idx = sys.argv.index("--selftest")
        if len(sys.argv) <= idx + 1:
            print("usage: yt_helper.py --selftest <url>")
            return 2
        return selftest(sys.argv[idx + 1])
    if tk is None:
        print("tkinter не установлен — GUI недоступен.")
        return 1
    ensure_ytdlp(lambda m: print(m))
    enable_dpi_awareness()
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
