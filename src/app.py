import glob
import io
import os
import tempfile
import time
import tkinter as tk
import http.cookiejar
import json
import sqlite3
import subprocess
import sys
import threading
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
import yt_dlp
from PIL import Image, ImageDraw, ImageFont, ImageTk
from yt_dlp.utils import sanitize_filename

VIDEO_FORMATS = ["mp4", "mkv", "webm"]
AUDIO_FORMATS = ["mp3", "m4a", "opus", "flac", "wav"]
QUALITIES = ["Mejor", "2160", "1440", "1080", "720", "480", "360"]
ACCENT = "#e5383b"
HOVER = "#c1272d"
THUMB = (128, 72)
BG, PANEL, MUTED = "#1c1c1c", "#242424", "#9a9a9a"
VIDEO = (640, 360)
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
OUT_DIR = Path.home() / "Downloads" / "JhFastYT"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Instalado: <raiz>/app/JhFastYT.exe. Desarrollo: <raiz>/src/app.py. Herramientas y datos viven en <raiz>.
ROOT = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent.parent
TOOLS = ROOT / "tools"
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
DB = DATA / "descargas.db"
if sys.stderr is None:  # exe sin consola: yt-dlp escribe a stderr
    sys.stdout = sys.stderr = open(os.devnull, "w")


def yt_opts():
    """Opciones comunes de yt-dlp; usa tools/ si existe, si no lo que haya en el PATH."""
    deno = TOOLS / "deno.exe"
    o = {"quiet": True, "noplaylist": True, "js_runtimes": {"deno": {"path": str(deno)}} if deno.exists() else {"node": {}}}
    if (TOOLS / "ffmpeg.exe").exists():
        o["ffmpeg_location"] = str(TOOLS)
    return o


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")


def q(sql, *args):
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    with c:
        rows = c.execute(sql, args).fetchall()
    c.close()
    return rows


q("""CREATE TABLE IF NOT EXISTS videos(
    id TEXT PRIMARY KEY, url TEXT, title TEXT, uploader TEXT, duration INT, thumb BLOB,
    status TEXT, fmt TEXT, added_at TEXT, downloaded_at TEXT)""")
if "path" not in [r["name"] for r in q("PRAGMA table_info(videos)")]:
    q("ALTER TABLE videos ADD COLUMN path TEXT")
FFMPEG = str(TOOLS / "ffmpeg.exe") if (TOOLS / "ffmpeg.exe").exists() else "ffmpeg"


SESSION = []  # cookies de YouTube en memoria; solo van a disco si el usuario marca "Mantener sesión abierta"
q("CREATE TABLE IF NOT EXISTS session(id INTEGER PRIMARY KEY CHECK(id=1), cookies BLOB)")


def dpapi(data, protect):
    """Cifra/descifra con DPAPI de Windows: solo este usuario de Windows puede leerlo."""
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("n", wintypes.DWORD), ("p", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    f = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not f(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI falló")
    res = ctypes.string_at(out.p, out.n)
    ctypes.windll.kernel32.LocalFree(ctypes.cast(out.p, ctypes.c_void_p))
    return res


def seal(data, protect):
    """Windows: DPAPI. Linux/macOS: Fernet con la clave guardada en el llavero del sistema (keyring)."""
    if sys.platform == "win32":
        return dpapi(data, protect)
    import keyring
    from cryptography.fernet import Fernet, InvalidToken

    key = keyring.get_password("JhFastYT", "session-key")
    if not key:
        key = Fernet.generate_key().decode()
        keyring.set_password("JhFastYT", "session-key", key)
    f = Fernet(key)
    try:
        return f.encrypt(data) if protect else f.decrypt(data)
    except InvalidToken as e:
        raise OSError("clave no coincide") from e


def save_session(keep):
    if keep and SESSION:
        q("INSERT OR REPLACE INTO session VALUES(1, ?)", seal(json.dumps(SESSION).encode(), True))
    else:
        q("DELETE FROM session")


_row = q("SELECT cookies FROM session")
if _row:
    try:
        SESSION[:] = json.loads(seal(_row[0]["cookies"], False))
    except (OSError, ValueError):  # otro usuario/equipo o dato corrupto
        q("DELETE FROM session")


def ydl(opts):
    """YoutubeDL con las cookies de la sesión cargadas solo en memoria (nunca en disco)."""
    y = yt_dlp.YoutubeDL(opts)
    for c in SESSION:
        y.cookiejar.set_cookie(http.cookiejar.Cookie(
            0, c["name"], c["value"], None, False, c["domain"], True, c["domain"].startswith("."), c["path"], True,
            c["secure"], c["expires"] or None, not c["expires"], None, None, {}))
    return y


def icon(code, size=16, color="#ffffff"):
    """Glifo de Segoe Fluent Icons / MDL2 (vienen con Windows) como imagen; sin la fuente, sin icono."""
    font = None
    for f in ("SegoeIcons.ttf", "segmdl2.ttf"):
        try:
            font = ImageFont.truetype(f, size * 2)
            break
        except OSError:
            pass
    if not font:
        return None
    im = Image.new("RGBA", (size * 2, size * 2))
    ImageDraw.Draw(im).text((size, size), chr(code), font=font, fill=color, anchor="mm")
    return ctk.CTkImage(im, size=(size, size))


def empty_art():
    """Ilustración de lista vacía: hoja con renglones y un + rojo (dibujada a 3x para que se vea nítida)."""
    s, gray = 3, "#5f5f5f"
    im = Image.new("RGBA", (120 * s, 104 * s))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((3 * s, 3 * s, 104 * s, 90 * s), radius=9 * s, outline=gray, width=5 * s)
    for i, (c, w) in enumerate(((ACCENT, 66), (gray, 56), (gray, 34))):
        y = (24 + i * 22) * s
        d.ellipse((17 * s, y - 6 * s, 29 * s, y + 6 * s), fill=c)
        d.rounded_rectangle((38 * s, y - 4 * s, (38 + w) * s, y + 4 * s), radius=4 * s, fill=c)
    cx, cy, r = 93 * s, 78 * s, 22 * s
    d.ellipse((cx - r - 5 * s, cy - r - 5 * s, cx + r + 5 * s, cy + r + 5 * s), fill=BG)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ACCENT)
    for dx, dy in ((1, 0), (0, 1)):
        d.line((cx - 11 * s * dx, cy - 11 * s * dy, cx + 11 * s * dx, cy + 11 * s * dy), fill="#1a1a1a", width=4 * s)
    return im


def fmt_duration(s):
    if not s:
        return ""
    h, r = divmod(int(s), 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def media_path(row):
    """Archivo descargado. Las descargas anteriores a guardar la ruta se buscan por título en la carpeta por defecto."""
    if row.get("path") and Path(row["path"]).exists():
        return Path(row["path"])
    # ponytail: solo busca en Descargas\JhFastYT; un archivo viejo bajado a otra carpeta no se encuentra
    hits = list(OUT_DIR.glob(glob.escape(sanitize_filename(row.get("title") or "")) + ".*"))
    return hits[0] if hits else None


class Player:
    """Reproduce dentro de la tarjeta: ffmpeg decodifica los cuadros a 640x360 y el audio suena con winsound
    desde un WAV temporal. Solo reproducir/detener (sin pausa ni adelantar)."""
    current = None

    def __init__(self, item, path):
        if Player.current:
            Player.current.stop()
        Player.current = self
        self.item, self.path, self.proc, self.frame, self.t0, self.alive = item, path, None, None, None, True
        self.video = path.suffix[1:] not in AUDIO_FORMATS
        self.wav = Path(tempfile.gettempdir()) / f"jhfastyt-{id(self)}.wav"
        threading.Thread(target=self.start, daemon=True).start()

    def start(self):
        import winsound

        # ponytail: el audio completo pasa a WAV antes de sonar (~10 MB/min); para videos de horas tardaría en empezar
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(self.path), "-vn", "-ac", "2", "-ar", "44100", str(self.wav)],
                       creationflags=NO_WINDOW)
        if not self.alive:
            return self.wav.unlink(missing_ok=True)
        if self.video:
            w, h = VIDEO
            self.proc = subprocess.Popen(
                [FFMPEG, "-v", "error", "-re", "-i", str(self.path), "-an", "-vf",
                 f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps=25",
                 "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE, creationflags=NO_WINDOW)
        winsound.PlaySound(str(self.wav), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        self.t0 = time.monotonic()
        while self.video and self.alive:
            buf = self.proc.stdout.read(VIDEO[0] * VIDEO[1] * 3)
            if len(buf) < VIDEO[0] * VIDEO[1] * 3:
                break
            self.frame = buf

    def tick(self):
        if not self.alive:
            return
        it = self.item
        if self.t0:
            el, dur = time.monotonic() - self.t0, it.row["duration"] or 0
            if self.frame:
                img = ImageTk.PhotoImage(Image.frombytes("RGB", VIDEO, self.frame))
                self.frame = None
                it.screen.configure(image=img)
                it.screen.image = img
            it.meta.configure(text=f"{fmt_duration(el) or '0:00'} / {fmt_duration(dur)}")
            if dur:
                it.bar.set(min(el / dur, 1))
                if el > dur + 1:
                    return self.stop()
        it.after(40, self.tick)

    def stop(self):
        import winsound

        self.alive = False
        if Player.current is self:
            Player.current = None
        winsound.PlaySound(None, 0)
        if self.proc:
            self.proc.kill()
        self.item.stopped()
        try:
            self.wav.unlink(missing_ok=True)
        except OSError:  # aún lo usa ffmpeg; start() lo borra al terminar
            pass


class Item(ctk.CTkFrame):
    """Tarjeta de un video: preview, datos y (si está pendiente) progreso."""

    def __init__(self, master, row, on_remove, on_requeue=None, on_download=None):
        super().__init__(master, corner_radius=12, fg_color="#252525")
        self.row, self.state, self.on_download = row, "loading", on_download
        self.mode, self.fmt, self.quality = ctk.StringVar(value="Video"), ctk.StringVar(value="mp4"), ctk.StringVar(value="Mejor")
        self.columnconfigure(1, weight=1)
        self.thumb = ctk.CTkLabel(self, text="…", width=THUMB[0], height=THUMB[1], fg_color="#2e2e2e", corner_radius=8)
        self.thumb.grid(row=0, column=0, rowspan=3, padx=10, pady=10)
        self.title = ctk.CTkLabel(self, text=row["url"], anchor="w", justify="left", wraplength=300, font=ctk.CTkFont(weight="bold"))
        self.title.grid(row=0, column=1, sticky="ew", pady=(10, 0))
        self.meta = ctk.CTkLabel(self, text="Cargando información…", anchor="w", text_color="#9a9a9a")
        self.meta.grid(row=1, column=1, sticky="ew")
        self.bar = ctk.CTkProgressBar(self, height=6, progress_color=ACCENT)
        self.bar.set(0)
        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=0, column=2, rowspan=3, padx=6, sticky="n", pady=8)
        if on_requeue:
            ctk.CTkButton(btns, text="↻", width=28, height=28, fg_color="transparent", hover_color="#3a3a3a",
                          command=lambda: on_requeue(self)).pack()
        ctk.CTkButton(btns, text="✕", width=28, height=28, fg_color="transparent", hover_color="#3a3a3a",
                      command=lambda: on_remove(self)).pack()
        if row.get("title"):
            self.set_data(row)

    def destroy(self):
        if Player.current and Player.current.item is self:
            Player.current.stop()
        super().destroy()

    def set_data(self, row):
        self.row = row
        done = row["status"] == "done"
        self.state = "done" if done else "ready"
        self.title.configure(text=row["title"])
        meta = f"{row['uploader'] or ''} · {fmt_duration(row['duration'])}"
        if done:
            meta += f" · {row['fmt']} · {row['downloaded_at']}"
            if not hasattr(self, "play_btn"):
                self.build_media()
        else:
            self.bar.grid(row=2, column=1, sticky="ew", padx=(0, 10), pady=(2, 10))
            if not hasattr(self, "dl_btn"):
                self.build_options()
        self.meta_text = meta
        self.meta.configure(text=meta)
        if row["thumb"]:
            ci = ctk.CTkImage(Image.open(io.BytesIO(row["thumb"])).convert("RGB"), size=THUMB)
            self.thumb.configure(image=ci, text="")
            self.thumb.image = ci

    def build_options(self):
        r = ctk.CTkFrame(self, fg_color="#1d1d1d", corner_radius=10)
        r.grid(row=3, column=0, columnspan=3, sticky="ew", padx=10, pady=(0, 10))
        r.columnconfigure(3, weight=1)
        ctk.CTkSegmentedButton(r, values=["Video", "Audio"], variable=self.mode, command=self.on_mode, height=32,
                               corner_radius=8, font=ctk.CTkFont(weight="bold"), fg_color="#2a2a2a",
                               unselected_color="#2a2a2a", unselected_hover_color="#353535",
                               selected_color=ACCENT, selected_hover_color=HOVER).grid(row=0, column=0, padx=8, pady=8)
        self.fmt_box = ctk.CTkOptionMenu(r, values=VIDEO_FORMATS, variable=self.fmt, width=80)
        self.fmt_box.grid(row=0, column=1, padx=4)
        self.q_box = ctk.CTkOptionMenu(r, values=QUALITIES, variable=self.quality, width=80)
        self.q_box.grid(row=0, column=2, padx=4)
        self.dl_btn = ctk.CTkButton(r, text="Descargar", width=130, height=34, fg_color=ACCENT, hover_color=HOVER,
                                    text_color_disabled="#ffffff", command=lambda: self.on_download([self]))
        self.dl_btn.grid(row=0, column=3, sticky="e", padx=8)

    def spin(self, i=0):
        """Mientras descarga, el botón muestra un spinner en vez de quedar gris."""
        if self.state != "downloading":
            return self.dl_btn.configure(text="Descargar")
        self.dl_btn.configure(text=f"{SPIN[i % len(SPIN)]}  Descargando")
        self.after(90, self.spin, i + 1)

    def build_media(self):
        r = ctk.CTkFrame(self, fg_color="transparent")
        r.grid(row=2, column=1, sticky="w", pady=(4, 10))
        self.play_btn = ctk.CTkButton(r, text="Reproducir", image=icon(0xE768, 13), width=0, height=26, corner_radius=6,
                                      fg_color=ACCENT, hover_color=HOVER, command=self.toggle_play)
        self.play_btn.pack(side="left")
        ctk.CTkButton(r, text="Abrir carpeta", image=icon(0xE838, 13), width=0, height=26, corner_radius=6,
                      fg_color="#3a3a3a", hover_color="#454545", command=self.open_folder).pack(side="left", padx=6)
        self.screen = tk.Label(self, bg="#000000", bd=0)

    def open_folder(self):
        p = media_path(self.row)
        if not p:
            return self.meta.configure(text="No se encontró el archivo en la carpeta")
        subprocess.Popen(f'explorer /select,"{p}"')

    def toggle_play(self):
        if Player.current and Player.current.item is self:
            return Player.current.stop()
        p = media_path(self.row)
        if not p:
            return self.meta.configure(text="No se encontró el archivo en la carpeta")
        self.play_btn.configure(text="Detener", image=icon(0xE71A, 13))
        if p.suffix[1:] not in AUDIO_FORMATS:
            self.screen.configure(image="", width=VIDEO[0], height=VIDEO[1])
            self.screen.grid(row=3, column=0, columnspan=3, padx=10, pady=(0, 6))
        self.bar.set(0)
        self.bar.grid(row=4, column=0, columnspan=3, sticky="ew", padx=10, pady=(0, 10))
        self.meta.configure(text="Cargando…")
        self.after(40, Player(self, p).tick)

    def stopped(self):
        self.play_btn.configure(text="Reproducir", image=icon(0xE768, 13))
        self.screen.grid_remove()
        self.bar.grid_remove()
        self.meta.configure(text=self.meta_text)

    def on_mode(self, _=None):
        audio = self.mode.get() == "Audio"
        vals = AUDIO_FORMATS if audio else VIDEO_FORMATS
        self.fmt_box.configure(values=vals)
        self.fmt.set(vals[0])
        self.q_box.configure(state="disabled" if audio else "normal")

    def label(self):
        audio = self.mode.get() == "Audio"
        return self.fmt.get() + ("" if audio or self.quality.get() == "Mejor" else f" {self.quality.get()}p")

    def set_status(self, text, pct=None):
        self.meta.configure(text=text)
        if pct is not None:
            self.bar.set(pct / 100)


class App(ctk.CTk):
    def toggle_login(self):
        if SESSION:
            SESSION.clear()
            save_session(False)
            self.login_btn.configure(text="Iniciar sesión")
            self.show_login(False)
            return
        self.login_btn.configure(text="Esperando login...", state="disabled")
        cmd = [sys.executable, "--login"] if getattr(sys, "frozen", False) else [sys.executable, __file__, "--login"]

        def run():
            out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
            if out.strip():
                SESSION[:] = json.loads(out.strip().splitlines()[-1])
                save_session(self.keep.get())
            self.after(0, lambda: self.login_btn.configure(
                state="normal", text="Cerrar sesión" if bool(SESSION) else "Iniciar sesión"))

        threading.Thread(target=run, daemon=True).start()

    def show_login(self, on):
        """El login solo se ofrece si YouTube lo exige (o si ya hay sesión, para poder cerrarla)."""
        for w in (self.login_btn, self.keep_box):
            w.grid() if on else w.grid_remove()

    def check_bot(self, err):
        if "Sign in to confirm" in err:
            self.after(0, self.show_login, True)

    def __init__(self):
        super().__init__(fg_color=BG)
        self.title("JhFastYT")
        self.geometry("900x700")
        self.minsize(580, 560)
        self.out = ctk.StringVar(value=str(OUT_DIR))
        self.pending, self.history, self.tab = [], [], "Pendientes"

        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 8))
        top.columnconfigure(0, weight=1)
        box = ctk.CTkFrame(top, fg_color=PANEL, border_width=2, border_color="#bdbdbd", corner_radius=6)
        box.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        box.columnconfigure(1, weight=1)
        # Hijos con corner_radius=0 y separados del borde: si no, su fondo tapa las esquinas redondeadas del marco.
        ctk.CTkLabel(box, text="", image=icon(0xE71B, 16, MUTED), width=20, height=24).grid(row=0, column=0, padx=(10, 0), pady=5)
        self.url = ctk.CTkEntry(box, placeholder_text="Pega una URL de YouTube aquí y presiona Enter", height=28,
                                border_width=0, corner_radius=0, fg_color=PANEL)
        self.url.grid(row=0, column=1, sticky="ew", padx=(4, 8), pady=4)
        self.url.bind("<Return>", lambda e: self.add())
        ctk.CTkButton(top, text="AGREGAR", image=icon(0xE710, 14), width=108, height=36, corner_radius=6,
                      fg_color=ACCENT, hover_color=HOVER, font=ctk.CTkFont(size=14), command=self.add).grid(row=0, column=1)

        folder = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=8)
        folder.grid(row=1, column=0, sticky="ew", padx=14, pady=6)
        folder.columnconfigure(1, weight=1)
        ctk.CTkButton(folder, text="", image=icon(0xE8B7, 16), width=32, height=26, corner_radius=6,
                      command=self.pick).grid(row=0, column=0, padx=(10, 6), pady=8)
        path = ctk.CTkEntry(folder, textvariable=self.out, state="readonly", height=26, border_width=0,
                            fg_color="#383838", text_color="#d6d6d6")
        path.grid(row=0, column=1, sticky="ew")
        path.bind("<Button-1>", lambda e: self.pick())
        # Si YouTube pide "confirma que no eres un bot", iniciar sesión guarda las cookies para yt-dlp.
        self.login_btn = ctk.CTkButton(folder, text="Cerrar sesión" if bool(SESSION) else "Iniciar sesión",
                                       image=icon(0xE77B, 14), width=118, height=26, corner_radius=6,
                                       fg_color=ACCENT, hover_color=HOVER, command=self.toggle_login)
        self.login_btn.grid(row=0, column=2, padx=10)
        self.keep = ctk.BooleanVar(value=bool(_row and SESSION))
        self.keep_box = ctk.CTkCheckBox(folder, text="Mantener sesión abierta", variable=self.keep, checkbox_width=20,
                                        checkbox_height=20, corner_radius=4, border_width=2, fg_color="#e6e6e6",
                                        hover_color="#ffffff", checkmark_color=BG, border_color="#6a6a6a",
                                        command=lambda: save_session(self.keep.get()))
        self.keep_box.grid(row=1, column=0, columnspan=3, sticky="w", padx=10, pady=(0, 8))
        self.show_login(bool(SESSION))

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=2, column=0, pady=(10, 4))
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=3, column=0, sticky="nsew", padx=8)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        art = ctk.CTkImage(empty_art(), size=(120, 104))
        self.lists, self.tabw = {}, {}
        for name, ic, msg, sub in (
                ("Pendientes", 0xE823, "Agrega videos para armar tu lista", "Pega un enlace de YouTube arriba para comenzar"),
                ("Descargados", 0xE73E, "Aún no hay descargas", "Los videos que descargues aparecerán aquí")):
            imgs = (icon(ic, 15, MUTED), icon(ic, 15))
            b = ctk.CTkButton(bar, text=name, image=imgs[0], width=0, height=26, corner_radius=13,
                              font=ctk.CTkFont(size=14), command=lambda n=name: self.show_tab(n))
            b.pack(side="left", padx=4)
            sf = ctk.CTkScrollableFrame(body, fg_color="transparent")
            sf.grid(row=0, column=0, sticky="nsew")
            empty = ctk.CTkFrame(body, fg_color="transparent")
            empty.grid(row=0, column=0)
            ctk.CTkLabel(empty, text="", image=art).pack()
            ctk.CTkLabel(empty, text=msg, font=ctk.CTkFont(size=24)).pack(pady=(18, 4))
            ctk.CTkLabel(empty, text=sub, text_color="#bdbdbd").pack()
            self.lists[name] = sf
            self.tabw[name] = (b, sf, empty, imgs)

        ctk.CTkFrame(self, height=1, corner_radius=0, fg_color="#2c2c2c").grid(row=4, column=0, sticky="ew")
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.grid(row=5, column=0, sticky="ew", padx=14, pady=8)
        bottom.columnconfigure(2, weight=1)
        self.status = ctk.CTkLabel(bottom, text="Listo", anchor="w", text_color="#bdbdbd")
        self.status.grid(row=0, column=0)
        ctk.CTkFrame(bottom, width=22, height=14, corner_radius=7, fg_color="#8aa597").grid(row=0, column=1, padx=8)
        self.btn = ctk.CTkButton(bottom, text="Descargar todo", height=34, corner_radius=6, fg_color=ACCENT,
                                 hover_color=HOVER, command=self.download)
        self.btn.grid(row=0, column=3)
        self.btn.grid_remove()

        for r in q("SELECT * FROM videos WHERE status='pending' ORDER BY added_at"):
            self.place("Pendientes", Item(self.lists["Pendientes"], dict(r), self.remove, None, self.download))
        for r in q("SELECT * FROM videos WHERE status='done' ORDER BY downloaded_at DESC"):
            self.place("Descargados", Item(self.lists["Descargados"], dict(r), self.remove, self.requeue))
        self.refresh_empty()

    def place(self, tab, item, top=False):
        lst = self.pending if tab == "Pendientes" else self.history
        first = lst[0] if lst and top else None
        if first:
            item.pack(fill="x", padx=8, pady=4, before=first)
            lst.insert(0, item)
        else:
            item.pack(fill="x", padx=8, pady=4)
            lst.append(item)
        self.refresh_empty()

    def show_tab(self, name=None):
        """Pestaña activa en rojo; muestra su lista o, si está vacía, la ilustración."""
        self.tab = name or self.tab
        for n, (b, sf, empty, imgs) in self.tabw.items():
            on, has = n == self.tab, bool(self.pending if n == "Pendientes" else self.history)
            b.configure(fg_color=ACCENT if on else "transparent", hover_color=HOVER if on else "#2a2a2a",
                        text_color="#ffffff" if on else MUTED, image=imgs[on])
            sf.grid() if on and has else sf.grid_remove()
            empty.grid() if on and not has else empty.grid_remove()

    def refresh_empty(self):
        self.show_tab()
        self.sync_btn()

    def sync_btn(self):
        if sum(i.state == "ready" for i in self.pending) >= 2:
            self.btn.grid()
        else:
            self.btn.grid_remove()

    def pick(self):
        d = filedialog.askdirectory(initialdir=self.out.get())
        if d:
            self.out.set(d)

    def add(self):
        url = self.url.get().strip()
        if not url:
            return
        self.url.delete(0, "end")
        self.show_tab("Pendientes")
        item = Item(self.lists["Pendientes"], {"url": url}, self.remove, None, self.download)
        self.place("Pendientes", item)
        threading.Thread(target=self.fetch, args=(item,), daemon=True).start()

    def remove(self, item):
        if item.state == "downloading":
            return
        if item.row.get("id"):
            q("DELETE FROM videos WHERE id=?", item.row["id"])
        (self.pending if item in self.pending else self.history).remove(item)
        item.destroy()
        self.refresh_empty()

    def requeue(self, item):
        q("UPDATE videos SET status='pending', downloaded_at=NULL WHERE id=?", item.row["id"])
        row = dict(q("SELECT * FROM videos WHERE id=?", item.row["id"])[0])
        self.history.remove(item)
        item.destroy()
        self.place("Pendientes", Item(self.lists["Pendientes"], row, self.remove, None, self.download))

    def fetch(self, item):
        try:
            with ydl({**yt_opts(), "skip_download": True}) as y:
                info = y.extract_info(item.row["url"], download=False)
            thumb = None
            try:
                with urllib.request.urlopen(info["thumbnail"], timeout=10) as r:
                    thumb = r.read()
            except Exception:
                pass
            self.after(0, self.loaded, item, info, thumb)
        except Exception as e:
            item.state = "error"
            self.check_bot(str(e))
            self.after(0, item.set_status, f"Error: {str(e)[:90]}")

    def loaded(self, item, info, thumb):
        old = q("SELECT status FROM videos WHERE id=?", info["id"])
        if old:
            self.status.configure(text="Ya está en " + ("Descargados" if old[0]["status"] == "done" else "Pendientes"))
            self.pending.remove(item)
            item.destroy()
            return self.refresh_empty()
        q("INSERT INTO videos VALUES(?,?,?,?,?,?,'pending',NULL,?,NULL,NULL)", info["id"], item.row["url"], info.get("title"),
          info.get("uploader"), info.get("duration"), thumb, datetime.now().isoformat(timespec="seconds"))
        item.set_data(dict(q("SELECT * FROM videos WHERE id=?", info["id"])[0]))
        self.sync_btn()

    def opts(self, item):
        fmt, out = item.fmt.get(), self.out.get()

        def hook(d):
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total:
                    self.after(0, item.set_status, f"Descargando {d['downloaded_bytes'] / total * 100:.0f}%  {d.get('_speed_str', '').strip()}",
                               d["downloaded_bytes"] / total * 100)
            elif d["status"] == "finished":
                self.after(0, item.set_status, "Procesando…")

        o = {**yt_opts(), "outtmpl": f"{out}/%(title)s.%(ext)s", "progress_hooks": [hook]}
        if item.mode.get() == "Audio":
            o["format"] = "bestaudio/best"
            o["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": fmt}]
        else:
            qual = item.quality.get()
            h = "" if qual == "Mejor" else f"[height<={qual}]"
            o["format"] = f"bv*{h}+ba/b{h}"
            o["merge_output_format"] = fmt
        return o

    def download(self, items=None):
        todo = [i for i in (items or self.pending) if i.state == "ready"]
        if not todo:
            return
        for i in todo:
            i.state = "downloading"
            i.dl_btn.configure(state="disabled")
            i.spin()
            i.set_status("En cola…")
        self.sync_btn()
        threading.Thread(target=self.run, args=(todo,), daemon=True).start()

    def run(self, todo):
        for item in todo:
            label = item.label()
            try:
                with ydl(self.opts(item)) as y:
                    info = y.extract_info(item.row["url"])
                self.after(0, self.mark_done, item, label, info["requested_downloads"][-1]["filepath"])
            except Exception as e:
                item.state = "ready"
                self.check_bot(str(e))
                self.after(0, self.failed, item, str(e)[:90])

    def failed(self, item, msg):
        item.dl_btn.configure(state="normal")
        item.set_status(f"Error: {msg}")
        self.sync_btn()

    def mark_done(self, item, label, path):
        q("UPDATE videos SET status='done', fmt=?, downloaded_at=?, path=? WHERE id=?", label,
          datetime.now().strftime("%Y-%m-%d %H:%M"), path, item.row["id"])
        row = dict(q("SELECT * FROM videos WHERE id=?", item.row["id"])[0])
        self.pending.remove(item)
        item.destroy()
        self.place("Descargados", Item(self.lists["Descargados"], row, self.remove, self.requeue), top=True)


def login_window():
    """Proceso aparte (webview y tkinter no comparten hilo principal): login en Google y imprime las cookies por stdout (sin tocar disco)."""
    import webview
    from email.utils import parsedate_to_datetime

    w = webview.create_window("Iniciar sesión en YouTube", "https://accounts.google.com/ServiceLogin?service=youtube&continue=https://www.youtube.com/")

    def saved():
        if "youtube.com" not in (w.get_current_url() or ""):
            return
        rows = []
        for c in w.get_cookies():
            for m in c.values():
                try:
                    exp = int(parsedate_to_datetime(m["expires"]).timestamp()) if m["expires"] else 0
                except (ValueError, OverflowError):
                    exp = 0
                rows.append({"name": m.key, "value": m.value, "domain": m["domain"], "path": m["path"] or "/",
                             "secure": bool(m["secure"]), "expires": max(exp, 0)})
        if any(r["name"] == "SAPISID" for r in rows):
            os.write(1, json.dumps(rows).encode())
            w.destroy()

    w.events.loaded += saved
    webview.start()


if __name__ == "__main__":
    if "--login" in sys.argv:
        login_window()
        sys.exit()
    try:
        App().mainloop()
    except Exception:
        import traceback

        (DATA / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
