"""Picture Duplicate Detector - native desktop app (Tkinter)."""
from __future__ import annotations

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
        tk.Label(self.tip, text=self.text, bg=CARD, fg=TEXT, bd=1, relief="solid", padx=6, pady=3).pack()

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
        self.scanning = False
        self.scanned_once = False
        self._cols = 0
        self._last_progress = 0.0
        self._preview_photo = None

        self._style()
        self._build()
        self.after(40, self._poll)

    def S(self, n: float) -> int:
        return int(n * self.scale)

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

    def _build(self) -> None:
        pad = self.S(20)
        tk.Label(self, text=APP_TITLE, bg=BG, fg=TEXT, font=self.font_title).pack(
            anchor="w", padx=pad, pady=(14, 8))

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
        self.browse_btn = self._button(r1, "Browse", self.browse)
        self.browse_btn.pack(side="left", padx=(0, 8))
        self.scan_btn = self._button(r1, "Scan", self.start_scan, "primary")
        self.scan_btn.pack(side="left")

        r2 = tk.Frame(ctl, bg=CARD)
        r2.pack(fill="x", padx=12, pady=(4, 12))
        tk.Label(r2, text="Similarity", bg=CARD, fg=MUTED, font=self.font).pack(side="left")
        self.sim = tk.IntVar(value=10)
        scale = ttk.Scale(r2, from_=0, to=30, orient="horizontal", length=self.S(180),
                          style="Pdd.Horizontal.TScale",
                          command=lambda v: self.sim.set(int(round(float(v)))))
        scale.set(10)
        scale.pack(side="left", padx=8)
        tk.Label(r2, textvariable=self.sim, bg=CARD, fg=TEXT, font=self.font_bold, width=3).pack(side="left")
        tk.Label(r2, text="Hash", bg=CARD, fg=MUTED, font=self.font).pack(side="left", padx=(16, 6))
        self.hash_var = tk.StringVar(value="Perceptual (pHash)")
        ttk.Combobox(r2, textvariable=self.hash_var, values=list(HASH_CHOICES), state="readonly",
                     width=20).pack(side="left")
        self.recursive = tk.BooleanVar(value=True)
        tk.Checkbutton(r2, text=" Include subfolders", variable=self.recursive, bg=CARD, fg=TEXT,
                       selectcolor=BG, activebackground=CARD, activeforeground=TEXT,
                       highlightthickness=0, font=self.font).pack(side="left", padx=16)

        # Progress (hidden until scanning)
        self.prog_frame = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        self.bar = ttk.Progressbar(self.prog_frame, style="Pdd.Horizontal.TProgressbar", maximum=100)
        self.bar.pack(fill="x", padx=12, pady=(12, 4))
        meta = tk.Frame(self.prog_frame, bg=CARD)
        meta.pack(fill="x", padx=12)
        self.prog_count = tk.Label(meta, text="0 / 0", bg=CARD, fg=MUTED, font=self.font)
        self.prog_count.pack(side="left")
        self.prog_pct = tk.Label(meta, text="0%", bg=CARD, fg=MUTED, font=self.font)
        self.prog_pct.pack(side="right")
        self.prog_file = tk.Label(self.prog_frame, text="", bg=CARD, fg=MUTED, anchor="w", font=self.font_small)
        self.prog_file.pack(fill="x", padx=12, pady=(0, 10))

        # Results bar (hidden until results)
        self.res_bar = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        self.summary = tk.Label(self.res_bar, text="", bg=CARD, fg=TEXT, font=self.font_bold)
        self.summary.pack(side="left", padx=12, pady=8)
        self.del_btn = self._button(self.res_bar, "Delete Selected (0)", self.confirm_delete, "danger")
        self.del_btn.pack(side="right", padx=(6, 12), pady=8)
        self._button(self.res_bar, "Clear Selection", self.clear_selection).pack(side="right", padx=6, pady=8)
        self._button(self.res_bar, "Select Lower Res", self.select_lower_res).pack(side="right", padx=6, pady=8)
        self._button(self.res_bar, "Select Smaller", self.select_smaller).pack(side="right", padx=6, pady=8)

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
        self.after(7000 if kind == "error" else 4500, lambda: self._drop_toast(t))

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
    def browse(self) -> None:
        start = self.folder.get().strip()
        chosen = filedialog.askdirectory(initialdir=start if os.path.isdir(start) else None,
                                         title="Choose a folder to scan")
        if chosen:
            self.folder.set(os.path.normpath(chosen))

    def start_scan(self) -> None:
        if self.scanning:
            return
        raw = self.folder.get().strip().strip('"')
        if not raw:
            self.toast("Choose a folder to scan first.", "error")
            return
        folder = os.path.abspath(os.path.expanduser(raw))
        if not os.path.isdir(folder):
            self.toast("That folder doesn't exist. Check the path and try again.", "error")
            return
        self.scanned_once = True
        self.groups, self.selected = [], set()
        self.scanning = True
        self.render()
        self.scan_btn.config(text="Scanning…")
        self._set_btn(self.scan_btn, False)
        self._set_btn(self.browse_btn, False)
        self.prog_frame.pack(fill="x", padx=self.S(20), pady=(0, 6), before=self.area)
        self.update_progress(0, 0, "")
        args = (folder, self.sim.get(), HASH_CHOICES[self.hash_var.get()], self.recursive.get())
        threading.Thread(target=self._scan_worker, args=args, daemon=True).start()

    def _scan_worker(self, folder: str, threshold: int, hash_type: str, recursive: bool) -> None:
        def cb(total: int, scanned: int, current: str) -> None:
            now = time.time()
            if scanned >= total or now - self._last_progress > 0.05:
                self._last_progress = now
                self.q.put(("progress", total, scanned, current))

        try:
            images = scanner.scan_folder(folder, recursive, cb)
            self.q.put(("progress", len(images), len(images), "Comparing images…"))
            groups = scanner.find_duplicates(images, threshold, hash_type)
            self.q.put(("done", groups))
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
        self._set_btn(self.scan_btn, True)
        self._set_btn(self.browse_btn, True)
        self.prog_frame.pack_forget()

    def _poll(self) -> None:
        for _ in range(40):
            try:
                msg = self.q.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if kind == "progress":
                if self.scanning:
                    self.update_progress(msg[1], msg[2], msg[3])
            elif kind == "done":
                self._finish_scan()
                self.groups = msg[1]
                self.selected.clear()
                self.render()
                if self.groups:
                    n = sum(len(g) for g in self.groups)
                    self.toast(f"Found {plural(len(self.groups), 'duplicate group')} ({plural(n, 'image')}).", "success")
                else:
                    self.toast("No duplicates found.", "success")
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
        for g in self.groups:
            for idx, im in enumerate(g):
                self.cards[im["path"]].frame.grid(row=idx // self._cols, column=idx % self._cols,
                                                  padx=8, pady=8, sticky="n")

    def render(self) -> None:
        y = self.canvas.yview()[0]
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

        for gi, g in enumerate(self.groups):
            exact = all(im["size"] == g[0]["size"] for im in g)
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
        self.update_idletasks()
        self._layout_all()
        self.refresh_marks()
        n = sum(len(g) for g in self.groups)
        self.summary.config(text=f"{plural(len(self.groups), 'duplicate group')} · {plural(n, 'image')}")
        self.set_status("Done", f"{plural(len(self.groups), 'group')}, {plural(n, 'image')}")
        self.update_idletasks()
        self.canvas.yview_moveto(y)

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
        for g in self.groups:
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

    def clear_selection(self) -> None:
        self.selected.clear()
        self.refresh_marks()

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
        dlg = tk.Toplevel(self, bg=CARD)
        dlg.title("Delete files?")
        dlg.transient(self)
        dlg.resizable(False, False)
        tk.Label(dlg, text="Delete files?", bg=CARD, fg=TEXT, font=(self.font[0], 14, "bold")).pack(
            anchor="w", padx=20, pady=(18, 4))
        tk.Label(dlg, text=f"You are about to delete {plural(len(paths), 'file')}.", bg=CARD, fg=TEXT,
                 font=self.font).pack(anchor="w", padx=20, pady=(0, 10))
        trash = tk.BooleanVar(value=True)
        self._trash_var = trash
        tk.Checkbutton(dlg, text=" Move to Recycle Bin (safer)", variable=trash, bg=CARD, fg=TEXT,
                       selectcolor=BG, activebackground=CARD, activeforeground=TEXT,
                       highlightthickness=0, font=self.font).pack(anchor="w", padx=20)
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
        dlg.geometry(f"+{self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2}"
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
            self.toast(f"{plural(len(failed), 'file')} could not be deleted: {failed[0][1]}", "error")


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
