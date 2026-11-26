"""
Channel Downloader
Browse a YouTube channel's videos, tick the ones you want and download them.

Requires:  pip install -U "yt-dlp[default]" sv-ttk pillow
Optional:  ffmpeg (1080p+ and MP3) and Deno (JS runtime yt-dlp uses for YouTube)
"""

import io
import itertools
import json
import math
import os
import queue
import shutil
import sys
import threading
import urllib.request
import webbrowser
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, font as tkfont

try:
    import yt_dlp
except ImportError:
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror("yt-dlp missing",
                         "The yt-dlp package is not installed.\n\nRun setup.bat and try again.")
    raise SystemExit(1)

try:
    import sv_ttk  # Windows 11 "Sun Valley" theme
except Exception:
    sv_ttk = None

try:
    from PIL import Image, ImageTk
except Exception:
    Image = ImageTk = None


APP_NAME = "Channel Downloader"
DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "YouTube")
SETTINGS_PATH = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                             "ChannelDownloader", "settings.json")
QUALITIES = ["Best available", "1080p", "720p", "480p", "Audio only (MP3)"]
HEIGHTS = {"1080p": 1080, "720p": 720, "480p": 480}
TABS = {"Videos": "videos", "Shorts": "shorts", "Live streams": "streams"}
DETAIL_WORKERS = 4
DROP_KEYS = {"url", "fragments", "http_headers", "downloader_options", "manifest_url",
             "fragment_base_url", "_decryption_key_url", "hls_aes", "extra_param_to_segment_url"}

ACCENT = {"dark": "#57c8ff", "light": "#005fb8"}
BORDER = {"dark": "#9a9a9a", "light": "#6e6e6e"}
MUTED = {"dark": "#a0a0a0", "light": "#5f5f5f"}
LOG_BG = {"dark": "#1c1c1c", "light": "#fbfbfb"}
LOG_FG = {"dark": "#d0d0d0", "light": "#303030"}
GOOD = {"dark": "#6ccb5f", "light": "#0f7b0f"}


# ---------------------------------------------------------------- helpers
def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def normalise_channel(text):
    text = text.strip().rstrip("/")
    if not text:
        return ""
    if text.startswith("@"):
        return f"https://www.youtube.com/{text}"
    if not text.startswith("http"):
        return ("https://" + text) if "youtube.com" in text else f"https://www.youtube.com/@{text}"
    for suffix in ("/videos", "/shorts", "/streams", "/featured", "/playlists", "/about", "/community"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text


def fmt_duration(seconds):
    if not seconds:
        return ""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_views(n):
    if n is None:
        return ""
    for div, unit in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if n >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".") + unit
    return str(n)


def fmt_date(d):
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if d and len(d) == 8 else ""


def human_size(n):
    if not n:
        return ""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB", "MB") else f"{n:.2f} {unit}"
        n /= 1024


def format_spec(quality, has_ffmpeg):
    if quality.startswith("Audio"):
        return "bestaudio/best"
    h = HEIGHTS.get(quality)
    if has_ffmpeg:
        return f"bestvideo*[height<={h}]+bestaudio/best[height<={h}]" if h else "bestvideo*+bestaudio/best"
    return f"best[height<={h}][ext=mp4]/best[height<={h}]/best" if h else "best[ext=mp4]/best"


def _fmt_bytes(f, duration):
    if not f:
        return 0
    s = f.get("filesize") or f.get("filesize_approx")
    if not s and f.get("tbr") and duration:
        s = f["tbr"] * 125 * duration
    return s or 0


def _has(codec):
    return codec not in (None, "none")


def heuristic_size(formats, duration, quality, has_ffmpeg):
    audios = [f for f in formats if not _has(f.get("vcodec")) and _has(f.get("acodec"))]
    best_audio = max(audios, key=lambda f: f.get("abr") or f.get("tbr") or 0, default=None)
    if quality.startswith("Audio"):
        return _fmt_bytes(best_audio, duration)
    h = HEIGHTS.get(quality) or 10 ** 6
    if has_ffmpeg:
        vids = [f for f in formats if _has(f.get("vcodec")) and (f.get("height") or 0) <= h]
        v = max(vids, key=lambda f: (f.get("height") or 0, f.get("fps") or 0, f.get("tbr") or 0), default=None)
        total = _fmt_bytes(v, duration)
        if v and not _has(v.get("acodec")):
            total += _fmt_bytes(best_audio, duration)
        return total
    muxed = [f for f in formats if _has(f.get("vcodec")) and _has(f.get("acodec")) and (f.get("height") or 0) <= h]
    return _fmt_bytes(max(muxed, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0), default=None), duration)


def set_titlebar_dark(win, dark):
    """Dark window title bar on Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
        # nudge Windows to repaint the title bar
        win.withdraw()
        win.deiconify()
    except Exception:
        pass


class SilentLogger:
    def __init__(self, sink=None):
        self.sink = sink

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        if self.sink:
            self.sink(("log", msg))


# ===================================================================== App
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.settings = self._load_settings()
        self.title(APP_NAME)
        self.geometry(self.settings.get("geometry", "1280x800"))
        self.minsize(980, 600)
        try:
            self.iconbitmap(resource_path("app.ico"))
        except Exception:
            pass

        # state
        self.videos = []                 # flat entries, current order
        self.by_id = {}                  # id -> entry
        self.details = {}                # id -> {duration, upload_date, view_count, formats}
        self.sizes = {}                  # id -> bytes for current quality
        self.checked = set()
        self.downloaded = set()
        self.marks = {}                  # id -> download status glyph
        self.gen = 0
        self.events = queue.Queue()
        self.busy = False
        self.cancel_flag = threading.Event()
        self.has_ffmpeg = shutil.which("ffmpeg") is not None
        self.theme = self.settings.get("theme", "dark") if sv_ttk else "light"
        self._sort_state = (None, False)
        self._last_vis = None
        self._last_check_row = None
        self._summary_pending = False
        self._filter_job = None
        self.preview_id = None
        self.thumb_cache = {}
        self._thumb_img = None

        # background detail fetching (sizes, dates)
        self.detail_q = queue.PriorityQueue()
        self.detail_state = {}
        self.detail_prio = {}
        self.detail_lock = threading.Lock()
        self._seq = itertools.count()
        self._selector_ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "check_formats": False,
                                               "logger": SilentLogger()})
        self._selectors = {}
        for _ in range(DETAIL_WORKERS):
            threading.Thread(target=self._detail_worker, daemon=True).start()

        self._apply_theme(initial=True)
        self._build_ui()
        self._refresh_theme_bits()
        self._read_archive()
        self.after(100, self._pump_events)
        self.after(500, self._poll_visible)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        set_titlebar_dark(self, self.theme == "dark")

        if not self.has_ffmpeg:
            self._log("ffmpeg not found: downloads use single-file MP4 (usually 720p max) and MP3 is unavailable. "
                      "Run setup.bat to install it.")
        if Image is None:
            self._log("Pillow not installed: thumbnails are disabled. Run setup.bat to add it.")
        if self.settings.get("channel"):
            self.channel_var.set(self.settings["channel"])

    # ============================================================ theme
    def _apply_theme(self, initial=False):
        style = ttk.Style(self)
        if sv_ttk:
            sv_ttk.set_theme(self.theme)
        elif initial:
            if "vista" in style.theme_names():
                style.theme_use("vista")
            style.configure("Accent.TButton")
            style.configure("Card.TFrame", relief="groove", borderwidth=1)

        base = tkfont.nametofont("TkDefaultFont")
        fam = base.actual("family")
        self.f_title = tkfont.Font(family=fam, size=17, weight="bold")
        self.f_h2 = tkfont.Font(family=fam, size=13, weight="bold")
        self.f_bold = tkfont.Font(family=fam, size=10, weight="bold")
        self.f_small = tkfont.Font(family=fam, size=9)

        style.configure("Treeview", rowheight=32)
        style.configure("Title.TLabel", font=self.f_title)
        style.configure("H2.TLabel", font=self.f_h2)
        style.configure("Bold.TLabel", font=self.f_bold)
        style.configure("Muted.TLabel", foreground=MUTED[self.theme])
        style.configure("Small.TLabel", foreground=MUTED[self.theme], font=self.f_small)
        style.configure("Good.TLabel", foreground=GOOD[self.theme], font=self.f_bold)
        self._make_checkbox_images()

    def _make_checkbox_images(self):
        S = 20
        acc, border = ACCENT[self.theme], BORDER[self.theme]
        white = "#ffffff" if self.theme == "light" else "#000000"

        def dist_seg(px, py, ax, ay, bx, by):
            dx, dy = bx - ax, by - ay
            t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
            return math.hypot(px - (ax + t * dx), py - (ay + t * dy))

        def build(kind):
            img = tk.PhotoImage(width=S, height=S)
            r, half, c = 4.0, 8.0, S / 2
            for y in range(S):
                for x in range(S):
                    px, py = x + 0.5, y + 0.5
                    qx = max(abs(px - c) - (half - r), 0)
                    qy = max(abs(py - c) - (half - r), 0)
                    d = math.hypot(qx, qy) - r
                    if d > 0:
                        continue
                    if kind == "off":
                        if d > -1.4:
                            img.put(border, (x, y))
                        continue
                    colour = acc
                    if kind == "on":
                        if min(dist_seg(px, py, 5.5, 10.5, 8.6, 13.5), dist_seg(px, py, 8.6, 13.5, 14.5, 7)) < 1.25:
                            colour = white
                    elif kind == "some":
                        if 6 <= px <= 14 and 9 <= py <= 11:
                            colour = white
                    img.put(colour, (x, y))
            return img

        self.img_off, self.img_on, self.img_some = build("off"), build("on"), build("some")

    def toggle_theme(self):
        if not sv_ttk:
            return
        self.theme = "light" if self.theme == "dark" else "dark"
        self._apply_theme()
        self._refresh_theme_bits()
        for iid in self.tree.get_children():
            self.tree.item(iid, image=self.img_on if iid[1:] in self.checked else self.img_off)
        self._update_header_check()
        set_titlebar_dark(self, self.theme == "dark")

    def _refresh_theme_bits(self):
        self.log.configure(background=LOG_BG[self.theme], foreground=LOG_FG[self.theme],
                           insertbackground=LOG_FG[self.theme])
        self.thumb_label.configure(background=LOG_BG[self.theme])
        self.theme_btn.configure(text="☀  Light" if self.theme == "dark" else "☾  Dark",
                                 state="normal" if sv_ttk else "disabled")
        self.tree.tag_configure("saved", foreground=GOOD[self.theme])

    # =============================================================== UI
    def _build_ui(self):
        outer = ttk.Frame(self, padding=(18, 14, 18, 12))
        outer.pack(fill="both", expand=True)

        # ---- header
        head = ttk.Frame(outer)
        head.pack(fill="x")
        ttk.Label(head, text=APP_NAME, style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="  browse & download a channel's videos", style="Muted.TLabel").pack(side="left", pady=(6, 0))
        self.theme_btn = ttk.Button(head, text="", width=9, command=self.toggle_theme)
        self.theme_btn.pack(side="right")

        # ---- channel card
        card = ttk.Frame(outer, style="Card.TFrame", padding=12)
        card.pack(fill="x", pady=(12, 10))
        ttk.Label(card, text="Channel", style="Bold.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.channel_var = tk.StringVar()
        ent = ttk.Entry(card, textvariable=self.channel_var)
        ent.grid(row=0, column=1, sticky="ew")
        ent.bind("<Return>", lambda e: self.load_channel())
        ent.focus()
        self.tab_var = tk.StringVar(value="Videos")
        ttk.Combobox(card, textvariable=self.tab_var, values=list(TABS), width=12,
                     state="readonly").grid(row=0, column=2, padx=(10, 0))
        ttk.Label(card, text="Max").grid(row=0, column=3, padx=(12, 6))
        self.limit_var = tk.StringVar(value="All")
        ttk.Combobox(card, textvariable=self.limit_var, width=6,
                     values=["50", "100", "250", "500", "1000", "All"]).grid(row=0, column=4)
        self.load_btn = ttk.Button(card, text="Load videos", style="Accent.TButton", command=self.load_channel)
        self.load_btn.grid(row=0, column=5, padx=(12, 0))
        ttk.Label(card, text="Paste a channel link or @handle, e.g.  @RealCivilEngineerGaming",
                  style="Small.TLabel").grid(row=1, column=1, sticky="w", pady=(4, 0))
        card.columnconfigure(1, weight=1)

        # ---- channel heading + toolbar
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(2, 8))
        self.chan_title = ttk.Label(bar, text="No channel loaded", style="H2.TLabel")
        self.chan_title.pack(side="left")
        self.chan_sub = ttk.Label(bar, text="", style="Muted.TLabel")
        self.chan_sub.pack(side="left", padx=(10, 0), pady=(3, 0))

        tools = ttk.Frame(outer)
        tools.pack(fill="x", pady=(0, 8))
        ttk.Label(tools, text="Search", style="Bold.TLabel").pack(side="left")
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self._schedule_filter())
        ttk.Entry(tools, textvariable=self.filter_var, width=36).pack(side="left", padx=(6, 12))
        ttk.Button(tools, text="Tick all", command=lambda: self._tick_visible(True)).pack(side="left")
        ttk.Button(tools, text="Untick all", command=lambda: self._tick_visible(False)).pack(side="left", padx=6)
        self.summary = ttk.Label(tools, text="Nothing ticked", style="Bold.TLabel")
        self.summary.pack(side="right")

        # ---- list + preview
        pane = ttk.PanedWindow(outer, orient="horizontal")
        pane.pack(fill="both", expand=True)

        left = ttk.Frame(pane)
        cols = ("title", "date", "length", "views", "size", "state")
        self.tree = ttk.Treeview(left, columns=cols, show="tree headings", selectmode="extended")
        self.tree.column("#0", width=46, minwidth=46, stretch=False, anchor="center")
        self.tree.heading("#0", image=self.img_off, command=self._toggle_all_visible)
        spec = {"title": ("Title", 460, "w", True), "date": ("Uploaded", 105, "center", False),
                "length": ("Length", 80, "center", False), "views": ("Views", 80, "e", False),
                "size": ("Size", 100, "e", False), "state": ("", 40, "center", False)}
        for c, (label, w, anchor, stretch) in spec.items():
            self.tree.heading(c, text=label, anchor=anchor if c != "title" else "w")
            if label:
                self.tree.heading(c, command=lambda c=c: self._sort_by(c))
            self.tree.column(c, width=w, minwidth=40, anchor=anchor, stretch=stretch)
        vsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self._on_tree_click, add=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_select())
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<space>", lambda e: (self._toggle_rows(self.tree.selection()), "break")[1])
        self.tree.bind("<Button-3>", self._context_menu)
        pane.add(left, weight=4)

        right = ttk.Frame(pane, style="Card.TFrame", padding=14)
        self._blank = tk.PhotoImage(width=320, height=180)
        self.thumb_label = tk.Label(right, image=self._blank, width=320, height=180, bd=0,
                                    text="", compound="center")
        self.thumb_label.pack(anchor="n")
        self.p_title = ttk.Label(right, text="Select a video to preview it", style="Bold.TLabel",
                                 wraplength=320, justify="left")
        self.p_title.pack(anchor="w", pady=(12, 4), fill="x")
        self.p_meta = ttk.Label(right, text="", style="Muted.TLabel", wraplength=320, justify="left")
        self.p_meta.pack(anchor="w")
        self.p_size = ttk.Label(right, text="", style="Bold.TLabel")
        self.p_size.pack(anchor="w", pady=(6, 12))
        pb = ttk.Frame(right)
        pb.pack(anchor="w", fill="x")
        self.p_open = ttk.Button(pb, text="Open on YouTube", command=self._preview_open, state="disabled")
        self.p_open.pack(side="left")
        self.p_dl = ttk.Button(pb, text="Download this", command=self._preview_download, state="disabled")
        self.p_dl.pack(side="left", padx=8)
        pane.add(right, weight=0)

        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="Tick / untick", command=lambda: self._toggle_rows(self.tree.selection()))
        self.menu.add_command(label="Open on YouTube", command=self._open_selected)
        self.menu.add_command(label="Copy link", command=self._copy_link)
        self.menu.add_separator()
        self.menu.add_command(label="Download highlighted",
                              command=lambda: self._start_download(self._highlighted_videos()))

        # ---- download card
        dl = ttk.Frame(outer, style="Card.TFrame", padding=12)
        dl.pack(fill="x", pady=(10, 0))
        r0 = ttk.Frame(dl)
        r0.pack(fill="x")
        ttk.Label(r0, text="Quality", style="Bold.TLabel").pack(side="left")
        default_q = "Best available" if self.has_ffmpeg else "720p"
        self.quality_var = tk.StringVar(value=self.settings.get("quality", default_q))
        q = ttk.Combobox(r0, textvariable=self.quality_var, values=QUALITIES, width=17, state="readonly")
        q.pack(side="left", padx=(8, 14))
        q.bind("<<ComboboxSelected>>", lambda e: self._recompute_sizes())
        self.subs_var = tk.BooleanVar(value=self.settings.get("subs", False))
        ttk.Checkbutton(r0, text="Subtitles", variable=self.subs_var).pack(side="left")
        self.thumb_var = tk.BooleanVar(value=self.settings.get("thumb", False))
        ttk.Checkbutton(r0, text="Thumbnail", variable=self.thumb_var).pack(side="left", padx=(10, 0))
        ttk.Label(r0, text="Save to", style="Bold.TLabel").pack(side="left", padx=(20, 8))
        self.dir_var = tk.StringVar(value=self.settings.get("dir", DEFAULT_DIR))
        ttk.Entry(r0, textvariable=self.dir_var).pack(side="left", fill="x", expand=True)
        ttk.Button(r0, text="Browse…", command=self._choose_dir).pack(side="left", padx=(8, 0))
        ttk.Button(r0, text="Open folder", command=self._open_folder).pack(side="left", padx=(6, 0))

        r1 = ttk.Frame(dl)
        r1.pack(fill="x", pady=(12, 0))
        self.dl_btn = ttk.Button(r1, text="⬇  Download ticked", style="Accent.TButton",
                                 command=self.download_ticked, width=22)
        self.dl_btn.pack(side="left")
        self.dl_all_btn = ttk.Button(r1, text="Download all", command=self.download_all, width=14)
        self.dl_all_btn.pack(side="left", padx=8)
        self.cancel_btn = ttk.Button(r1, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_btn.pack(side="left")
        self.log_btn = ttk.Button(r1, text="Log ▾", width=7, command=self._toggle_log)
        self.log_btn.pack(side="right")
        self.status = ttk.Label(r1, text="Ready", style="Muted.TLabel", width=46, anchor="w")
        self.status.pack(side="right", padx=(10, 8))
        self.progress = ttk.Progressbar(r1, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True, padx=(14, 0))

        self.log = tk.Text(dl, height=5, state="disabled", wrap="word", font=("Consolas", 9),
                           relief="flat", bd=0, padx=8, pady=6)
        self.log_visible = False

    # =========================================================== helpers
    def _log(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _toggle_log(self):
        self.log_visible = not self.log_visible
        if self.log_visible:
            self.log.pack(fill="x", pady=(10, 0))
            self.log_btn.configure(text="Log ▴")
        else:
            self.log.pack_forget()
            self.log_btn.configure(text="Log ▾")

    def _set_busy(self, busy, downloading=False):
        self.busy = busy
        st = "disabled" if busy else "normal"
        for b in (self.load_btn, self.dl_btn, self.dl_all_btn):
            b.configure(state=st)
        self.p_dl.configure(state="disabled" if busy or not self.preview_id else "normal")
        self.cancel_btn.configure(state="normal" if busy and downloading else "disabled")
        if busy and not downloading:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress["value"] = 0

    @staticmethod
    def _iid(vid):
        return "v" + vid

    def _visible_videos(self):
        q = self.filter_var.get().strip().lower()
        return [v for v in self.videos if not q or q in (v.get("title") or "").lower()]

    def _video_url(self, vid):
        return f"https://www.youtube.com/watch?v={vid}"

    def _size_text(self, vid):
        st = self.detail_state.get(vid)
        if vid in self.sizes:
            return human_size(self.sizes[vid]) or "?"
        if st == "error":
            return "n/a"
        if st in ("queued", "loading"):
            return "…"
        return ""

    def _row_values(self, v):
        vid = v["id"]
        d = self.details.get(vid, {})
        return (v.get("title") or "(untitled)",
                fmt_date(d.get("upload_date") or v.get("upload_date")),
                fmt_duration(d.get("duration") or v.get("duration")),
                fmt_views(d.get("view_count") if d.get("view_count") is not None else v.get("view_count")),
                self._size_text(vid),
                "✓" if vid in self.downloaded else self.marks.get(vid, ""))

    def _populate(self):
        self.tree.delete(*self.tree.get_children())
        for v in self._visible_videos():
            self.tree.insert("", "end", iid=self._iid(v["id"]), text="",
                             image=self.img_on if v["id"] in self.checked else self.img_off,
                             values=self._row_values(v),
                             tags=("saved",) if v["id"] in self.downloaded else ())
        self._last_vis = None
        self._update_header_check()
        self._schedule_summary()

    def _refresh_row(self, vid):
        iid = self._iid(vid)
        if self.tree.exists(iid):
            self.tree.item(iid, values=self._row_values(self.by_id[vid]),
                           tags=("saved",) if vid in self.downloaded else ())

    def _schedule_filter(self):
        if self._filter_job:
            self.after_cancel(self._filter_job)
        self._filter_job = self.after(200, self._populate)

    def _sort_by(self, col):
        keys = {"title": lambda v: (v.get("title") or "").lower(),
                "date": lambda v: self.details.get(v["id"], {}).get("upload_date") or "",
                "length": lambda v: v.get("duration") or 0,
                "views": lambda v: v.get("view_count") or 0,
                "size": lambda v: self.sizes.get(v["id"], -1)}
        if self._sort_state[0] == col:
            reverse = not self._sort_state[1]
        else:
            reverse = col != "title"
        self._sort_state = (col, reverse)
        self.videos.sort(key=keys[col], reverse=reverse)
        self._populate()

    # ------------------------------------------------------------ ticking
    def _set_checked(self, vids, value):
        for vid in vids:
            if value:
                self.checked.add(vid)
            else:
                self.checked.discard(vid)
            iid = self._iid(vid)
            if self.tree.exists(iid):
                self.tree.item(iid, image=self.img_on if value else self.img_off)
        if value:
            self._want_details(vids, 0)
        self._update_header_check()
        self._schedule_summary()

    def _toggle_rows(self, iids):
        vids = [i[1:] for i in iids]
        if vids:
            self._set_checked(vids, not all(v in self.checked for v in vids))

    def _tick_visible(self, value):
        self._set_checked([i[1:] for i in self.tree.get_children()], value)

    def _toggle_all_visible(self):
        kids = self.tree.get_children()
        self._tick_visible(not (kids and all(i[1:] in self.checked for i in kids)))

    def _update_header_check(self):
        kids = self.tree.get_children()
        n = sum(1 for i in kids if i[1:] in self.checked)
        img = self.img_off if n == 0 else (self.img_on if n == len(kids) else self.img_some)
        self.tree.heading("#0", image=img)

    def _on_tree_click(self, e):
        if self.tree.identify_region(e.x, e.y) not in ("tree", "cell") or self.tree.identify_column(e.x) != "#0":
            return None
        row = self.tree.identify_row(e.y)
        if not row:
            return "break"
        if (e.state & 0x0001) and self._last_check_row and self.tree.exists(self._last_check_row):
            kids = self.tree.get_children()
            a, b = sorted((kids.index(self._last_check_row), kids.index(row)))
            self._set_checked([i[1:] for i in kids[a:b + 1]], row[1:] not in self.checked)
        else:
            self._toggle_rows([row])
        self._last_check_row = row
        return "break"

    def _schedule_summary(self):
        if not self._summary_pending:
            self._summary_pending = True
            self.after(150, self._update_summary)

    def _update_summary(self):
        self._summary_pending = False
        n = len(self.checked)
        if not n:
            self.summary.configure(text="Nothing ticked")
            self.dl_btn.configure(text="⬇  Download ticked")
            return
        total = sum(self.sizes.get(v, 0) for v in self.checked)
        pending = sum(1 for v in self.checked if v not in self.sizes and self.detail_state.get(v) != "error")
        txt = f"{n} ticked  ·  {human_size(total) or '0 MB'}"
        if pending:
            txt += f"  (+{pending} still sizing…)"
        self.summary.configure(text=txt)
        self.dl_btn.configure(text=f"⬇  Download ticked ({n})")

    # --------------------------------------------------- preview & menus
    def _highlighted_videos(self):
        return [i[1:] for i in self.tree.selection()]

    def _on_select(self):
        sel = self.tree.selection()
        if not sel:
            return
        vid = sel[0][1:]
        self.preview_id = vid
        self._want_details([vid], 0)
        self._update_preview()
        self.p_open.configure(state="normal")
        self.p_dl.configure(state="disabled" if self.busy else "normal")
        self._load_thumb(vid)

    def _update_preview(self):
        vid = self.preview_id
        if not vid or vid not in self.by_id:
            return
        v = self.by_id[vid]
        title, date, length, views, size, _ = self._row_values(v)
        self.p_title.configure(text=title)
        bits = [b for b in (date, length, f"{views} views" if views else "") if b]
        if vid in self.downloaded:
            bits.append("already downloaded ✓")
        self.p_meta.configure(text="  ·  ".join(bits))
        self.p_size.configure(text=f"Download size: {size}" if size and size != "…" else
                              ("Working out size…" if size == "…" else ""))

    def _load_thumb(self, vid):
        if Image is None:
            self.thumb_label.configure(image=self._blank, text="(install Pillow for thumbnails)")
            return
        if vid in self.thumb_cache:
            self._show_thumb(vid, self.thumb_cache[vid])
            return
        self.thumb_label.configure(image=self._blank, text="Loading…")

        def fetch():
            try:
                req = urllib.request.Request(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                                             headers={"User-Agent": "Mozilla/5.0"})
                data = urllib.request.urlopen(req, timeout=10).read()
                self.events.put(("thumb", vid, data))
            except Exception:
                self.events.put(("thumb", vid, None))
        threading.Thread(target=fetch, daemon=True).start()

    def _show_thumb(self, vid, data):
        if vid != self.preview_id:
            return
        if not data:
            self.thumb_label.configure(image=self._blank, text="No thumbnail")
            return
        try:
            im = Image.open(io.BytesIO(data)).convert("RGB").resize((320, 180), Image.LANCZOS)
            self._thumb_img = ImageTk.PhotoImage(im)
            self.thumb_label.configure(image=self._thumb_img, text="")
        except Exception:
            self.thumb_label.configure(image=self._blank, text="No thumbnail")

    def _preview_open(self):
        if self.preview_id:
            webbrowser.open(self._video_url(self.preview_id))

    def _preview_download(self):
        if self.preview_id:
            self._start_download([self.preview_id])

    def _on_double(self, e):
        if self.tree.identify_column(e.x) == "#0":
            return "break"
        row = self.tree.identify_row(e.y)
        if row:
            webbrowser.open(self._video_url(row[1:]))
        return "break"

    def _open_selected(self):
        for vid in self._highlighted_videos()[:5]:
            webbrowser.open(self._video_url(vid))

    def _copy_link(self):
        links = "\n".join(self._video_url(v) for v in self._highlighted_videos())
        if links:
            self.clipboard_clear()
            self.clipboard_append(links)

    def _context_menu(self, e):
        row = self.tree.identify_row(e.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        if self.tree.selection():
            self.menu.tk_popup(e.x_root, e.y_root)

    def _choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or DEFAULT_DIR)
        if d:
            self.dir_var.set(os.path.normpath(d))
            self._read_archive()
            self._populate()

    def _open_folder(self):
        d = self.dir_var.get() or DEFAULT_DIR
        os.makedirs(d, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(d)
        else:
            webbrowser.open("file://" + d)

    def _archive_path(self):
        return os.path.join(self.dir_var.get() or DEFAULT_DIR, ".downloaded.txt")

    def _read_archive(self):
        self.downloaded = set()
        try:
            with open(self._archive_path(), encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) == 2 and parts[0] == "youtube":
                        self.downloaded.add(parts[1])
        except OSError:
            pass

    # ===================================================== detail fetching
    def _want_details(self, vids, prio):
        with self.detail_lock:
            for vid in vids:
                st = self.detail_state.get(vid)
                if st in ("loading", "done", "error"):
                    continue
                if st == "queued" and prio >= self.detail_prio.get(vid, 9):
                    continue
                self.detail_state[vid] = "queued"
                self.detail_prio[vid] = prio
                self.detail_q.put((prio, next(self._seq), self.gen, vid))
        for vid in vids:
            iid = self._iid(vid)
            if vid not in self.sizes and self.tree.exists(iid) and self.detail_state.get(vid) == "queued":
                self.tree.set(iid, "size", "…")

    def _detail_worker(self):
        ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                                "noplaylist": True, "check_formats": False, "logger": SilentLogger()})
        while True:
            prio, _, gen, vid = self.detail_q.get()
            with self.detail_lock:
                if gen != self.gen or self.detail_state.get(vid) != "queued":
                    continue
                self.detail_state[vid] = "loading"
            try:
                info = ydl.extract_info(self._video_url(vid), download=False)
                data = {"duration": info.get("duration"), "upload_date": info.get("upload_date"),
                        "view_count": info.get("view_count"),
                        "formats": [{k: v for k, v in f.items() if k not in DROP_KEYS}
                                    for f in (info.get("formats") or [])]}
                with self.detail_lock:
                    if gen == self.gen:
                        self.detail_state[vid] = "done"
                self.events.put(("details", gen, vid, data))
            except Exception:
                with self.detail_lock:
                    if gen == self.gen:
                        self.detail_state[vid] = "error"
                self.events.put(("details_err", gen, vid))

    def _estimate_size(self, data):
        formats, dur = data.get("formats") or [], data.get("duration")
        q = self.quality_var.get()
        if not formats:
            return 0
        if q.startswith("Audio") and self.has_ffmpeg and dur:
            return 192 * 125 * dur  # 192 kbps MP3
        spec = format_spec(q, self.has_ffmpeg)
        try:
            sel = self._selectors.get(spec)
            if sel is None:
                sel = self._selectors[spec] = self._selector_ydl.build_format_selector(spec)
            ctx = {"formats": formats,
                   "has_merged_format": any("none" not in (f.get("acodec"), f.get("vcodec")) for f in formats),
                   "incomplete_formats": (all(f.get("vcodec") == "none" for f in formats)
                                          or all(f.get("acodec") == "none" for f in formats))}
            chosen = next(iter(sel(ctx)), None)
            if chosen:
                total = sum(_fmt_bytes(p, dur) for p in (chosen.get("requested_formats") or [chosen]))
                if total:
                    return total
        except Exception:
            pass
        return heuristic_size(formats, dur, q, self.has_ffmpeg)

    def _recompute_sizes(self):
        for vid, data in self.details.items():
            self.sizes[vid] = self._estimate_size(data)
            self._refresh_row(vid)
        self._update_preview()
        self._schedule_summary()

    def _poll_visible(self):
        try:
            kids = self.tree.get_children()
            if kids:
                first, last = self.tree.yview()
                n = len(kids)
                a, b = max(0, int(first * n) - 2), min(n, int(last * n) + 3)
                key = (a, b, n, self.gen)
                if key != self._last_vis:
                    self._last_vis = key
                    self._want_details([i[1:] for i in kids[a:b]], 1)
        finally:
            self.after(400, self._poll_visible)

    # ========================================================= event pump
    def _pump_events(self):
        try:
            for _ in range(400):
                kind, *data = self.events.get_nowait()
                if kind == "log":
                    self._log(data[0])
                elif kind == "status":
                    self.status.configure(text=data[0])
                elif kind == "progress":
                    self.progress["value"] = data[0]
                elif kind == "details":
                    gen, vid, d = data
                    if gen == self.gen and vid in self.by_id:
                        self.details[vid] = d
                        self.sizes[vid] = self._estimate_size(d)
                        self._refresh_row(vid)
                        if vid == self.preview_id:
                            self._update_preview()
                        self._schedule_summary()
                elif kind == "details_err":
                    gen, vid = data
                    if gen == self.gen and vid in self.by_id:
                        self._refresh_row(vid)
                        self._schedule_summary()
                elif kind == "thumb":
                    vid, blob = data
                    if blob:
                        self.thumb_cache[vid] = blob
                        if len(self.thumb_cache) > 200:
                            self.thumb_cache.pop(next(iter(self.thumb_cache)))
                    self._show_thumb(vid, blob)
                elif kind == "row_state":
                    vid, mark = data
                    self.marks[vid] = mark
                    iid = self._iid(vid)
                    if self.tree.exists(iid):
                        self.tree.set(iid, "state", mark)
                elif kind == "saved":
                    vid = data[0]
                    self.downloaded.add(vid)
                    if vid in self.by_id:
                        self._refresh_row(vid)
                    if vid == self.preview_id:
                        self._update_preview()
                elif kind == "loaded":
                    self._on_loaded(*data)
                elif kind == "done":
                    self._set_busy(False)
                    self.status.configure(text=data[0])
                    self._log(data[0])
                elif kind == "error":
                    self._set_busy(False)
                    self.status.configure(text="Error")
                    self._log("Error: " + data[0])
                    messagebox.showerror(APP_NAME, data[0])
        except queue.Empty:
            pass
        self.after(80, self._pump_events)

    # ======================================================= load channel
    def load_channel(self):
        if self.busy:
            return
        base = normalise_channel(self.channel_var.get())
        if not base:
            messagebox.showinfo(APP_NAME, "Enter a channel link or @handle, e.g. @veritasium")
            return
        url = f"{base}/{TABS[self.tab_var.get()]}"
        limit = self.limit_var.get().strip()
        limit = int(limit) if limit.isdigit() else None
        self._set_busy(True)
        self.status.configure(text="Fetching video list… (big channels take a little while)")
        self._log(f"Fetching {url}")
        threading.Thread(target=self._load_worker, args=(url, limit), daemon=True).start()

    def _load_worker(self, url, limit):
        opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
                "skip_download": True, "logger": SilentLogger(self.events.put)}
        if limit:
            opts["playlistend"] = limit
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            entries = [e for e in (info.get("entries") or []) if e]
            if entries and entries[0].get("_type") == "playlist":
                entries = [x for sub in entries for x in (sub.get("entries") or []) if x]
            seen, clean = set(), []
            for e in entries:
                if e.get("id") and e["id"] not in seen:
                    seen.add(e["id"])
                    clean.append(e)
            title = info.get("channel") or info.get("uploader") or info.get("title") or url
            self.events.put(("loaded", title, clean))
        except Exception as exc:
            self.events.put(("error", f"Could not load channel:\n{exc}"))

    def _on_loaded(self, title, entries):
        with self.detail_lock:
            self.gen += 1
            self.detail_state.clear()
            self.detail_prio.clear()
        self.videos = entries
        self.by_id = {v["id"]: v for v in entries}
        self.details.clear()
        self.sizes.clear()
        self.checked.clear()
        self.marks.clear()
        self._sort_state = (None, False)
        self.preview_id = None
        self.filter_var.set("")
        self._read_archive()
        self._populate()
        self._set_busy(False)
        saved = sum(1 for v in entries if v["id"] in self.downloaded)
        self.chan_title.configure(text=title)
        self.chan_sub.configure(text=f"{len(entries):,} {self.tab_var.get().lower()}"
                                     + (f"  ·  {saved:,} already downloaded" if saved else ""))
        self.title(f"{APP_NAME} — {title}")
        self.status.configure(text=f"Loaded {len(entries):,} videos")
        self._log(f"Loaded {len(entries)} entries from {title}")
        self.settings["channel"] = self.channel_var.get().strip()

    # =========================================================== download
    def download_ticked(self):
        vids = [v["id"] for v in self.videos if v["id"] in self.checked]
        if not vids:
            messagebox.showinfo(APP_NAME, "Tick some videos first (click the boxes on the left).")
            return
        self._start_download(vids)

    def download_all(self):
        vids = [v["id"] for v in self._visible_videos()]
        if not vids:
            messagebox.showinfo(APP_NAME, "Load a channel first.")
            return
        new = [v for v in vids if v not in self.downloaded]
        known = sum(self.sizes.get(v, 0) for v in new)
        msg = f"Download all {len(vids):,} videos in the list?"
        if len(new) != len(vids):
            msg += f"\n\n{len(vids) - len(new):,} are already downloaded and will be skipped."
        if known:
            msg += f"\n\nSize known so far: {human_size(known)} (only some sizes have been worked out)."
        if not new:
            messagebox.showinfo(APP_NAME, "Everything in the list is already downloaded.")
            return
        if messagebox.askyesno(APP_NAME, msg):
            self._start_download(new)

    def _start_download(self, vids):
        if self.busy or not vids:
            return
        out_dir = self.dir_var.get().strip() or DEFAULT_DIR
        os.makedirs(out_dir, exist_ok=True)
        quality = self.quality_var.get()
        if quality.startswith("Audio") and not self.has_ffmpeg:
            if not messagebox.askyesno(APP_NAME, "MP3 conversion needs ffmpeg, which isn't installed.\n"
                                                 "Download the original audio file (m4a/webm) instead?"):
                return
        self.cancel_flag.clear()
        self._set_busy(True, downloading=True)
        for vid in vids:
            iid = self._iid(vid)
            if vid not in self.downloaded:
                self.marks[vid] = "•"
                if self.tree.exists(iid):
                    self.tree.set(iid, "state", "•")
        threading.Thread(target=self._download_worker,
                         args=(vids, out_dir, quality, self.subs_var.get(), self.thumb_var.get()),
                         daemon=True).start()

    def cancel(self):
        self.cancel_flag.set()
        self.status.configure(text="Cancelling…")

    def _download_worker(self, vids, out_dir, quality, subs, thumb):
        total = len(vids)
        ok = failed = 0
        cur = {"i": 0}
        reached = set()

        def hook(d):
            if self.cancel_flag.is_set():
                raise yt_dlp.utils.DownloadCancelled("Cancelled by user")
            i = cur["i"]
            if d["status"] == "downloading":
                done = d.get("downloaded_bytes") or 0
                size = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                pct = done / size * 100 if size else 0
                self.events.put(("progress", ((i - 1) + pct / 100) / total * 100))
                self.events.put(("status", f"Video {i}/{total}  ·  {pct:4.0f}%  ·  "
                                           f"{d.get('_speed_str', '').strip()}  ·  ETA {d.get('_eta_str', '').strip()}"))
            elif d["status"] == "finished":
                self.events.put(("status", f"Video {i}/{total}  ·  finishing…"))

        opts = {
            "outtmpl": os.path.join(out_dir, "%(channel)s", "%(upload_date>%Y-%m-%d)s - %(title)s [%(id)s].%(ext)s"),
            "progress_hooks": [hook], "quiet": True, "no_warnings": True, "noprogress": True,
            "logger": SilentLogger(self.events.put), "windowsfilenames": True, "continuedl": True,
            "download_archive": os.path.join(out_dir, ".downloaded.txt"),
            "format": format_spec(quality, self.has_ffmpeg),
        }
        if quality.startswith("Audio"):
            if self.has_ffmpeg:
                opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                           "preferredquality": "192"}]
        elif self.has_ffmpeg:
            opts["merge_output_format"] = "mp4"
        if subs:
            opts.update({"writesubtitles": True, "writeautomaticsub": True,
                         "subtitleslangs": ["en.*", "en"], "subtitlesformat": "srt/best"})
            if self.has_ffmpeg:
                opts.setdefault("postprocessors", []).append({"key": "FFmpegSubtitlesConvertor", "format": "srt"})
        if thumb:
            opts["writethumbnail"] = True

        with yt_dlp.YoutubeDL(opts) as ydl:
            for i, vid in enumerate(vids, 1):
                if self.cancel_flag.is_set():
                    break
                cur["i"] = i
                reached.add(vid)
                title = (self.by_id.get(vid) or {}).get("title") or vid
                self.events.put(("row_state", vid, "⬇"))
                self.events.put(("status", f"Video {i}/{total}  ·  starting…"))
                self.events.put(("log", f"[{i}/{total}] {title}"))
                try:
                    ydl.download([self._video_url(vid)])
                    ok += 1
                    self.events.put(("row_state", vid, "✓"))
                    self.events.put(("saved", vid))
                except yt_dlp.utils.DownloadCancelled:
                    self.events.put(("row_state", vid, ""))
                    break
                except Exception as exc:
                    failed += 1
                    self.events.put(("row_state", vid, "✗"))
                    self.events.put(("log", f"   failed: {exc}"))

        # clear "queued" dots on anything not reached
        for vid in vids:
            if vid not in reached:
                self.events.put(("row_state", vid, ""))
        verb = "Cancelled" if self.cancel_flag.is_set() else "Finished"
        self.events.put(("done", f"{verb}: {ok} downloaded, {failed} failed."))

    # ========================================================== settings
    def _load_settings(self):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}

    def _on_close(self):
        self.cancel_flag.set()
        self.settings.update({"geometry": self.geometry(), "theme": self.theme,
                              "quality": self.quality_var.get(), "dir": self.dir_var.get(),
                              "subs": self.subs_var.get(), "thumb": self.thumb_var.get()})
        try:
            os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
            with open(SETTINGS_PATH, "w", encoding="utf-8") as fh:
                json.dump(self.settings, fh, indent=2)
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
