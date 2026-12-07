"""CustomTkinter control panel. Runs the server in-process on a background thread."""

from __future__ import annotations

import os
import sys
import tkinter as tk
import webbrowser
from collections import deque
from tkinter import filedialog
from typing import Deque, List, Optional

import customtkinter as ctk

from tekserve_local import __version__, config, qr
from tekserve_local.auth import MIN_PASSCODE_LEN, generate_passcode
from tekserve_local.netinfo import lan_ip
from tekserve_local.requestlog import LogEntry
from tekserve_local.server import ConfigError, ServerConfig, TekServer

C = {
    "bg": "#0f1117", "surface": "#1a1d27", "border": "#2a2d3a", "accent": "#4f8ef7",
    "green": "#22c55e", "red": "#ef4444", "muted": "#6b7280", "text": "#e2e8f0",
}
ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
POLL_MS = 1000
LOG_ROWS = 6


class StatusDot(tk.Canvas):
    def __init__(self, master, **kw):
        super().__init__(master, width=12, height=12, bg=C["bg"], highlightthickness=0, **kw)
        self._oval = self.create_oval(1, 1, 11, 11, fill=C["muted"], outline="")

    def set_color(self, color: str) -> None:
        self.itemconfigure(self._oval, fill=color)


class LogPanel(ctk.CTkFrame):
    """Fixed set of row widgets that are re-labelled, so updates never flicker."""

    def __init__(self, master):
        super().__init__(master, fg_color=C["surface"], border_width=1, border_color=C["border"], corner_radius=10)
        self._rows: List[List[ctk.CTkLabel]] = []
        font = ctk.CTkFont(family="Courier", size=11)
        for i in range(LOG_ROWS):
            labels = [
                ctk.CTkLabel(self, text="", font=font, text_color=C["muted"], anchor="w", width=62, height=20),
                ctk.CTkLabel(self, text="", font=font, text_color=C["text"], anchor="w", width=44, height=20),
                ctk.CTkLabel(self, text="", font=font, text_color=C["text"], anchor="w", height=20),
                ctk.CTkLabel(self, text="", font=font, text_color=C["accent"], anchor="e", width=44, height=20),
            ]
            for col, lab in enumerate(labels):
                lab.grid(row=i, column=col, padx=(10 if col == 0 else 2, 10 if col == 3 else 2), pady=1, sticky="ew")
            self._rows.append(labels)
        self.grid_columnconfigure(2, weight=1)

    def render(self, entries: Deque[LogEntry]) -> None:
        for i, labels in enumerate(self._rows):
            if i < len(entries):
                e = entries[i]
                path = e.path if len(e.path) <= 38 else e.path[:37] + "…"
                color = C["red"] if e.status[:1] in ("4", "5", "A") else C["green"] if e.status[:1] == "2" else C["accent"]
                for lab, text in zip(labels, (e.time, e.method, path, e.status)):
                    lab.configure(text=text)
                labels[3].configure(text_color=color)
            else:
                for lab in labels:
                    lab.configure(text="")


class QrDialog(ctk.CTkToplevel):
    """Shows the address as a QR code. The passcode is never encoded; it is typed on the other device."""

    SIZE = 300

    def __init__(self, master, url: str, fingerprint: str = "") -> None:
        grid = qr.matrix(url)  # raise before any window exists if the QR cannot be made
        super().__init__(master, fg_color=C["bg"])
        self.title("Scan to open")
        self.resizable(False, False)
        cell = max(1, self.SIZE // len(grid))
        side = cell * len(grid)
        canvas = tk.Canvas(self, width=side, height=side, bg="white", highlightthickness=0)
        canvas.pack(padx=24, pady=(24, 12))
        for y, line in enumerate(grid):
            for x, dark in enumerate(line):
                if dark:
                    canvas.create_rectangle(x * cell, y * cell, (x + 1) * cell, (y + 1) * cell, fill="black", outline="")
        ctk.CTkLabel(self, text=url, text_color=C["text"]).pack()
        ctk.CTkLabel(self, text="Then enter the passcode on that device.", text_color=C["muted"],
                     font=ctk.CTkFont(size=11)).pack(pady=(2, 0))
        if fingerprint:
            ctk.CTkLabel(self, text="Certificate SHA-256 (compare with the browser's warning):",
                         text_color=C["muted"], font=ctk.CTkFont(size=10)).pack(pady=(10, 0))
            ctk.CTkLabel(self, text=fingerprint, text_color=C["muted"], wraplength=self.SIZE + 20,
                         font=ctk.CTkFont(family="Courier", size=10)).pack(padx=12)
        ctk.CTkButton(self, text="Close", width=90, command=self.destroy).pack(pady=16)
        self.transient(master)
        self.after(100, self.focus_set)


class App(ctk.CTk):
    def __init__(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        super().__init__(fg_color=C["bg"])
        self.title("TekServe Local")
        self._apply_icon()
        self.geometry("540x830")
        self.minsize(520, 810)

        s = config.load()
        self.folder_var = tk.StringVar(value=s["folder"])
        self.port_var = tk.StringVar(value=str(s["port"]))
        self.pass_var = tk.StringVar()
        self.upload_var = tk.BooleanVar(value=s["allow_uploads"])
        self.max_var = tk.StringVar(value=str(s["max_upload_mb"]))
        self.modify_var = tk.BooleanVar(value=s["allow_modify"])
        self.https_var = tk.BooleanVar(value=s["https"])
        self.url_var = tk.StringVar()

        self.server: Optional[TekServer] = None
        self._poll_job: Optional[str] = None
        self._flash_job: Optional[str] = None
        self._seq = 0
        self._entries: Deque[LogEntry] = deque(maxlen=LOG_ROWS)
        self._inputs: List[ctk.CTkBaseClass] = []

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _apply_icon(self) -> None:
        """Window/taskbar icon. Never fatal: a missing or unreadable icon must not stop the app."""
        try:
            if sys.platform == "win32":
                # CustomTkinter installs its own default icon ~200 ms after start-up; override it afterwards.
                ico = os.path.join(ASSETS_DIR, "icon.ico")
                self.after(300, lambda: self._set_icon_safely(lambda: self.iconbitmap(ico)))
            else:
                self._icon_image = tk.PhotoImage(file=os.path.join(ASSETS_DIR, "icon.png"))  # keep a reference
                self.iconphoto(True, self._icon_image)
        except (tk.TclError, OSError):
            pass

    @staticmethod
    def _set_icon_safely(action) -> None:
        try:
            action()
        except (tk.TclError, OSError):
            pass

    # ------------------------------------------------------------------ layout
    def _section(self, text: str) -> None:
        ctk.CTkLabel(self._body, text=text.upper(), font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=C["muted"], anchor="w").pack(fill="x", pady=(10, 3))

    def _row(self) -> ctk.CTkFrame:
        row = ctk.CTkFrame(self._body, fg_color="transparent")
        row.pack(fill="x")
        return row

    def _entry(self, parent, var, **kw) -> ctk.CTkEntry:
        return ctk.CTkEntry(parent, textvariable=var, fg_color=C["surface"], border_color=C["border"],
                            text_color=C["text"], height=34, **kw)

    def _build(self) -> None:
        self._body = ctk.CTkFrame(self, fg_color="transparent")
        self._body.pack(fill="both", expand=True, padx=22, pady=18)

        head = self._row()
        ctk.CTkLabel(head, text="TekServe Local", font=ctk.CTkFont(size=22, weight="bold"),
                     text_color=C["text"]).pack(side="left")
        self.status_text = ctk.CTkLabel(head, text="Offline", text_color=C["muted"])
        self.status_text.pack(side="right")
        self.dot = StatusDot(head)
        self.dot.pack(side="right", padx=(0, 6))

        self._section("Shared folder")
        row = self._row()
        folder = self._entry(row, self.folder_var)
        folder.pack(side="left", fill="x", expand=True)
        browse = ctk.CTkButton(row, text="Browse", width=80, height=34, command=self._browse,
                               fg_color=C["surface"], hover_color=C["border"], border_width=1, border_color=C["border"])
        browse.pack(side="left", padx=(8, 0))

        self._section("Network")
        row = self._row()
        ctk.CTkLabel(row, text="Port", text_color=C["muted"], width=64, anchor="w").pack(side="left")
        port = self._entry(row, self.port_var, width=100)
        port.pack(side="left")
        ctk.CTkLabel(row, text="1024 – 65535", text_color=C["muted"], font=ctk.CTkFont(size=11)).pack(side="left", padx=10)
        row = self._row()
        row.pack_configure(pady=(8, 0))
        ctk.CTkLabel(row, text="Passcode", text_color=C["muted"], width=64, anchor="w").pack(side="left")
        self.pass_entry = self._entry(row, self.pass_var, show="•")
        self.pass_entry.pack(side="left", fill="x", expand=True)
        gen = ctk.CTkButton(row, text="Generate", width=80, height=34, command=self._generate,
                            fg_color=C["surface"], hover_color=C["border"], border_width=1, border_color=C["border"])
        gen.pack(side="left", padx=(8, 0))
        self.show_var = tk.BooleanVar(value=False)
        row = self._row()
        row.pack_configure(pady=(8, 0))
        ctk.CTkCheckBox(row, text="Show passcode", variable=self.show_var, command=self._toggle_show,
                        text_color=C["muted"], checkbox_width=18, checkbox_height=18).pack(side="left")
        ctk.CTkLabel(row, text=f"min {MIN_PASSCODE_LEN} characters", text_color=C["muted"],
                     font=ctk.CTkFont(size=11)).pack(side="right")

        self._section("Transfers")
        row = self._row()
        switch = ctk.CTkSwitch(row, text="Allow uploads", variable=self.upload_var,
                               command=self._sync_upload_state, text_color=C["text"])
        switch.pack(side="left")
        self.max_entry = self._entry(row, self.max_var, width=80)
        self.max_entry.pack(side="right")
        ctk.CTkLabel(row, text="Max MB per file (0 = no limit)", text_color=C["muted"]).pack(side="right", padx=8)

        row = self._row()
        row.pack_configure(pady=(8, 0))
        modify = ctk.CTkSwitch(row, text="Allow delete & rename", variable=self.modify_var, text_color=C["text"])
        modify.pack(side="left")
        row = self._row()
        row.pack_configure(pady=(8, 0))
        https = ctk.CTkSwitch(row, text="Use HTTPS (self-signed)", variable=self.https_var, text_color=C["text"])
        https.pack(side="left")
        ctk.CTkLabel(row, text="browsers warn once per device", text_color=C["muted"],
                     font=ctk.CTkFont(size=11)).pack(side="right")

        self._section("Server URL")
        row = self._row()
        self.url_entry = self._entry(row, self.url_var, state="readonly")
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.copy_btn = ctk.CTkButton(row, text="Copy", width=64, height=34, command=self._copy,
                                      fg_color=C["surface"], hover_color=C["border"], border_width=1, border_color=C["border"])
        self.copy_btn.pack(side="left", padx=(8, 0))
        self.open_btn = ctk.CTkButton(row, text="Open ↗", width=72, height=34, command=self._open,
                                      fg_color=C["surface"], hover_color=C["border"], border_width=1, border_color=C["border"])
        self.open_btn.pack(side="left", padx=(8, 0))
        self.qr_btn = ctk.CTkButton(row, text="QR", width=48, height=34, command=self._show_qr,
                                    fg_color=C["surface"], hover_color=C["border"], border_width=1, border_color=C["border"])
        self.qr_btn.pack(side="left", padx=(8, 0))
        for b in (self.copy_btn, self.open_btn, self.qr_btn):
            b.configure(state="disabled")

        self.toggle_btn = ctk.CTkButton(self._body, text="Start Server", height=42, command=self._toggle,
                                        fg_color=C["green"], hover_color="#16a34a", font=ctk.CTkFont(size=14, weight="bold"))
        self.toggle_btn.pack(fill="x", pady=(18, 0))
        self.message = ctk.CTkLabel(self._body, text="", text_color=C["red"], height=20)
        self.message.pack(fill="x", pady=(4, 0))

        self._section("Requests")
        self.log_panel = LogPanel(self._body)
        self.log_panel.pack(fill="x")

        foot = ctk.CTkFrame(self._body, fg_color="transparent")
        foot.pack(side="bottom", fill="x", pady=(14, 0))
        ctk.CTkLabel(foot, text=f"v{__version__}  ·  Developed by", text_color=C["muted"],
                     font=ctk.CTkFont(size=11)).pack(side="left")
        ctk.CTkButton(foot, text="teksquad", width=60, height=20, fg_color="transparent", hover=False,
                      text_color=C["accent"], font=ctk.CTkFont(size=11),
                      command=lambda: webbrowser.open("https://teksquad.tech")).pack(side="left")

        self._inputs = [folder, browse, port, self.pass_entry, gen, switch, modify, https]
        self._sync_upload_state()

    # ----------------------------------------------------------------- actions
    def _browse(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.folder_var.get() or None)
        if chosen:
            self.folder_var.set(chosen)

    def _generate(self) -> None:
        self.pass_var.set(generate_passcode())
        self.show_var.set(True)
        self._toggle_show()

    def _toggle_show(self) -> None:
        self.pass_entry.configure(show="" if self.show_var.get() else "•")

    def _sync_upload_state(self) -> None:
        running = self.server is not None
        self.max_entry.configure(state="normal" if self.upload_var.get() and not running else "disabled")

    def _flash(self, text: str) -> None:
        if self._flash_job:
            self.after_cancel(self._flash_job)
        self.message.configure(text=text)
        self._flash_job = self.after(4000, lambda: self.message.configure(text=""))

    def _copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.url_var.get())
        self.copy_btn.configure(text="✓")
        self.after(2000, lambda: self.copy_btn.configure(text="Copy"))

    def _open(self) -> None:
        webbrowser.open(self.url_var.get())

    def _show_qr(self) -> None:
        if self.server is None:
            return
        fingerprint = self.server.certificate.fingerprint if self.server.certificate else ""
        try:
            QrDialog(self, self.url_var.get(), fingerprint)
        except qr.QrError as exc:
            self._flash(str(exc))

    def _toggle(self) -> None:
        if self.server is None:
            self._start()
        else:
            self._stop()

    def _start(self) -> None:
        try:
            port = int(self.port_var.get().strip())
            max_mb = int(self.max_var.get().strip() or "0")
        except ValueError:
            self._flash("Port and upload size must be whole numbers")
            return
        if not 1024 <= port <= 65535:
            self._flash("Port must be between 1024 and 65535")
            return
        cfg = ServerConfig(
            directory=self.folder_var.get().strip(),
            port=port,
            passcode=self.pass_var.get().strip(),
            allow_uploads=self.upload_var.get(),
            allow_modify=self.modify_var.get(),
            max_upload_mb=max_mb,
            https=self.https_var.get(),
        )
        try:
            server = TekServer(cfg)
        except ConfigError as exc:
            self._flash(str(exc))
            return
        except OSError as exc:
            self._flash(f"Cannot use port {port}: {exc.strerror or exc}")
            return
        server.start()
        self.server = server
        self.message.configure(text="")
        config.save({"folder": cfg.directory, "port": port, "allow_uploads": cfg.allow_uploads,
                     "allow_modify": cfg.allow_modify, "https": cfg.https, "max_upload_mb": max_mb})

        self.url_var.set(f"{server.scheme}://{lan_ip()}:{server.port}/")
        self._seq = 0
        self._entries.clear()
        self.log_panel.render(self._entries)
        self._set_running(True)
        self._poll()

    def _stop(self) -> None:
        if self._poll_job:
            self.after_cancel(self._poll_job)
            self._poll_job = None
        if self.server is not None:
            self.server.stop()
            self.server = None
        self.url_var.set("")
        self._set_running(False)

    def _set_running(self, running: bool) -> None:
        self.dot.set_color(C["green"] if running else C["muted"])
        self.status_text.configure(text="Online" if running else "Offline",
                                   text_color=C["green"] if running else C["muted"])
        self.toggle_btn.configure(text="Stop Server" if running else "Start Server",
                                  fg_color=C["red"] if running else C["green"],
                                  hover_color="#dc2626" if running else "#16a34a")
        for widget in self._inputs:
            widget.configure(state="disabled" if running else "normal")
        for btn in (self.copy_btn, self.open_btn, self.qr_btn):
            btn.configure(state="normal" if running else "disabled")
        self._sync_upload_state()

    def _poll(self) -> None:
        if self.server is None:
            return
        self._seq, new = self.server.ctx.log.since(self._seq)
        if new:
            for entry in new:
                self._entries.appendleft(entry)
            self.log_panel.render(self._entries)
        self._poll_job = self.after(POLL_MS, self._poll)

    def _on_close(self) -> None:
        self._stop()
        self.destroy()


def run_gui() -> None:
    App().mainloop()
