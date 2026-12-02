import argparse
import ctypes
from dataclasses import replace
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from downloads import download_background, download_interview, video_url

from media import (
    Clip, DEFAULT_INTERVIEW_SHARE, HIDDEN, INTERVIEW_SHARES, ROOT, RUNTIME, export_batch, interview_duration, parse_time,
    render, timestamp, tool, transcribe, validate_clip,
)
from stories import select_clips


BG = "#101218"
PANEL = "#191D27"
SURFACE = "#252B38"
EDGE = "#343C4E"
TEXT = "#F2F1EE"
MUTED = "#ADB6C8"
YELLOW = "#FFDC55"
OUT = ROOT / "Готовые клипы"
DEMO = ROOT / "demo"
DEMO_EXPORTS = DEMO / "Готовые клипы"
BUILTIN_BACKGROUND = "Встроенная анимация"
VIDEO_TYPES = [("Видео", "*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts"), ("Все файлы", "*.*")]
BG_TYPES = [("Видео и фото", "*.mp4 *.mkv *.mov *.webm *.avi *.jpg *.jpeg *.png *.webp *.bmp"),
            ("Все файлы", "*.*")]
LANGUAGES = {"Авто": None, "Русский": "ru", "Английский": "en"}


class Cancelled(Exception):
    pass


class Editor:
    def __init__(self, window, demo=False):
        self.window = window
        self.window.title("Нарезка интервью")
        icon = ROOT / "assets" / "app.ico"
        if os.name == "nt" and icon.is_file():
            self.window.iconbitmap(default=str(icon))
        height = min(845, self.window.winfo_screenheight() - 85)
        width = min(1120, self.window.winfo_screenwidth() - 60)
        self.window.geometry(f"{width}x{height}")
        self.window.minsize(min(975, width), min(720, height))
        self.busy = False
        self.closing = False
        self.stop_event = threading.Event()
        self.events = Queue()
        self.duration = 0
        self.words = []
        self.clips = {}
        self.checked = set()
        self.last_folder = OUT
        self.player = None
        RUNTIME.mkdir(exist_ok=True)
        self.preview_folder = tempfile.TemporaryDirectory(prefix="preview-", dir=RUNTIME)

        self.source = tk.StringVar()
        self.background = tk.StringVar(value=BUILTIN_BACKGROUND)
        self.source_field = tk.StringVar()
        self.background_field = tk.StringVar(value=BUILTIN_BACKGROUND)
        self.language = tk.StringVar(value="Авто")
        self.count = tk.IntVar(value=8)
        self.fit = tk.BooleanVar(value=False)
        self.captions = tk.BooleanVar(value=True)
        self.interview_share = tk.IntVar(value=DEFAULT_INTERVIEW_SHARE)
        self.title = tk.StringVar()
        self.start = tk.StringVar()
        self.end = tk.StringVar()
        self.status = tk.StringVar(value="Вставь ссылку в нужную строку и нажми Enter или выбери файл.")
        self.interview_info = tk.StringVar(value="Интервью пока не выбрано")
        self.guarded = []
        self.rules = []
        self._style()
        self._build()
        for field in (self.source_field, self.background_field):
            field.trace_add("write", lambda *_: self._refresh_state())
        self._refresh_state()
        if demo:
            self.load_demo()
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        self.window.after(45, self._drain)

    def _style(self):
        self.window.configure(bg=BG)
        style = ttk.Style(self.window)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=BG, foreground=TEXT,
                        fieldbackground=SURFACE, troughcolor=BG, bordercolor=EDGE)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", padding=0)
        style.configure("Panel.TLabel", background=PANEL)
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("PanelMuted.TLabel", foreground=MUTED, background=PANEL)
        style.configure("Hero.TLabel", font=("Segoe UI Semibold", 27), foreground=TEXT)
        style.configure("Section.TLabel", font=("Segoe UI Semibold", 15))
        style.configure("TButton", background=SURFACE, bordercolor=EDGE, lightcolor=SURFACE,
                        darkcolor=SURFACE, padding=(12, 5), relief="flat")
        style.map("TButton", background=[("disabled", PANEL), ("active", "#343E52")],
                  foreground=[("disabled", "#747D8C")])
        style.configure("Accent.TButton", background=YELLOW, foreground="#181407",
                        bordercolor=YELLOW, lightcolor=YELLOW, darkcolor=YELLOW)
        style.map("Accent.TButton", background=[("disabled", SURFACE), ("active", "#F8E297")],
                  foreground=[("disabled", "#747D8C")])
        style.layout("Share.TRadiobutton", style.layout("TButton"))
        style.configure("Share.TRadiobutton", background=SURFACE, foreground=TEXT, bordercolor=EDGE,
                        lightcolor=SURFACE, darkcolor=SURFACE, padding=(10, 5), anchor="center")
        style.map("Share.TRadiobutton", background=[("selected", YELLOW), ("active", "#343E52")],
                  foreground=[("selected", "#181407"), ("disabled", "#747D8C")],
                  bordercolor=[("selected", YELLOW)], lightcolor=[("selected", YELLOW)],
                  darkcolor=[("selected", YELLOW)])
        style.configure("TEntry", padding=(7, 5), insertcolor=TEXT)
        style.configure("TCombobox", padding=(5, 4), arrowcolor=TEXT)
        style.map("TCombobox", fieldbackground=[("readonly", SURFACE)], foreground=[("readonly", TEXT)])
        style.configure("TSpinbox", padding=(4, 4), arrowsize=13, arrowcolor=TEXT)
        style.configure("TCheckbutton", padding=(0, 3), indicatorcolor=SURFACE, indicatormargin=(0, 0, 6, 0))
        style.map("TCheckbutton", indicatorcolor=[("selected", YELLOW)], background=[("active", BG)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, rowheight=32, relief="flat")
        style.map("Treeview", background=[("selected", "#393725")], foreground=[("selected", "#FFF0AF")])
        style.configure("Treeview.Heading", background=SURFACE, foreground=MUTED,
                        relief="flat", font=("Segoe UI Semibold", 10), padding=(7, 7))
        style.map("Treeview.Heading", background=[("active", EDGE)])
        style.configure("Horizontal.TProgressbar", background=YELLOW, lightcolor=YELLOW,
                        darkcolor=YELLOW, troughcolor=SURFACE, thickness=5)

    def _button(self, parent, label, action, *, accent=False, enabled=None):
        widget = ttk.Button(parent, text=label, command=action, style="Accent.TButton" if accent else "TButton")
        if enabled is None:
            self.guarded.append(widget)
        else:
            self.rules.append((widget, enabled))
        return widget

    def _build(self):
        frame = ttk.Frame(self.window, padding=(25, 16, 25, 15))
        frame.pack(fill="both", expand=True)
        heading = ttk.Frame(frame)
        heading.pack(fill="x", pady=(0, 13))
        ttk.Label(heading, text="Нарезка интервью", style="Hero.TLabel").pack(anchor="w")
        ttk.Label(heading, textvariable=self.interview_info, style="Muted.TLabel").pack(anchor="w", pady=(2, 0))

        inputs = ttk.Frame(frame, style="Panel.TFrame", padding=(13, 9))
        inputs.pack(fill="x")
        inputs.columnconfigure(1, weight=1)
        for row, (label, variable, pick_file, file_label) in enumerate((
            ("Интервью", self.source_field, self.pick_source, "Выбрать видео"),
            ("Фон", self.background_field, self.pick_background, "Выбрать фон"),
        )):
            background = row == 1
            pady = (0, 4) if not background else 0
            ttk.Label(inputs, text=label, style="Panel.TLabel", width=10).grid(row=row, column=0, sticky="w")
            entry = ttk.Entry(inputs, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=pady)
            self.guarded.append(entry)
            paste = self._bind_link_entry(entry, variable, background)
            self._button(inputs, "Вставить", paste).grid(row=row, column=2, sticky="ew", pady=pady)
            self._button(inputs, "По ссылке", lambda bg=background: self.pick_link(background=bg)
                        ).grid(row=row, column=3, sticky="ew", padx=(8, 0), pady=pady)
            self._button(inputs, file_label, pick_file).grid(row=row, column=4, sticky="ew", padx=(8, 0), pady=pady)
        self._button(inputs, "Открыть демо", self.load_demo, enabled=lambda: (DEMO / "interview.webm").is_file()
                    ).grid(row=0, column=5, sticky="ew", padx=(8, 0), pady=(0, 4))
        self._button(inputs, "Встроенный", lambda: self._set_background(BUILTIN_BACKGROUND)
                    ).grid(row=1, column=5, sticky="ew", padx=(8, 0))

        options = ttk.Frame(frame)
        options.pack(fill="x", pady=(9, 5))
        self._button(options, "Найти истории", self.analyze, accent=True,
                     enabled=lambda: bool(self.source.get() or self.source_field.get().strip())).pack(side="left")
        ttk.Label(options, text="Язык").pack(side="left", padx=(17, 6))
        language = ttk.Combobox(options, values=list(LANGUAGES), state="readonly", textvariable=self.language, width=9)
        language.pack(side="left")
        language.bind("<<ComboboxSelected>>", self._switch_language)
        self.rules.append((language, lambda: True))
        ttk.Label(options, text="До клипов").pack(side="left", padx=(15, 6))
        count = ttk.Spinbox(options, textvariable=self.count, from_=1, to=30, width=4)
        count.pack(side="left")
        self.guarded.append(count)
        layout = ttk.Frame(frame)
        layout.pack(fill="x", pady=(0, 9))
        ttk.Label(layout, text="Интервью / фон").pack(side="left", padx=(0, 10))
        for share in INTERVIEW_SHARES:
            button = ttk.Radiobutton(layout, text=f"{share}/{100 - share}", variable=self.interview_share,
                                     value=share, style="Share.TRadiobutton")
            button.pack(side="left", padx=(0, 5))
            self.guarded.append(button)
        fit = ttk.Checkbutton(layout, text="Весь кадр интервью", variable=self.fit)
        fit.pack(side="right", padx=(13, 0))
        captions = ttk.Checkbutton(layout, text="Субтитры по словам", variable=self.captions)
        captions.pack(side="right")
        self.guarded.extend((fit, captions))

        work = ttk.Frame(frame)
        work.columnconfigure(0, weight=5)
        work.columnconfigure(1, weight=4)
        work.rowconfigure(1, weight=1)
        ttk.Label(work, text="Фрагменты", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 6))
        ttk.Label(work, text="Выбранный фрагмент", style="Section.TLabel").grid(row=0, column=1, sticky="w", padx=(14, 0))
        left = ttk.Frame(work, style="Panel.TFrame")
        left.grid(row=1, column=0, sticky="nsew")
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.table = ttk.Treeview(left, columns=("use", "title", "kind", "length"),
                                  show="headings", selectmode="browse", height=5)
        for column, label, width, stretch in [
            ("use", "✓", 37, False), ("title", "Название", 235, True),
            ("kind", "Тип", 76, False), ("length", "Длина", 75, False),
        ]:
            self.table.heading(column, text=label, anchor="w" if column == "title" else "center")
            self.table.column(column, width=width, minwidth=width if not stretch else 150,
                              stretch=stretch, anchor="w" if column == "title" else "center")
        self.table.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(left, command=self.table.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.bind("<<TreeviewSelect>>", self._selection_changed)
        self.table.bind("<Button-1>", self._check_click)
        self.table.bind("<space>", lambda event: self._toggle(self._selected()))
        controls = ttk.Frame(left, style="Panel.TFrame", padding=(7, 7))
        controls.grid(row=1, column=0, columnspan=2, sticky="ew")
        self._button(controls, "Добавить вручную", self.add_manual,
                     enabled=lambda: self.duration > 0).pack(side="left")
        self.toggle_button = self._button(controls, "Отметить все", self.toggle_all,
                                          enabled=lambda: bool(self.clips))
        self.toggle_button.pack(side="left", padx=6)
        self._button(controls, "Убрать", self.remove_clip,
                     enabled=lambda: bool(self._selected())).pack(side="right")

        detail = ttk.Frame(work, style="Panel.TFrame", padding=(12, 9, 12, 8))
        detail.grid(row=1, column=1, sticky="nsew", padx=(14, 0))
        detail.columnconfigure((0, 1), weight=1)
        detail.rowconfigure(4, weight=1)
        fields = [("Название", self.title, 0, 0, 3), ("Начало", self.start, 2, 0, 1), ("Конец", self.end, 2, 1, 1)]
        for label, variable, row, column, span in fields:
            ttk.Label(detail, text=label, style="PanelMuted.TLabel").grid(row=row, column=column, sticky="w", pady=(0, 3))
            entry = ttk.Entry(detail, textvariable=variable)
            entry.grid(row=row + 1, column=column, columnspan=span, sticky="ew", pady=(0, 7),
                       padx=(0, 6) if variable == self.start else 0)
            entry.bind("<Return>", lambda event: self.save_changes())
            self.rules.append((entry, lambda: bool(self._selected())))
        self._button(detail, "Сохранить правки", self.save_changes,
                     enabled=lambda: bool(self._selected())).grid(row=3, column=2, sticky="e", padx=(8, 0), pady=(0, 7))
        text_frame = ttk.Frame(detail, style="Panel.TFrame")
        text_frame.grid(row=4, column=0, columnspan=3, sticky="nsew")
        self.transcript = tk.Text(text_frame, wrap="word", width=22, height=3, bd=0, relief="flat", padx=8, pady=7,
                                  font=("Segoe UI", 10), bg=SURFACE, fg=TEXT, state="disabled")
        text_scroll = ttk.Scrollbar(text_frame, command=self.transcript.yview)
        self.transcript.configure(yscrollcommand=text_scroll.set)
        text_scroll.pack(side="right", fill="y")
        self.transcript.pack(side="left", fill="both", expand=True)
        play = ttk.Frame(detail, style="Panel.TFrame")
        play.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self._button(play, "Смотреть отрывок", self.play_source,
                     enabled=lambda: bool(self._selected())).pack(side="left")
        self._button(play, "Превью монтажа · 10 с", self.preview,
                     enabled=lambda: bool(self._selected())).pack(side="right")

        footer = ttk.Frame(frame)
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel", wraplength=560).pack(side="left", fill="x", expand=True)
        self.cancel = ttk.Button(footer, text="Остановить", command=self.stop)
        self.cancel.pack(side="left", padx=6)
        self._button(footer, "Папка клипов", self.open_folder).pack(side="right")
        self._button(footer, "Экспорт отмеченных", self.export, accent=True,
                     enabled=lambda: bool(self.checked)).pack(side="right", padx=8)
        self.bar = ttk.Progressbar(frame, maximum=100, mode="determinate")
        self.bar.pack(side="bottom", fill="x", pady=(8, 0))
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        work.pack(fill="both", expand=True)

    def _refresh_state(self):
        for widget in self.guarded:
            widget.state(["disabled"] if self.busy else ["!disabled"])
        for widget, enabled in self.rules:
            widget.state(["!disabled"] if not self.busy and enabled() else ["disabled"])
        self.table.state(["disabled"] if self.busy else ["!disabled"])
        self.cancel.state(["!disabled"] if self.busy and not self.stop_event.is_set() else ["disabled"])
        self.toggle_button["text"] = ("Снять отметки" if self.clips and len(self.checked) == len(self.clips)
                                      else "Отметить все")

    def _bind_link_entry(self, entry, field, background):
        def paste(event=None):
            if self.busy:
                return "break"
            try:
                text = entry.clipboard_get().strip()
            except tk.TclError:
                text = ""
            if not text:
                self.status.set("Сначала скопируй ссылку в буфер обмена.")
                return "break"
            field.set(text)
            entry.focus_set()
            entry.icursor("end")
            return "break"

        def control_key(event):
            # Windows gives VK_V for the physical V key even when Tk reports Cyrillic.
            if event.keycode == 0x56 or event.keysym.lower() in {"v", "cyrillic_em"}:
                return paste()

        def submit(event):
            self.pick_link(background=background)
            return "break"

        entry.bind("<Control-KeyPress>", control_key)
        entry.bind("<<Paste>>", paste)
        entry.bind("<Return>", submit)
        return paste

    def _pending_link(self, background=False):
        field, loaded = (self.background_field, self.background) if background else (self.source_field, self.source)
        text = field.get().strip()
        return text if text != loaded.get() else ""

    def _selected(self):
        rows = self.table.selection()
        return rows[0] if rows else None

    def _row_values(self, key):
        clip = self.clips[key]
        return ("✓" if key in self.checked else "○", clip.title, clip.kind, timestamp(clip.end - clip.start)[:-4])

    def _set_clips(self, clips):
        self.clips.clear()
        self.checked.clear()
        self.table.delete(*self.table.get_children())
        for clip in clips:
            self._insert(clip)
        first = self.table.get_children()
        if first:
            self.table.selection_set(first[0])
        self._selection_changed()

    def _insert(self, clip):
        key = self.table.insert("", "end")
        self.clips[key] = clip
        self.checked.add(key)
        self.table.item(key, values=self._row_values(key))
        return key

    def _selection_changed(self, event=None):
        clip = self.clips.get(self._selected())
        self.title.set(clip.title if clip else "")
        self.start.set(timestamp(clip.start) if clip else "")
        self.end.set(timestamp(clip.end) if clip else "")
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        if clip:
            speech = " ".join(w.text for w in self.words if w.start < clip.end and w.end > clip.start)
            self.transcript.insert("1.0", "\n\n".join(filter(None, (clip.reason, speech))))
        self.transcript.configure(state="disabled")
        self._refresh_state()

    def _check_click(self, event):
        if self.busy:
            return "break"
        if self.table.identify_column(event.x) == "#1" and self.table.identify_region(event.x, event.y) == "cell":
            self._toggle(self.table.identify_row(event.y))
            return "break"

    def _toggle(self, key):
        if self.busy or key not in self.clips:
            return
        if key in self.checked:
            self.checked.remove(key)
        else:
            self.checked.add(key)
        self.table.item(key, values=self._row_values(key))
        self._refresh_state()

    def toggle_all(self):
        self.checked = set() if len(self.checked) == len(self.clips) else set(self.clips)
        for key in self.clips:
            self.table.item(key, values=self._row_values(key))
        self._refresh_state()

    def _set_source(self, path, *, title="", duration=None):
        try:
            if duration is None:
                duration = interview_duration(path)
        except (ValueError, RuntimeError) as error:
            messagebox.showerror("Интервью", str(error), parent=self.window)
            return False
        self.source.set(str(path))
        self.source_field.set(str(path))
        self.duration = duration
        self.words = []
        self.last_folder = OUT
        self._set_clips([])
        self.interview_info.set(f"{title or path.name}  ·  {timestamp(duration)[:-4]}")
        self.status.set("Интервью загружено. Можно искать истории.")
        return True

    def pick_source(self):
        path = filedialog.askopenfilename(parent=self.window, title="Выбрать интервью", filetypes=VIDEO_TYPES)
        if path:
            self._set_source(Path(path))

    def pick_link(self, *, background=False, after=None):
        if self.busy:
            return
        link = self._pending_link(background)
        if not link:
            self.status.set("Вставь новую ссылку в строку «Фон»." if background else
                            "Вставь новую ссылку в строку «Интервью».")
            return
        try:
            url = video_url(link)
        except ValueError as error:
            messagebox.showerror("Ссылка", str(error), parent=self.window)
            return

        def done(downloaded):
            if background:
                self._set_background(downloaded.path)
                self.status.set("Фон загружен.")
                if after:
                    after()
            elif self._set_source(downloaded.path, title=downloaded.title, duration=downloaded.duration):
                self.analyze()

        download = download_background if background else download_interview
        self._run(lambda: download(url, self._report, self._check_stop), done)

    def pick_background(self):
        path = filedialog.askopenfilename(parent=self.window, title="Выбрать фон", filetypes=BG_TYPES)
        if path:
            self._set_background(path)

    def _set_background(self, path):
        self.background.set(str(path))
        self.background_field.set(str(path))

    def load_demo(self):
        if self._set_source(DEMO / "interview.webm"):
            self._set_background(DEMO / "background.webm" if (DEMO / "background.webm").is_file() else BUILTIN_BACKGROUND)
            self.language.set("Русский")
            if DEMO_EXPORTS.is_dir():
                self.last_folder = DEMO_EXPORTS

    def _switch_language(self, event):
        self.words = []
        self._selection_changed()

    def add_manual(self):
        clip = Clip(0, min(self.duration, 60), "Новый фрагмент")
        key = self._insert(clip)
        self.table.selection_set(key)
        self.table.see(key)
        self._selection_changed()

    def remove_clip(self):
        key = self._selected()
        if key:
            self.table.delete(key)
            self.checked.discard(key)
            del self.clips[key]
            self._selection_changed()

    def save_changes(self):
        key = self._selected()
        if key is None:
            return True
        try:
            start, end = parse_time(self.start.get()), parse_time(self.end.get())
            clip = replace(self.clips[key], start=start, end=min(end, self.duration) if end <= self.duration + 0.0005 else end,
                           title=self.title.get().strip() or "Фрагмент интервью")
            validate_clip(clip, self.duration)
        except ValueError as error:
            messagebox.showerror("Таймкоды", str(error), parent=self.window)
            return False
        self.clips[key] = clip
        self.table.item(key, values=self._row_values(key))
        self._selection_changed()
        return True

    def _report(self, text, amount):
        self.events.put(("progress", (text, amount)))

    def _check_stop(self):
        if self.stop_event.is_set():
            raise Cancelled()

    def _run(self, task, done):
        self.stop_event.clear()
        self.busy = True
        self.status.set("Подготовка…")
        self.bar["value"] = 0
        self._refresh_state()

        def worker():
            try:
                self.events.put(("done", (done, task())))
            except Cancelled:
                self.events.put(("stopped", None))
            except Exception as error:
                self.events.put(("error", str(error)))

        threading.Thread(target=worker, daemon=True).start()

    def _drain(self):
        try:
            while True:
                event, value = self.events.get_nowait()
                if event == "progress":
                    if not self.stop_event.is_set():
                        self.status.set(value[0])
                        self.bar["value"] = value[1]
                else:
                    self.busy = False
                    if self.closing:
                        self._close()
                        return
                    self._refresh_state()
                    if event == "done" and not self.stop_event.is_set():
                        callback, result = value
                        self.bar["value"] = 100
                        callback(result)
                    elif event == "stopped" or self.stop_event.is_set():
                        self.status.set("Остановлено.")
                        self.bar["value"] = 0
                    else:
                        self.status.set("Операция завершилась с ошибкой.")
                        messagebox.showerror("Ошибка", value, parent=self.window)
        except Empty:
            pass
        self.window.after(45, self._drain)

    def stop(self):
        self.stop_event.set()
        self.status.set("Останавливаю текущую операцию…")
        self._refresh_state()

    def _context(self):
        background = self.background.get()
        return (
            Path(self.source.get()), Path(background) if background != BUILTIN_BACKGROUND else None,
            self.duration, LANGUAGES[self.language.get()], self.words, self.fit.get(), self.captions.get(),
        )

    def analyze(self):
        if self.busy:
            return
        try:
            count = self.count.get()
            if not 1 <= count <= 30:
                raise ValueError()
        except (ValueError, tk.TclError):
            messagebox.showerror("Количество клипов", "Укажи число от 1 до 30.", parent=self.window)
            return
        if self._pending_link(background=True):
            self.pick_link(background=True, after=self.analyze)
            return
        if self._pending_link():
            self.pick_link()
            return
        source, _, duration, language, words, _, _ = self._context()

        def task():
            recognized = words or transcribe(source, duration, language, self._report, self._check_stop)
            clips = select_clips(recognized, duration, count, self._report, self._check_stop)
            return recognized, clips

        def done(result):
            self.words, clips = result
            self._set_clips(clips)
            self.status.set(f"Фрагментов найдено: {len(clips)}. Уточни границы перед экспортом." if clips else
                            "Подходящих фрагментов нет. Можно добавить отрывок вручную.")

        self._run(task, done)

    def _start_player(self, path, *options):
        try:
            self._stop_player()
            self.player = subprocess.Popen(
                [tool("ffplay"), "-loglevel", "error", "-autoexit", "-window_title", "Просмотр клипа",
                 *options, str(path)], creationflags=HIDDEN,
            )
        except (OSError, RuntimeError) as error:
            messagebox.showerror("Просмотр", str(error), parent=self.window)

    def _stop_player(self):
        if self.player and self.player.poll() is None:
            self.player.terminate()
            self.player.wait()

    def play_source(self):
        if self._pending_link():
            self.status.set("Сначала загрузи новое интервью.")
            return
        if not self.save_changes():
            return
        clip = self.clips[self._selected()]
        self._start_player(self.source.get(), "-ss", str(clip.start), "-t", str(clip.end - clip.start), "-x", "960")

    def _ready_to_render(self, resume):
        if self._pending_link():
            self.status.set("Сначала загрузи новое интервью.")
            return False
        if self._pending_link(background=True):
            self.pick_link(background=True, after=resume)
            return False
        return self.save_changes()

    def preview(self):
        if not self._ready_to_render(self.preview):
            return
        clip = self.clips[self._selected()]
        source, background, duration, language, words, fit, captions = self._context()
        interview_share = self.interview_share.get()

        def task():
            recognized = words or (transcribe(source, duration, language, self._report, self._check_stop) if captions else [])
            sample = replace(clip, end=min(clip.end, clip.start + 10))
            output = Path(self.preview_folder.name) / "preview.mp4"
            render(source, background, output, sample, recognized, fit=fit, captions=captions, width=540,
                   interview_share=interview_share,
                   progress=lambda percent: self._report("Собираю превью монтажа", 62 + 0.38 * percent),
                   cancelled=self._check_stop)
            return output, recognized

        def done(result):
            output, self.words = result
            self._selection_changed()
            self.status.set("Превью готово.")
            self._start_player(output, "-x", "380")

        self._stop_player()
        self._run(task, done)

    def export(self):
        if not self._ready_to_render(self.export):
            return
        self.last_folder.mkdir(parents=True, exist_ok=True)
        directory = filedialog.askdirectory(parent=self.window, title="Куда сохранить клипы", initialdir=self.last_folder)
        if not directory:
            return
        folder = Path(directory)
        source, background, duration, language, words, fit, captions = self._context()
        interview_share = self.interview_share.get()
        clips = [self.clips[key] for key in self.table.get_children() if key in self.checked]
        self.last_folder = folder

        def task():
            recognized = words or (transcribe(source, duration, language, self._report, self._check_stop) if captions else [])
            base = 62 if not words and captions else 0
            exports = list(export_batch(
                source, background, folder, clips, recognized, fit, captions,
                lambda text, amount: self._report(text, base + (100 - base) * amount / 100), self._check_stop,
                interview_share=interview_share,
            ))
            return exports, recognized

        def done(result):
            exports, self.words = result
            self._selection_changed()
            self.status.set(f"Сохранено MP4: {len(exports)}. Открой папку клипов.")

        self._run(task, done)

    def open_folder(self):
        self.last_folder.mkdir(parents=True, exist_ok=True)
        os.startfile(self.last_folder)

    def _close(self):
        if self.busy:
            self.closing = True
            self.stop()
            return
        self._stop_player()
        self.preview_folder.cleanup()
        self.window.destroy()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Нарезка интервью")
    parser.add_argument("--demo", action="store_true", help="Открыть демонстрационное интервью.")
    args = parser.parse_args()
    if os.name == "nt":
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    window = tk.Tk()
    Editor(window, args.demo)
    window.mainloop()
