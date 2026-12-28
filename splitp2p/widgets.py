# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""Colors, fonts and small building blocks of the GUI."""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from collections.abc import Callable
from tkinter import ttk
from typing import Any

from splitp2p import views

# ---------------------------------------------------------------------------
# Design-System
# ---------------------------------------------------------------------------

BG = "#111318"
PANEL = "#191c24"
BORDER = "#252a36"
FG = "#dde2ee"
FG_DIM = "#5a6080"
FG_MUTED = "#8890a8"
GREEN = "#2ecc8f"
RED = "#e05c6a"
BLUE = "#4d9de0"
AMBER = "#e0a03a"
PURPLE = "#a78bfa"

FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_SMALL = ("Segoe UI", 9)
FONT_LARGE = ("Segoe UI", 13, "bold")
FONT_MONO = ("Courier New", 9)


def apply_theme(root: tk.Tk) -> None:
    """Colors of what the functions below don't set. Before any widget is made."""
    root.option_add("*highlightBackground", BORDER)
    root.option_add("*highlightColor", FG_DIM)  # has the keyboard focus
    for name, color in (
        ("background", PANEL),
        ("foreground", FG),
        ("selectBackground", BORDER),
        ("selectForeground", FG),
    ):
        root.option_add(f"*TCombobox*Listbox.{name}", color)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        "TCombobox",
        background=PANEL,
        arrowcolor=FG_MUTED,
        bordercolor=BORDER,
        lightcolor=PANEL,
        darkcolor=PANEL,
    )
    # "readonly" is a state with colors of its own
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", PANEL)],
        foreground=[("readonly", FG)],
        selectbackground=[("readonly", PANEL)],
        selectforeground=[("readonly", FG)],
    )


def px(widget: tk.Misc, pixels: int) -> int:
    """
    Pixels at the usual text size, enlarged like the text. Tk itself scales
    only fonts, so on a high-resolution screen the rest would be too small.
    """
    root = widget._root()  # type: ignore[attr-defined]
    if not hasattr(root, "text_scale"):
        line = tkfont.Font(root, FONT).metrics("linespace")
        root.text_scale = max(1.0, line / 17)
    return round(pixels * root.text_scale)


def set_size(window: tk.Tk | tk.Toplevel, size: tuple[int, int], smallest=(0, 0)) -> None:
    screen = window.winfo_screenwidth() - 40, window.winfo_screenheight() - 100
    width, height = (min(px(window, n), most) for n, most in zip(size, screen, strict=True))
    window.geometry(f"{width}x{height}")
    window.minsize(*(min(px(window, n), m) for n, m in zip(smallest, screen, strict=True)))


def btn(parent, text, cmd, bg=GREEN, fg=BG, font=FONT_BOLD, **kw):
    return tk.Button(
        parent,
        text=text,
        command=cmd,
        bg=bg,
        fg=fg,
        font=font,
        relief="flat",
        bd=0,
        padx=14,
        pady=7,
        activebackground=bg,
        activeforeground=fg,
        cursor="hand2",
        **kw,
    )


def ghost(parent, text, cmd, fg=FG_MUTED):
    return tk.Button(
        parent,
        text=text,
        command=cmd,
        bg=PANEL,
        fg=fg,
        font=FONT,
        relief="flat",
        bd=0,
        padx=10,
        pady=6,
        activebackground=BORDER,
        activeforeground=FG,
        cursor="hand2",
    )


def lbl(parent, text, fg=FG, font=FONT, **kw):
    if "wraplength" in kw:
        kw["wraplength"] = px(parent, kw["wraplength"])
    return tk.Label(parent, text=text, fg=fg, bg=kw.pop("bg", BG), font=font, **kw)


def link(parent, text, url, bg=BG):
    label = lbl(parent, text, fg=BLUE, font=FONT_SMALL, bg=bg, cursor="hand2")
    label.bind("<Button-1>", lambda _event: webbrowser.open(url))
    return label


def div(parent, **kw):
    return tk.Frame(parent, bg=BORDER, height=1, **kw)


def combobox(parent, var, values, **kw):
    return ttk.Combobox(parent, textvariable=var, values=values, state="readonly", font=FONT, **kw)


def entry(parent, var, font=FONT, **kw):
    options: dict[str, Any] = {
        "insertbackground": GREEN,
        "relief": "flat",
        "bd": 6,
        "bg": PANEL,
        "fg": FG,
    } | kw
    return tk.Entry(parent, textvariable=var, font=font, **options)


def text_box(parent, height: int, font=FONT, **kw):
    options: dict[str, Any] = {
        "insertbackground": GREEN,
        "relief": "flat",
        "bd": 6,
        "bg": PANEL,
        "fg": FG,
    } | kw
    return tk.Text(parent, height=height, font=font, wrap="word", **options)


def caption(parent, text, **kw):
    """Small heading above an input field."""
    label = lbl(parent, text, fg=FG_DIM, font=FONT_SMALL, **kw)
    label.pack(anchor="w")
    return label


def checkbutton(parent, text, var, **kw):
    options: dict[str, Any] = {
        "selectcolor": BG,
        "activebackground": BG,
        "activeforeground": FG,
    } | kw
    return tk.Checkbutton(parent, text=text, variable=var, bg=BG, fg=FG, font=FONT, **options)


def scroll_area(parent) -> tuple[tk.Canvas, tk.Frame]:
    """A scrollable frame that fills its parent; children go into the frame."""
    container = tk.Frame(parent, bg=BG)
    container.pack(fill="both", expand=True)
    canvas = tk.Canvas(container, bg=BG, highlightthickness=0)
    bar = tk.Scrollbar(container, orient="vertical", command=canvas.yview, bg=PANEL, troughcolor=BG)
    canvas.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    inner = tk.Frame(canvas, bg=BG)
    window = canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfig(window, width=e.width))

    def scroll(steps: int) -> None:
        if canvas.winfo_exists() and inner.winfo_height() > canvas.winfo_height():
            canvas.yview_scroll(steps, "units")

    # Only while the pointer is inside, so that windows don't scroll each other
    wheel: dict[str, Callable] = {
        "<MouseWheel>": lambda e: scroll(-1 if e.delta > 0 else 1),
        "<Button-4>": lambda e: scroll(-1),  # X11
        "<Button-5>": lambda e: scroll(1),
    }

    def enter(_event) -> None:
        for name, handler in wheel.items():
            canvas.bind_all(name, handler)

    def leave(_event) -> None:
        for name in wheel:
            canvas.unbind_all(name)

    container.bind("<Enter>", enter)
    container.bind("<Leave>", leave)
    return canvas, inner


def open_external(path: str) -> None:
    """Opens a file with the system default application."""
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class DatePicker(tk.Frame):
    """Spinboxes in ISO order (year-month-day)."""

    def __init__(self, parent, day: int) -> None:
        super().__init__(parent, bg=BG)
        date = views.to_date(day)
        self.year = tk.StringVar(value=str(date.year))
        self.month = tk.StringVar(value=f"{date.month:02d}")
        self.day = tk.StringVar(value=f"{date.day:02d}")
        fields = ((self.year, 1970, 9999, 5), (self.month, 1, 12, 3), (self.day, 1, 31, 3))
        for i, (var, low, high, width) in enumerate(fields):
            if i:
                lbl(self, "-", fg=FG_MUTED, padx=2).pack(side="left")
            tk.Spinbox(
                self,
                from_=low,
                to=high,
                textvariable=var,
                width=width,
                format="%02.0f",
                bg=PANEL,
                fg=FG,
                font=FONT,
                insertbackground=GREEN,
                relief="flat",
                buttonbackground=PANEL,
                highlightthickness=0,
            ).pack(side="left")

    def value(self) -> int:
        """Days since 1970. ValueError, with a message for the user, if invalid."""
        try:
            return views.to_day(int(self.year.get()), int(self.month.get()), int(self.day.get()))
        except (ValueError, OverflowError) as e:
            raise ValueError("There is no such date.") from e
