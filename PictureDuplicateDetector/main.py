"""Picture Duplicate Detector - native desktop app (Tkinter)."""
from __future__ import annotations

import csv
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

import scanner

APP_TITLE = "Picture Duplicate Detector"
GROUPS_PER_PAGE = 30

BG = "#0f1117"
CARD = "#1a1d27"
CARD2 = "#222637"
BORDER = "#2c3145"
TEXT = "#e6e8ef"
MUTED = "#8b90a5"
ACCENT = "#6c8cff"
KEEP = "#3dd68c"
DANGER = "#ff5c6a"

HASH_CHOICES = {
    "Perceptual (pHash)": "phash",
    "Difference (dHash)": "dhash",
    "Average (aHash)": "ahash",
}


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def settings_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "PictureDuplicateDetector", "settings.json")


def no_recycle_bin(path: str) -> bool:
    """True for USB sticks / network locations, which have no Recycle Bin (Windows only)."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if drive.startswith("\\\\"):
            return True  # network share
        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") in (2, 4)  # removable, network
    except Exception:  # noqa: BLE001
        return False


class Tooltip:
    def __init__(self, widget: tk.Widget, text: str):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _e) -> None:
        if self.tip:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, bg=CARD, fg=TEXT, bd=1, relief="solid", padx=8, pady=5,
                 justify="left", wraplength=340).pack()

    def _hide(self, _e) -> None:
        if self.tip:
            self.tip.destroy()
            self.tip = None


class Card:
    """One image tile inside a duplicate group."""

    def __init__(self, app: "App", parent: tk.Widget, im: dict):
        self.im = im
        S = app.S
        self.frame = tk.Frame(parent, bg=CARD2, highlightthickness=2, highlightbackground=CARD2)
        top = tk.Frame(self.frame, bg=CARD2)
        top.pack(fill="x")
        self.var = tk.BooleanVar(value=im["path"] in app.selected)
        tk.Checkbutton(top, variable=self.var, bg=CARD2, activebackground=CARD2, fg=TEXT,
                       activeforeground=TEXT, selectcolor=BG, highlightthickness=0, bd=0,
                       text=" Delete", font=app.font_small,
                       command=lambda: app.toggle(im["path"], self.var.get())
                       ).pack(side="left", padx=4, pady=2)
        self.badge = tk.Label(top, text="✓ Keep", bg=KEEP, fg="#06210f", font=app.font_bold_small, padx=6)

        box = tk.Frame(self.frame, bg="#0b0d14", width=S(200), height=S(170))
        box.pack(padx=4)
        box.pack_propagate(False)
        self.thumb = tk.Label(box, bg="#0b0d14", fg=MUTED, text="Loading…", cursor="hand2")
        self.thumb.pack(expand=True)
        self.thumb.bind("<Button-1>", lambda e: app.open_preview(im))

        meta = tk.Frame(self.frame, bg=CARD2)
        meta.pack(fill="x", padx=8, pady=(6, 8))
        tk.Label(meta, text=self._clip(im["filename"], 28), bg=CARD2, fg=TEXT, anchor="w",
                 font=app.font_bold).pack(fill="x")
        path_lbl = tk.Label(meta, text=self._clip(im["path"], 34, left=True), bg=CARD2, fg=MUTED,
                            anchor="w", font=app.font_small)
        path_lbl.pack(fill="x")
        Tooltip(path_lbl, im["path"])
        row = tk.Frame(meta, bg=CARD2)
        row.pack(fill="x")
        tk.Label(row, text=f"{im['width']} × {im['height']}", bg=CARD2, fg=MUTED,
                 font=app.font_small).pack(side="left")
        tk.Label(row, text=im["size_human"], bg=CARD2, fg=MUTED, font=app.font_small).pack(side="right")
        tk.Label(meta, text=im["modified"], bg=CARD2, fg=MUTED, anchor="w", font=app.font_small).pack(fill="x")
        self.photo = None

    @staticmethod
    def _clip(text: str, n: int, left: bool = False) -> str:
        if len(text) <= n:
            return text
        return "…" + text[-(n - 1):] if left else text[: n - 1] + "…"

    def set_image(self, photo) -> None:
        self.photo = photo
        if photo is None:
            self.thumb.config(image="", text="Can't preview")
        else:
            self.thumb.config(image=photo, text="")

    def set_state(self, selected: bool, keep: bool) -> None:
        self.var.set(selected)
        self.frame.config(highlightbackground=DANGER if selected else (KEEP if keep else CARD2))
        if keep:
            self.badge.pack(side="right", padx=6)
        else:
            self.badge.pack_forget()


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.configure(bg=BG)
        self.scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self.geometry(f"{self.S(1150)}x{self.S(820)}")
        self.minsize(self.S(850), self.S(600))

        base = "Segoe UI"
        self.font = (base, 10)
        self.font_bold = (base, 10, "bold")
        self.font_small = (base, 9)
        self.font_bold_small = (base, 9, "bold")
        self.font_title = (base, 18, "bold")

        self.groups: list[list[dict]] = []
        self.selected: set[str] = set()
        self.cards: dict[str, Card] = {}
        self.group_frames: list[tk.Frame] = []
        self.thumb_cache: dict[str, object] = {}
        self.thumb_pending: set[str] = set()
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.q: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.scanning = False
        self.scanned_once = False
        self.shown = GROUPS_PER_PAGE
        self._cols = 0
        self._last_progress = 0.0
        self._preview_photo = None

        self._style()
        self._build()
        self._load_settings()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(40, self._poll)

    def S(self, n: float) -> int:
        return int(n * self.scale)

    # ------------------------------------------------------------ settings
    def _load_settings(self) -> None:
        try:
            with open(settings_path(), "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
            self.folder.set(str(cfg.get("folder", "")))
            self.sim_scale.set(max(0, min(int(cfg.get("similarity", 10)), 30)))
            if cfg.get("hash") in HASH_CHOICES:
                self.hash_var.set(cfg["hash"])
            self.recursive.set(bool(cfg.get("recursive", True)))
            self.rotations.set(bool(cfg.get("rotations", False)))
        except Exception:  # noqa: BLE001  (first run or unreadable file)
            pass

    def _save_settings(self) -> None:
        try:
            path = settings_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"folder": self.folder.get(), "similarity": self.sim.get(),
                           "hash": self.hash_var.get(), "recursive": self.recursive.get(),
                           "rotations": self.rotations.get()}, fh)
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self) -> None:
        self._save_settings()
        self.cancel_event.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    # ------------------------------------------------------------------ UI
    def _style(self) -> None:
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("TCombobox", fieldbackground=BG, background=CARD2, foreground=TEXT,
                     arrowcolor=TEXT, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                     selectbackground=BG, selectforeground=TEXT)
        st.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("readonly", TEXT)],
               selectbackground=[("readonly", BG)], selectforeground=[("readonly", TEXT)])
        st.configure("Pdd.Horizontal.TProgressbar", troughcolor=BG, background=ACCENT,
                     bordercolor=BORDER, lightcolor=ACCENT, darkcolor=ACCENT)
        st.configure("Pdd.Horizontal.TScale", background=ACCENT, troughcolor=BORDER,
                     bordercolor=CARD, lightcolor=ACCENT, darkcolor=ACCENT)
        st.configure("Vertical.TScrollbar", background=CARD2, troughcolor=BG, bordercolor=BG,
                     arrowcolor=TEXT)
        self.option_add("*TCombobox*Listbox.background", CARD2)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)

    def _button(self, parent, text, command, kind="normal"):
        colors = {"normal": (CARD2, TEXT), "primary": (ACCENT, "#0b0e18"), "danger": (DANGER, "#1a0508")}
        bg, fg = colors[kind]
        b = tk.Button(parent, text=text, command=command, bg=bg, fg=fg, activebackground=bg,
                      activeforeground=fg, relief="flat", bd=0, padx=14, pady=6, cursor="hand2",
                      font=self.font_bold if kind != "normal" else self.font,
                      disabledforeground=MUTED, highlightthickness=0)
        b._kind = kind  # type: ignore[attr-defined]
        return b

    def _check(self, parent, text, var, bg=CARD):
        return tk.Checkbutton(parent, text=text, variable=var, bg=bg, fg=TEXT, selectcolor=BG,
                              activebackground=bg, activeforeground=TEXT, highlightthickness=0,
                              font=self.font)

    def _build(self) -> None:
        pad = self.S(20)
        title_row = tk.Frame(self, bg=BG)
        title_row.pack(fill="x", padx=pad, pady=(14, 8))
        tk.Label(title_row, text=APP_TITLE, bg=BG, fg=TEXT, font=self.font_title).pack(side="left")
        self._button(title_row, "? How it works", self.show_help).pack(side="right")

        # Controls
        ctl = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        ctl.pack(fill="x", padx=pad, pady=(0, 10))
        r1 = tk.Frame(ctl, bg=CARD)
        r1.pack(fill="x", padx=12, pady=(12, 6))
        self.folder = tk.StringVar()
        self.entry = tk.Entry(r1, textvariable=self.folder, bg=BG, fg=TEXT, insertbackground=TEXT,
                              relief="flat", font=self.font, highlightthickness=1,
                              highlightbackground=BORDER, highlightcolor=ACCENT)
        self.entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        self.entry.bind("<Return>", lambda e: self.start_scan())
        Tooltip(self.entry, "The folder to scan. To scan several folders, separate them with a semicolon (;) "
                            "or use '+ Add folder'.")
        self.browse_btn = self._button(r1, "Browse", self.browse)
        self.browse_btn.pack(side="left", padx=(0, 8))
        self.add_btn = self._button(r1, "+ Add folder", lambda: self.browse(add=True))
        self.add_btn.pack(side="left", padx=(0, 8))
        self.scan_btn = self._button(r1, "Scan", self.start_scan, "primary")
        self.scan_btn.pack(side="left")

        r2 = tk.Frame(ctl, bg=CARD)
        r2.pack(fill="x", padx=12, pady=(4, 4))
        sim_lbl = tk.Label(r2, text="Similarity ⓘ", bg=CARD, fg=MUTED, font=self.font)
        sim_lbl.pack(side="left")
        Tooltip(sim_lbl, "How alike two pictures must look to be grouped.\n0 = only near-identical copies.\n"
                         "10 = also resized or lightly edited copies (recommended).\n20-30 = loose; may group "
                         "different pictures.")
        self.sim = tk.IntVar(value=10)
        self.sim_scale = ttk.Scale(r2, from_=0, to=30, orient="horizontal", length=self.S(180),
                                   style="Pdd.Horizontal.TScale",
                                   command=lambda v: self.sim.set(int(round(float(v)))))
        self.sim_scale.set(10)
        self.sim_scale.pack(side="left", padx=8)
        tk.Label(r2, textvariable=self.sim, bg=CARD, fg=TEXT, font=self.font_bold, width=3).pack(side="left")
        hash_lbl = tk.Label(r2, text="Hash ⓘ", bg=CARD, fg=MUTED, font=self.font)
        hash_lbl.pack(side="left", padx=(16, 6))
        Tooltip(hash_lbl, "The method used to compare pictures. Perceptual (pHash) is the best all-round "
                          "choice. Click 'How it works' for details.")
        self.hash_var = tk.StringVar(value="Perceptual (pHash)")
        ttk.Combobox(r2, textvariable=self.hash_var, values=list(HASH_CHOICES), state="readonly",
                     width=20).pack(side="left")
        self.recursive = tk.BooleanVar(value=True)
        self._check(r2, " Include subfolders", self.recursive).pack(side="left", padx=16)

        r3 = tk.Frame(ctl, bg=CARD)
        r3.pack(fill="x", padx=12, pady=(0, 12))
        self.rotations = tk.BooleanVar(value=False)
        self._check(r3, " Also match rotated / mirrored copies (slower)", self.rotations).pack(side="left")
        heic = "on" if scanner.HEIF_SUPPORTED else "off (add-on missing)"
        tk.Label(r3, text=f"iPhone HEIC photos: {heic}", bg=CARD, fg=MUTED, font=self.font_small).pack(
            side="right")

        # Progress (hidden until scanning)
        self.prog_frame = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        top = tk.Frame(self.prog_frame, bg=CARD)
        top.pack(fill="x", padx=12, pady=(12, 4))
        self.cancel_btn = self._button(top, "Cancel", self.cancel_scan)
        self.cancel_btn.pack(side="right", padx=(10, 0))
        self.bar = ttk.Progressbar(top, style="Pdd.Horizontal.TProgressbar", maximum=100)
        self.bar.pack(side="left", fill="x", expand=True)
        meta = tk.Frame(self.prog_frame, bg=CARD)
        meta.pack(fill="x", padx=12)
        self.prog_count = tk.Label(meta, text="0 / 0", bg=CARD, fg=MUTED, font=self.font)
        self.prog_count.pack(side="left")
        self.prog_pct = tk.Label(meta, text="0%", bg=CARD, fg=MUTED, font=self.font)
        self.prog_pct.pack(side="right")
        self.prog_file = tk.Label(self.prog_frame, text="", bg=CARD, fg=MUTED, anchor="w", font=self.font_small)
        self.prog_file.pack(fill="x", padx=12, pady=(0, 10))

        # Results bar (hidden until results): two rows so it fits narrow windows
        self.res_bar = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        row_a = tk.Frame(self.res_bar, bg=CARD)
        row_a.pack(fill="x", padx=12, pady=(8, 2))
        self.summary = tk.Label(row_a, text="", bg=CARD, fg=TEXT, font=self.font_bold)
        self.summary.pack(side="left")
        self._button(row_a, "Export list (CSV)", self.export_list).pack(side="right")
        row_b = tk.Frame(self.res_bar, bg=CARD)
        row_b.pack(fill="x", padx=12, pady=(2, 8))
        self.del_btn = self._button(row_b, "Delete Selected (0)", self.confirm_delete, "danger")
        self.del_btn.pack(side="right")
        for label, cmd in (("Select Smaller", self.select_smaller), ("Select Lower Res", self.select_lower_res),
                           ("Select Newer", self.select_newer), ("Clear Selection", self.clear_selection)):
            self._button(row_b, label, cmd).pack(side="left", padx=(0, 8))

        # Status bar
        sb = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        sb.pack(side="bottom", fill="x")
        self.status_l = tk.Label(sb, text="Ready", bg=CARD, fg=MUTED, font=self.font_small)
        self.status_l.pack(side="left", padx=12, pady=4)
        self.status_r = tk.Label(sb, text="", bg=CARD, fg=MUTED, font=self.font_small)
        self.status_r.pack(side="right", padx=12)

        # Scrollable results area
        self.area = tk.Frame(self, bg=BG)
        self.area.pack(fill="both", expand=True, padx=pad, pady=(10, 0))
        self.canvas = tk.Canvas(self.area, bg=BG, highlightthickness=0)
        sbar = ttk.Scrollbar(self.area, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sbar.set)
        sbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

        self.toasts = tk.Frame(self, bg=BG)

    # ---------------------------------------------------------------- help
    HELP = [
        ("What this app does", None),
        ("It looks through your folders and groups pictures that are the same or look alike, so you can delete "
         "the extra copies. Nothing is deleted until you tick pictures and press Delete Selected.", "p"),
        ("Similarity (0 - 30)", None),
        ("How alike two pictures must look to be put in the same group. Lower = stricter.", "p"),
        ("0 - 3:  only exact or almost exact copies.\n"
         "5 - 10:  the same photo that was resized, re-saved or lightly edited (start here; 10 is the default).\n"
         "15 - 30:  loose matching. Finds more, but may group different pictures that just look similar.", "b"),
        ("Tip: if unrelated pictures show up together, lower it. If copies are missing, raise it.", "p"),
        ("Hash (the comparison method)", None),
        ("A hash is a short \"fingerprint\" of how a picture looks. Pictures with similar fingerprints look alike, "
         "even if the file size or format is different.", "p"),
        ("Perceptual (pHash):  best all-round choice. Handles resizing, compression and small edits well.\n"
         "Difference (dHash):  compares brightness changes across the picture. Fast and good for resized copies, "
         "but a bit more affected by edits.\n"
         "Average (aHash):  simplest and fastest, but the least accurate. May give more wrong matches.", "b"),
        ("Other options", None),
        ("Include subfolders:  also scans the folders inside the folder you picked.\n"
         "Add folder:  scan several folders at once (the paths are separated by a semicolon).\n"
         "Match rotated / mirrored copies:  also finds copies that were turned sideways or flipped. Slower and "
         "can cause a few extra wrong matches, so leave it off unless you need it. (Photos taken with a phone held "
         "sideways are already handled automatically.)\n"
         "Cancel:  stops a running scan.\n"
         "Your settings are remembered for next time.", "b"),
        ("Reading the results", None),
        ("Group:  a set of pictures that look alike. Large scans show 30 groups at a time; use the button at the "
         "bottom to show more.\n"
         "Exact Match:  the files are byte-for-byte identical.\n"
         "Similar:  they look alike but the files differ (size, resolution or edits). Check these by eye.\n"
         "Keep:  the green badge marks the picture left unticked. Pictures are listed best first: most pixels, then "
         "biggest file, then oldest.\n"
         "Select Smaller:  ticks every picture with a smaller file than the biggest one in its group.\n"
         "Select Lower Res:  ticks every picture with fewer pixels than the sharpest one in its group.\n"
         "Select Newer:  ticks every picture except the oldest one in its group.\n"
         "Export list:  saves all the groups to a spreadsheet (CSV) file.", "b"),
        ("Deleting safely", None),
        ("By default deleted pictures go to the Recycle Bin, where you can restore them. USB sticks and network "
         "drives have no Recycle Bin; the app warns you before deleting there. Unticking the Recycle Bin option "
         "deletes permanently.", "p"),
        ("Not supported", None),
        ("Videos, RAW camera files and PDFs are not scanned. Heavily cropped copies are not matched. Animated GIFs "
         "are compared by their first frame.", "p"),
    ]

    def show_help(self) -> None:
        top = tk.Toplevel(self, bg=CARD)
        top.title("How it works")
        top.transient(self)
        top.geometry(f"{self.S(640)}x{self.S(600)}")
        text = tk.Text(top, wrap="word", bg=CARD, fg=TEXT, relief="flat", padx=20, pady=16,
                       font=self.font, highlightthickness=0, spacing3=6, cursor="arrow")
        sb = ttk.Scrollbar(top, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.tag_configure("h", font=(self.font[0], 12, "bold"), foreground=ACCENT, spacing1=10)
        text.tag_configure("p", font=self.font)
        text.tag_configure("b", font=self.font, lmargin1=14, lmargin2=14, foreground="#c9cde0")
        for content, kind in self.HELP:
            text.insert("end", content + "\n", "h" if kind is None else kind)
        text.configure(state="disabled")
        top.bind("<Escape>", lambda e: top.destroy())
        top.focus_force()

    # --------------------------------------------------------- misc helpers
    def _bind_wheel(self, _e) -> None:
        self.bind_all("<MouseWheel>", self._wheel)
        self.bind_all("<Button-4>", lambda e: self.canvas.yview_scroll(-3, "units"))
        self.bind_all("<Button-5>", lambda e: self.canvas.yview_scroll(3, "units"))

    def _unbind_wheel(self, _e) -> None:
        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.unbind_all(ev)

    def _wheel(self, e) -> None:
        self.canvas.yview_scroll(-3 if e.delta > 0 else 3, "units")

    def toast(self, msg: str, kind: str = "info") -> None:
        color = {"success": KEEP, "error": DANGER}.get(kind, ACCENT)
        t = tk.Frame(self.toasts, bg=CARD2, highlightthickness=1, highlightbackground=BORDER)
        tk.Frame(t, bg=color, width=4).pack(side="left", fill="y")
        tk.Label(t, text=msg, bg=CARD2, fg=TEXT, font=self.font, wraplength=self.S(320), justify="left",
                 padx=10, pady=8).pack(side="left")
        t.pack(anchor="e", pady=3)
        self.toasts.place(relx=1.0, rely=1.0, x=-16, y=-44, anchor="se")
        self.toasts.lift()
        self.after(8000 if kind == "error" else 4500, lambda: self._drop_toast(t))

    def _drop_toast(self, t: tk.Frame) -> None:
        t.destroy()
        if not self.toasts.winfo_children():
            self.toasts.place_forget()

    def set_status(self, left: str, right: str = "") -> None:
        self.status_l.config(text=left)
        self.status_r.config(text=right)

    def _set_btn(self, btn: tk.Button, enabled: bool) -> None:
        kind = btn._kind  # type: ignore[attr-defined]
        base = {"normal": CARD2, "primary": ACCENT, "danger": DANGER}[kind]
        btn.config(state="normal" if enabled else "disabled",
                   bg=base if enabled else CARD2, cursor="hand2" if enabled else "arrow")

    # ------------------------------------------------------------- scanning
    def browse(self, add: bool = False) -> None:
        current = self.folder.get().strip()
        first = current.split(";")[-1].strip().strip('"') if current else ""
        chosen = filedialog.askdirectory(initialdir=first if os.path.isdir(first) else None,
                                         title="Choose a folder to scan")
        if not chosen:
            return
        chosen = os.path.normpath(chosen)
        if add and current:
            self.folder.set(current.rstrip("; ") + " ; " + chosen)
        else:
            self.folder.set(chosen)

    def _parse_folders(self) -> list[str]:
        parts = [p.strip().strip('"') for p in self.folder.get().split(";")]
        return [os.path.abspath(os.path.expanduser(p)) for p in parts if p]

    def start_scan(self) -> None:
        if self.scanning:
            return
        folders = self._parse_folders()
        if not folders:
            self.toast("Choose a folder to scan first.", "error")
            return
        missing = [f for f in folders if not os.path.isdir(f)]
        if missing:
            self.toast(f"This folder doesn't exist: {missing[0]}", "error")
            return
        self._save_settings()
        self.scanned_once = True
        self.groups, self.selected = [], set()
        self.shown = GROUPS_PER_PAGE
        self.scanning = True
        self.cancel_event = threading.Event()
        self.render()
        self.scan_btn.config(text="Scanning…")
        for b in (self.scan_btn, self.browse_btn, self.add_btn):
            self._set_btn(b, False)
        self._set_btn(self.cancel_btn, True)
        self.prog_frame.pack(fill="x", padx=self.S(20), pady=(0, 6), before=self.area)
        self.update_progress(0, 0, "")
        args = (folders, self.sim.get(), HASH_CHOICES[self.hash_var.get()], self.recursive.get(),
                self.rotations.get(), self.cancel_event)
        threading.Thread(target=self._scan_worker, args=args, daemon=True).start()

    def cancel_scan(self) -> None:
        if self.scanning:
            self.cancel_event.set()
            self._set_btn(self.cancel_btn, False)
            self.set_status("Cancelling…")

    def _scan_worker(self, folders, threshold, hash_type, recursive, rotations, cancel) -> None:
        def cb(total: int, scanned: int, current: str) -> None:
            now = time.time()
            if scanned >= total or now - self._last_progress > 0.05:
                self._last_progress = now
                self.q.put(("progress", total, scanned, current))

        try:
            images, skipped = scanner.scan_folder(folders, recursive, cb, hash_type=hash_type,
                                                  rotations=rotations, cancel=cancel)
            self.q.put(("progress", len(images), len(images), "Comparing images…"))
            groups = scanner.find_duplicates(images, threshold, hash_type, rotations, cancel)
            self.q.put(("done", groups, len(skipped), len(images)))
        except scanner.ScanCancelled:
            self.q.put(("cancelled",))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("error", str(exc) or exc.__class__.__name__))

    def update_progress(self, total: int, scanned: int, current: str) -> None:
        pct = int(scanned * 100 / total) if total else 0
        self.bar["value"] = pct
        self.prog_count.config(text=f"{scanned} / {total}")
        self.prog_pct.config(text=f"{pct}%")
        self.prog_file.config(text=current)
        self.set_status(f"Scanning… {scanned} of {total}", f"{pct}%")

    def _finish_scan(self) -> None:
        self.scanning = False
        self.scan_btn.config(text="Scan")
        for b in (self.scan_btn, self.browse_btn, self.add_btn):
            self._set_btn(b, True)
        self.prog_frame.pack_forget()

    def _poll(self) -> None:
        for _ in range(40):
            try:
                msg = self.q.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if kind == "progress":
                if self.scanning and not self.cancel_event.is_set():
                    self.update_progress(msg[1], msg[2], msg[3])
            elif kind == "done":
                self._finish_scan()
                self.groups = msg[1]
                self.selected.clear()
                self.render()
                skipped, total = msg[2], msg[3]
                if self.groups:
                    n = sum(len(g) for g in self.groups)
                    self.toast(f"Found {plural(len(self.groups), 'duplicate group')} ({plural(n, 'image')}).", "success")
                else:
                    self.toast(f"No duplicates found in {plural(total, 'picture')}.", "success")
                if skipped:
                    self.toast(f"{plural(skipped, 'file')} couldn't be read and "
                               f"{'was' if skipped == 1 else 'were'} skipped.", "error")
            elif kind == "cancelled":
                self._finish_scan()
                self.render()
                self.set_status("Scan cancelled")
                self.toast("Scan cancelled.")
            elif kind == "error":
                self._finish_scan()
                self.render()
                self.toast(f"Scan failed: {msg[1]}", "error")
            elif kind == "thumb":
                self._apply_thumb(msg[1], msg[2])
        self.after(30, self._poll)

    # ------------------------------------------------------------ rendering
    def _on_canvas_resize(self, e) -> None:
        self.canvas.itemconfigure(self.win, width=e.width)
        if self.group_frames and self._calc_cols() != self._cols:
            self._layout_all()

    def _calc_cols(self) -> int:
        return max(1, (self.canvas.winfo_width() - self.S(24)) // (self.S(210) + 16))

    def _layout_all(self) -> None:
        self._cols = self._calc_cols()
        for g in self.groups[: self.shown]:
            for idx, im in enumerate(g):
                card = self.cards.get(im["path"])
                if card:
                    card.frame.grid(row=idx // self._cols, column=idx % self._cols,
                                    padx=8, pady=8, sticky="n")

    def show_more(self) -> None:
        self.shown += GROUPS_PER_PAGE
        self.render()

    def render(self) -> None:
        self.update_idletasks()
        old_h = max(1, self.inner.winfo_height())
        y_px = self.canvas.yview()[0] * old_h
        for w in self.inner.winfo_children():
            w.destroy()
        self.cards.clear()
        self.group_frames.clear()
        has = bool(self.groups)
        if has:
            self.res_bar.pack(fill="x", padx=self.S(20), pady=(0, 6), before=self.area)
        else:
            self.res_bar.pack_forget()

        if not has:
            text = ""
            if self.scanned_once and not self.scanning:
                text = "No duplicate pictures found. Try raising Similarity to match edited or resized copies."
            tk.Label(self.inner, bg=BG, fg=MUTED, font=self.font, pady=40, text=text).pack(fill="x")
            if not self.scanning:
                self.set_status("Ready")
            self.refresh_marks()
            return

        visible = self.groups[: self.shown]
        for gi, g in enumerate(visible):
            exact = len({im["md5"] for im in g}) == 1
            box = tk.Frame(self.inner, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
            box.pack(fill="x", pady=(0, 14))
            head = tk.Frame(box, bg=CARD)
            head.pack(fill="x", padx=14, pady=10)
            tk.Label(head, text=f"Group {gi + 1} — {plural(len(g), 'image')}", bg=CARD, fg=TEXT,
                     font=self.font_bold).pack(side="left")
            tk.Label(head, text="Exact Match" if exact else "Similar", bg=CARD,
                     fg=KEEP if exact else ACCENT, font=self.font_bold_small, padx=10).pack(side="left")
            grid = tk.Frame(box, bg=CARD)
            grid.pack(fill="x", padx=6, pady=(0, 6))
            self.group_frames.append(grid)
            for im in g:
                self.cards[im["path"]] = Card(self, grid, im)
                self._load_thumb(im["path"])

        remaining = len(self.groups) - len(visible)
        if remaining > 0:
            more = self._button(self.inner, f"Show {min(GROUPS_PER_PAGE, remaining)} more groups "
                                            f"({remaining} not shown yet)", self.show_more)
            more.pack(pady=(0, 24))

        self.update_idletasks()
        self._layout_all()
        self.refresh_marks()
        n = sum(len(g) for g in self.groups)
        shown_note = f"  (showing first {len(visible)})" if remaining > 0 else ""
        self.summary.config(text=f"{plural(len(self.groups), 'duplicate group')} · {plural(n, 'image')}{shown_note}")
        self.set_status("Done", f"{plural(len(self.groups), 'group')}, {plural(n, 'image')}")
        self.update_idletasks()
        self.canvas.yview_moveto(y_px / max(1, self.inner.winfo_height()))

    # ----------------------------------------------------------- thumbnails
    def _load_thumb(self, path: str) -> None:
        if path in self.thumb_cache:
            self.cards[path].set_image(self.thumb_cache[path])
            return
        if path in self.thumb_pending:
            return
        self.thumb_pending.add(path)
        size = self.S(190)

        def work() -> None:
            try:
                with Image.open(path) as im:
                    if im.format == "JPEG":
                        im.draft("RGB", (size * 2, size * 2))
                    im.load()
                    rgb = scanner.to_rgb(im)
                rgb.thumbnail((size, int(size * 0.88)), Image.Resampling.LANCZOS)
                self.q.put(("thumb", path, rgb))
            except Exception:  # noqa: BLE001
                self.q.put(("thumb", path, None))

        self.pool.submit(work)

    def _apply_thumb(self, path: str, pil) -> None:
        self.thumb_pending.discard(path)
        photo = ImageTk.PhotoImage(pil) if pil is not None else None
        self.thumb_cache[path] = photo
        if path in self.cards:
            self.cards[path].set_image(photo)

    # ------------------------------------------------------------ selection
    def toggle(self, path: str, on: bool) -> None:
        (self.selected.add if on else self.selected.discard)(path)
        self.refresh_marks()

    def refresh_marks(self) -> None:
        for g in self.groups[: self.shown]:
            keep_done = False
            for im in g:
                card = self.cards.get(im["path"])
                if not card:
                    continue
                sel = im["path"] in self.selected
                keep = not sel and not keep_done
                keep_done = keep_done or keep
                card.set_state(sel, keep)
        n = len(self.selected)
        self.del_btn.config(text=f"Delete Selected ({n})")
        self._set_btn(self.del_btn, n > 0)

    def select_smaller(self) -> None:
        self.selected = {im["path"] for g in self.groups for im in g
                         if im["size"] < max(x["size"] for x in g)}
        self.refresh_marks()

    def select_lower_res(self) -> None:
        self.selected = {im["path"] for g in self.groups for im in g
                         if im["width"] * im["height"] < max(x["width"] * x["height"] for x in g)}
        self.refresh_marks()

    def select_newer(self) -> None:
        sel: set[str] = set()
        for g in self.groups:
            oldest = min(g, key=lambda x: x["modified_ts"])
            sel.update(im["path"] for im in g if im is not oldest)
        self.selected = sel
        self.refresh_marks()

    def clear_selection(self) -> None:
        self.selected.clear()
        self.refresh_marks()

    # --------------------------------------------------------------- export
    def export_list(self) -> None:
        if not self.groups:
            return
        path = filedialog.asksaveasfilename(title="Save duplicate list", defaultextension=".csv",
                                            initialfile="duplicates.csv",
                                            filetypes=[("CSV (opens in Excel)", "*.csv")])
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["Group", "Filename", "Folder", "Width", "Height", "Size (bytes)", "Modified",
                            "Exact copy of group's first file", "Marked for deletion"])
                for gi, g in enumerate(self.groups, 1):
                    for im in g:
                        w.writerow([gi, im["filename"], os.path.dirname(im["path"]), im["width"], im["height"],
                                    im["size"], im["modified"], "yes" if im["md5"] == g[0]["md5"] else "no",
                                    "yes" if im["path"] in self.selected else "no"])
            self.toast("List saved.", "success")
        except OSError as exc:
            self.toast(f"Could not save the list: {exc}", "error")

    # -------------------------------------------------------------- preview
    def open_preview(self, im: dict) -> None:
        try:
            with Image.open(im["path"]) as src:
                src.load()
                pic = scanner.to_rgb(src)
        except Exception:  # noqa: BLE001
            self.toast("Can't open that image.", "error")
            return
        limit = min(self.S(1200), self.winfo_screenwidth() - 120, self.winfo_screenheight() - 200)
        pic.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        top = tk.Toplevel(self, bg="#07080c")
        top.title(im["filename"])
        top.transient(self)
        self._preview_photo = ImageTk.PhotoImage(pic)
        tk.Label(top, image=self._preview_photo, bg="#07080c", cursor="hand2").pack(padx=12, pady=(12, 6))
        tk.Label(top, text=f"{im['filename']}   ·   {im['width']} × {im['height']}   ·   {im['size_human']}",
                 bg="#07080c", fg=TEXT, font=self.font).pack(pady=(0, 12))
        for ev in ("<Escape>", "<Button-1>"):
            top.bind(ev, lambda e, t=top: t.destroy())
        top.focus_force()

    # --------------------------------------------------------------- delete
    def confirm_delete(self) -> None:
        paths = sorted(self.selected)
        if not paths:
            return
        risky = [p for p in paths if no_recycle_bin(p)]
        dlg = tk.Toplevel(self, bg=CARD)
        dlg.title("Delete files?")
        dlg.transient(self)
        dlg.resizable(False, False)
        tk.Label(dlg, text="Delete files?", bg=CARD, fg=TEXT, font=(self.font[0], 14, "bold")).pack(
            anchor="w", padx=20, pady=(18, 4))
        tk.Label(dlg, text=f"You are about to delete {plural(len(paths), 'file')}.", bg=CARD, fg=TEXT,
                 font=self.font).pack(anchor="w", padx=20, pady=(0, 10))
        trash = tk.BooleanVar(value=True)
        self._check(dlg, " Move to Recycle Bin (safer)", trash).pack(anchor="w", padx=20)
        warn = tk.Label(dlg, text="", bg=CARD, fg=DANGER, font=self.font_small, justify="left",
                        wraplength=self.S(380))
        warn.pack(anchor="w", padx=20, pady=(8, 0))

        def update_warning(*_a) -> None:
            if not trash.get():
                warn.config(text="These files will be deleted permanently and cannot be restored.")
            elif risky:
                warn.config(text=f"{plural(len(risky), 'file')} {'is' if len(risky) == 1 else 'are'} on a USB "
                                 "drive or network location with no Recycle Bin. Windows may refuse to delete "
                                 "them. If that happens, untick the box above to delete them permanently.")
            else:
                warn.config(text="")

        trash.trace_add("write", update_warning)
        update_warning()
        row = tk.Frame(dlg, bg=CARD)
        row.pack(fill="x", padx=20, pady=18)

        def go() -> None:
            use_trash = trash.get()
            dlg.destroy()
            self.delete_files(paths, use_trash)

        self._button(row, "Delete", go, "danger").pack(side="right")
        self._button(row, "Cancel", dlg.destroy).pack(side="right", padx=8)
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        dlg.update_idletasks()
        dlg.geometry(f"+{self.winfo_rootx() + max(0, (self.winfo_width() - dlg.winfo_width()) // 2)}"
                     f"+{self.winfo_rooty() + self.S(160)}")
        dlg.grab_set()
        dlg.focus_force()

    def delete_files(self, paths: list[str], use_trash: bool) -> None:
        deleted: list[str] = []
        failed: list[tuple[str, str]] = []
        self.config(cursor="watch")
        self.update_idletasks()
        for p in paths:
            if not scanner.is_image_file(p):  # never delete anything that isn't a picture
                failed.append((p, "Not an image file"))
                continue
            try:
                if use_trash:
                    from send2trash import send2trash

                    send2trash(os.path.normpath(p))
                else:
                    os.remove(p)
                deleted.append(p)
            except Exception as exc:  # noqa: BLE001
                failed.append((p, str(exc)))
        self.config(cursor="")
        gone = set(deleted)
        shrunk = ([im for im in g if im["path"] not in gone] for g in self.groups)
        self.groups = [g for g in shrunk if len(g) > 1]
        alive = {im["path"] for g in self.groups for im in g}
        self.selected &= alive
        self.render()
        if deleted:
            self.toast(f"Deleted {plural(len(deleted), 'file')}.", "success")
        if failed:
            hint = " Try again with the Recycle Bin option unticked." if use_trash else ""
            self.toast(f"{plural(len(failed), 'file')} could not be deleted: {failed[0][1]}.{hint}", "error")


def main() -> None:
    try:  # crisp text on high-DPI Windows screens
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    try:
        App().mainloop()
    except Exception as exc:  # noqa: BLE001
        try:
            messagebox.showerror(APP_TITLE, f"The app could not start:\n\n{exc}")
        except Exception:  # noqa: BLE001
            print(exc, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
