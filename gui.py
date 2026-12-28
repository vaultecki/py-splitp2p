# Copyright [2025] [ecki]
# SPDX-License-Identifier: Apache-2.0

"""
GUI - Decentralized expense splitting
"""

import base64
import contextlib
import importlib.util
import math
import os
import sqlite3
import threading
import time
import tkinter as tk
import tkinter.filedialog as fd
import tkinter.messagebox as mb
from collections.abc import Callable
from functools import partial
from pathlib import Path
from tkinter import ttk
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from nacl.signing import SigningKey

    from network import P2PNetwork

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


def _btn(parent, text, cmd, bg=GREEN, fg=BG, font=FONT_BOLD, **kw):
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


def _ghost(parent, text, cmd, fg=FG_MUTED):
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


def _lbl(parent, text, fg=FG, font=FONT, **kw):
    return tk.Label(parent, text=text, fg=fg, bg=kw.pop("bg", BG), font=font, **kw)


def _div(parent, **kw):
    return tk.Frame(parent, bg=BORDER, height=1, **kw)


def _combobox(parent, var, values, **kw):
    s = ttk.Style()
    s.theme_use("clam")
    s.configure(
        "TCombobox",
        fieldbackground=PANEL,
        background=PANEL,
        foreground=FG,
        selectbackground=BORDER,
        arrowcolor=FG_DIM,
        selectforeground=FG,
    )
    return ttk.Combobox(parent, textvariable=var, values=values, state="readonly", font=FONT, **kw)


# ---------------------------------------------------------------------------
# Date-Picker-Widget
# ---------------------------------------------------------------------------


class DatePickerFrame(tk.Frame):
    """
    Compact date picker with spinboxes in ISO order (year-month-day).
    get_date() -> Unix timestamp of selected day at 00:00 local time
    set_date(ts) sets the date from a Unix timestamp.
    """

    def __init__(self, parent, initial_ts: int = 0, **kw):
        super().__init__(parent, bg=kw.pop("bg", BG), **kw)
        import datetime

        dt = datetime.datetime.fromtimestamp(initial_ts or time.time())

        self._day = tk.StringVar(value=f"{dt.day:02d}")
        self._month = tk.StringVar(value=f"{dt.month:02d}")
        self._year = tk.StringVar(value=str(dt.year))

        spin_kw = {
            "bg": PANEL,
            "fg": FG,
            "font": FONT,
            "insertbackground": GREEN,
            "relief": "flat",
            "buttonbackground": PANEL,
            "highlightthickness": 0,
        }

        fields = ((self._year, 2000, 2099, 5), (self._month, 1, 12, 3), (self._day, 1, 31, 3))
        for i, (var, low, high, width) in enumerate(fields):
            if i:
                _lbl(self, "-", fg=FG_MUTED, bg=BG, padx=2).pack(side="left")
            tk.Spinbox(
                self,
                from_=low,
                to=high,
                textvariable=var,
                width=width,
                format="%02.0f",
                **spin_kw,  # type: ignore[arg-type]
            ).pack(side="left")

    def get_date(self) -> int:
        """Unix timestamp of selected day at 00:00 local time."""
        import datetime

        try:
            d = int(self._day.get())
            m = int(self._month.get())
            y = int(self._year.get())
            dt = datetime.datetime(y, m, d, 0, 0, 0)
            return int(dt.timestamp())
        except (ValueError, OverflowError):
            return int(time.time())

    def set_date(self, ts: int) -> None:
        import datetime

        dt = datetime.datetime.fromtimestamp(ts)
        self._day.set(f"{dt.day:02d}")
        self._month.set(f"{dt.month:02d}")
        self._year.set(str(dt.year))


# ---------------------------------------------------------------------------
# Group Dialogs
# ---------------------------------------------------------------------------


class NewGroupDialog(tk.Toplevel):
    """
    Create a new group. Password and salt are generated randomly —
    no manual password entry needed. Members join via QR code.
    """

    def __init__(self, parent, default_name=""):
        super().__init__(parent)
        self.title("New Group")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.result: dict | None = None
        self._build(default_name)
        self.wait_window()

    def _build(self, default_name):
        from currency import SUPPORTED_CURRENCIES

        pad = {"padx": 28}
        _lbl(self, "NEW GROUP", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(24, 4), **pad)
        _lbl(
            self,
            "Password and key are generated automatically.\n"
            "Share the QR code with members after creating the group.",
            fg=FG_DIM,
            font=FONT_SMALL,
            justify="left",
        ).pack(anchor="w", **pad)
        _div(self).pack(fill="x", padx=28, pady=10)
        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack(fill="x")

        _lbl(frm, "GROUP NAME", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._name_var = tk.StringVar(value=default_name)
        tk.Entry(
            frm,
            textvariable=self._name_var,
            font=FONT,
            bg=PANEL,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=6,
        ).pack(fill="x", pady=(2, 8))

        _lbl(frm, "GROUP CURRENCY", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._currency = tk.StringVar(value="EUR")
        _combobox(frm, self._currency, SUPPORTED_CURRENCIES, width=10).pack(anchor="w", pady=(2, 8))

        btn_row = tk.Frame(self, bg=BG, padx=28, pady=20)
        btn_row.pack(fill="x")
        _ghost(btn_row, "Cancel", self.destroy).pack(side="right", padx=(6, 0))
        _btn(btn_row, "CREATE", self._confirm).pack(side="right")

    def _confirm(self):
        name = self._name_var.get().strip()
        if not name:
            mb.showerror("Error", "Group name is required.", parent=self)
            return
        import uuid as _uuid

        from crypto import generate_group_key as _gk

        self.result = {
            "group_name": name,
            "group_key": _gk(),
            "group_topic": str(_uuid.uuid4()),
            "group_currency": self._currency.get(),
        }
        self.destroy()


class GroupSelectDialog(tk.Toplevel):
    def __init__(self, parent, groups: dict, last_group: str):
        super().__init__(parent)
        self.title("Select group")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.groups = groups
        self.result: dict | None = None
        self._build(last_group)
        self.wait_window()

    def _build(self, last_group):
        pad = {"padx": 28}
        _lbl(self, "SELECT GROUP", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(24, 4), **pad)
        _div(self).pack(fill="x", padx=28, pady=10)
        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack(fill="x")

        if self.groups:
            _lbl(frm, "KNOWN GROUPS", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
            self._selected = tk.StringVar(
                value=last_group if last_group in self.groups else next(iter(self.groups))
            )
            inner = tk.Frame(frm, bg=BORDER, padx=1, pady=1)
            inner.pack(fill="x", pady=(2, 12))
            content = tk.Frame(inner, bg=BG)
            content.pack(fill="x")
            for name, info in self.groups.items():
                row = tk.Frame(content, bg=BG)
                row.pack(fill="x")
                tk.Radiobutton(
                    row,
                    text=f"  {name}",
                    variable=self._selected,
                    value=name,
                    bg=BG,
                    fg=FG,
                    selectcolor=BG,
                    activebackground=BG,
                    font=FONT,
                    anchor="w",
                ).pack(side="left", fill="x", expand=True)
                _lbl(
                    row, info.get("currency", "EUR"), fg=FG_DIM, font=FONT_SMALL, bg=BG, padx=8
                ).pack(side="right")
            btn_row = tk.Frame(self, bg=BG, padx=28)
            btn_row.pack(fill="x")
            _ghost(btn_row, "+ New group", self._new_group).pack(side="left")
            _ghost(btn_row, "Import QR", self._import_qr).pack(side="left", padx=6)
            _ghost(btn_row, "Remove", self._remove_group).pack(side="left", padx=6)
            _btn(btn_row, "OPEN", self._confirm).pack(side="right")
            tk.Frame(self, bg=BG, height=16).pack()
        else:
            self._selected = tk.StringVar(value="")
            _lbl(frm, "No groups yet.", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w", pady=(0, 12))
            _btn(frm, "+ Create / join group", self._new_group, width=28).pack(
                anchor="w", pady=(0, 8)
            )
            _ghost(frm, "📥 Import QR code (join existing group)", self._import_qr).pack(
                anchor="w", pady=(0, 8)
            )
            tk.Frame(self, bg=BG, height=16).pack()

    def _new_group(self):
        dlg = NewGroupDialog(self)
        if not dlg.result:
            return
        name = _unique_group_name(
            self.groups, dlg.result["group_name"], dlg.result.get("group_topic", "")
        )
        dlg.result["group_name"] = name
        self.groups[name] = {
            "key": dlg.result["group_key"].hex(),
            "topic": dlg.result.get("group_topic", ""),
            "currency": dlg.result["group_currency"],
        }
        self.result = dlg.result
        self._show_qr_after = True  # signal App to show QR
        self.destroy()

    def _import_qr(self):
        dlg = QRImportDialog(self)
        if not dlg.result:
            return
        r = dlg.result
        name = _unique_group_name(self.groups, r["name"], r["topic"])
        self.groups[name] = {
            "key": r["key"],
            "topic": r["topic"],
            "currency": r["currency"],
        }
        self.result = {
            "group_name": name,
            "group_key": bytes.fromhex(r["key"]),
            "group_topic": r["topic"],
            "group_currency": r["currency"],
        }
        self.destroy()

    def _remove_group(self):
        name = self._selected.get()
        if name and mb.askyesno(
            "Remove",
            f"Remove group '{name}' from the list?\n(Its data is kept)",
            parent=self,
        ):
            self.groups.pop(name, None)
            self.result = {"_removed": name}
            self.destroy()

    def _confirm(self):
        name = self._selected.get()
        if not name or name not in self.groups:
            mb.showerror("Error", "No group selected.", parent=self)
            return
        info = self.groups[name]
        key_hex = info.get("key", "")
        if len(key_hex) != 64 or not info.get("topic"):
            mb.showerror(
                "Error",
                f"Group '{name}' was created by an old version and has no group key, "
                "so it can't be opened.\nPlease create a new group, or import the QR code "
                "of the current one.",
                parent=self,
            )
            return
        self.result = {
            "group_name": name,
            "group_key": bytes.fromhex(key_hex),
            "group_topic": info["topic"],
            "group_currency": info.get("currency", "EUR"),
        }
        self.destroy()


# ---------------------------------------------------------------------------
# Attachment Viewer
# ---------------------------------------------------------------------------


def AttachmentViewer(parent, sha256: str, filename: str):
    """
    Shows an attachment. Returns immediately if file is unavailable.
    Uses a function instead of a Toplevel subclass to avoid the
    tkinter _w attribute issue with early returns.
    """
    from storage import attachment_path

    path = attachment_path(sha256)
    if not path:
        mb.showerror("Not found", "The file is not available locally.", parent=parent)
        return
    # PDFs and non-image files: open with system viewer
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    is_image = ext in ("jpg", "jpeg", "png", "gif", "webp", "bmp")
    if not is_image:
        _open_ext(path)
        return
    # Images: show inline with Pillow, fallback to system viewer
    try:
        from PIL import Image, ImageTk

        win = tk.Toplevel(parent)
        win.title(filename)
        win.configure(bg=BG)
        win.grab_set()
        img = Image.open(path)
        img.thumbnail((800, 600))
        photo = ImageTk.PhotoImage(img)
        lbl = tk.Label(win, image=photo, bg=BG)
        lbl.image = photo  # type: ignore[attr-defined]  # keep ref alive, avoid GC
        lbl.pack(padx=10, pady=10)
        _lbl(win, filename, fg=FG_DIM, font=FONT_SMALL).pack(pady=(0, 10))
    except ImportError:
        _open_ext(path)


def _open_ext(path: str) -> None:
    """Opens a file with the system default application."""
    import subprocess
    import sys

    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.run(["open", path])
    else:
        subprocess.run(["xdg-open", path])


# ---------------------------------------------------------------------------
# QR code dialogs: show + import
# ---------------------------------------------------------------------------

# QR payload format (JSON, base64-encoded, v3 — see _encode_group_qr):
# {
#   "v": 3,                            # format version
#   "name": "Trip",                    # group name
#   "key": "a3f1...9b2e",               # 32-byte SecretBox key, 64 hex chars
#   "topic": "550e8400-...-446655440000",  # UUID v4, P2P routing topic
#   "currency": "EUR"                  # group currency
# }
# Encoded as base64(json) -> compact QR content


def _u(m):
    """Normalize a user row/object to (pubkey, name)."""
    if isinstance(m, sqlite3.Row):
        m = dict(m)
    if isinstance(m, dict):
        return m.get("public_key", ""), m.get("name", "?")
    return getattr(m, "pubkey", getattr(m, "public_key", "")), getattr(
        m, "display_name", getattr(m, "name", "?")
    )


def _encode_group_qr(name: str, group_key: bytes, topic: str, currency: str) -> str:
    """Encodes group info as a compact base64 JSON string (v3)."""
    import json as _json

    payload = _json.dumps(
        {
            "v": 3,
            "name": name,
            "key": group_key.hex(),
            "topic": topic,
            "currency": currency,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return base64.b64encode(payload.encode()).decode()


def _unique_group_name(groups: dict, name: str, topic: str) -> str:
    """
    The name under which a group is stored in the config. Groups are the same
    if their topic is; another group with that name must not be overwritten,
    since its key would be lost.
    """
    for existing, info in groups.items():
        if topic and info.get("topic") == topic:
            return existing
    unique, n = name, 2
    while unique in groups:
        unique = f"{name} ({n})"
        n += 1
    return unique


def _decode_group_qr(data: str) -> dict:
    """Decodes QR string. Raises ValueError for invalid data."""
    import json as _json

    try:
        # Try base64 first
        decoded = base64.b64decode(data.strip()).decode()
    except Exception:
        # Fallback: plain JSON
        decoded = data.strip()
    result = _json.loads(decoded)
    if result.get("v") != 3:
        raise ValueError(f"Unknown QR version: {result.get('v')}")
    for key in ("name", "key", "topic", "currency"):
        if key not in result:
            raise ValueError(f"Field '{key}' is missing in the QR code")
        if not isinstance(result[key], str) or not result[key].strip():
            raise ValueError(f"Field '{key}' is invalid in the QR code")
    if len(bytes.fromhex(result["key"])) != 32:
        raise ValueError("The group key must be 32 bytes long")
    return result


class QRShowDialog(tk.Toplevel):
    """
    Shows the group QR code.

    Prefers the 'qrcode' library for a real QR image.
    Fallback: base64 string to copy by hand.
    Second fallback: ASCII QR in the text field.
    """

    def __init__(self, parent, group_name: str, group_key: bytes, topic: str, currency: str):
        super().__init__(parent)
        self.title(f"QR code - {group_name}")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self._payload = _encode_group_qr(group_name, group_key, topic, currency)
        self._build(group_name, currency)
        self.wait_window()

    def _build(self, group_name: str, currency: str):
        pad = {"padx": 28}
        _lbl(self, "JOIN GROUP", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(20, 2), **pad)
        _lbl(
            self,
            f"{group_name}  ·  {currency}\nScan this QR code to join the group.",
            fg=FG_DIM,
            font=FONT_SMALL,
            justify="left",
        ).pack(anchor="w", **pad)
        _div(self).pack(fill="x", padx=28, pady=8)

        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack()

        # Try to render a QR image
        qr_shown = False

        # Attempt 1: qrcode + Pillow -> tkinter PhotoImage
        try:
            import qrcode
            from PIL import Image, ImageTk

            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=6,
                border=3,
            )
            qr.add_data(self._payload)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            img = img.resize((280, 280), Image.Resampling.NEAREST)
            photo = ImageTk.PhotoImage(img)
            lbl = tk.Label(frm, image=photo, bg=BG, relief="flat", bd=0)
            lbl.image = photo  # type: ignore[attr-defined]  # keep ref alive, avoid GC
            lbl.pack(pady=8)
            qr_shown = True
        except ImportError:
            pass

        # Versuch 2: qrcode ASCII-Art im Textfeld
        if not qr_shown:
            try:
                import qrcode

                qr = qrcode.QRCode(
                    version=None,
                    error_correction=qrcode.constants.ERROR_CORRECT_M,
                    box_size=1,
                    border=2,
                )
                qr.add_data(self._payload)
                qr.make(fit=True)
                import io

                f = io.StringIO()
                qr.print_ascii(out=f)
                ascii_qr = f.getvalue()
                txt = tk.Text(
                    frm,
                    bg="white",
                    fg="black",
                    font=("Courier New", 4),
                    width=60,
                    height=40,
                    relief="flat",
                    bd=0,
                    state="normal",
                )
                txt.insert("1.0", ascii_qr)
                txt.configure(state="disabled")
                txt.pack(pady=8)
                qr_shown = True
            except ImportError:
                pass

        if not qr_shown:
            # qrcode not installed -> show a hint
            _lbl(
                frm,
                "pip install qrcode[pil]\nfor QR image display",
                fg=AMBER,
                font=FONT_SMALL,
                bg=BG,
                justify="center",
            ).pack(pady=8)

        # Always: copyable string as fallback
        _lbl(frm, "JOIN CODE (copy & share)", fg=FG_DIM, font=FONT_SMALL, bg=BG).pack(
            anchor="w", pady=(8, 2)
        )
        txt_frame = tk.Frame(frm, bg=BORDER, padx=1, pady=1)
        txt_frame.pack(fill="x")
        payload_txt = tk.Text(
            txt_frame, bg=PANEL, fg=FG, font=FONT_MONO, height=4, wrap="word", relief="flat", bd=4
        )
        payload_txt.insert("1.0", self._payload)
        payload_txt.configure(state="disabled")
        payload_txt.pack(fill="x")

        btn_row = tk.Frame(self, bg=BG, padx=28, pady=16)
        btn_row.pack(fill="x")

        def _copy():
            self.clipboard_clear()
            self.clipboard_append(self._payload)
            _copy_btn.configure(text="Copied ✓")
            self.after(2000, lambda: _copy_btn.configure(text="Copy to clipboard"))

        _copy_btn = _ghost(btn_row, "Copy to clipboard", _copy)
        _copy_btn.pack(side="left")
        _btn(btn_row, "Close", self.destroy, bg=BORDER, fg=FG_MUTED).pack(side="right")


class QRImportDialog(tk.Toplevel):
    """
    Import the QR code of an existing group.

    Three ways to enter it:
      1. Paste the base64 string (always available)
      2. Camera scan via OpenCV (if cv2 is installed)
      3. Choose an image file and decode it with cv2
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.title("Join group via QR code")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.result: dict | None = None
        self._build()
        self.wait_window()

    def _build(self):
        pad = {"padx": 28}
        _lbl(self, "SCAN QR CODE", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(20, 2), **pad)
        _lbl(
            self, "Paste the group join code, or use camera / file.", fg=FG_DIM, font=FONT_SMALL
        ).pack(anchor="w", **pad)
        _div(self).pack(fill="x", padx=28, pady=8)

        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack(fill="x")

        _lbl(frm, "PASTE JOIN CODE", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._text = tk.Text(
            frm,
            bg=PANEL,
            fg=FG,
            font=FONT_MONO,
            height=5,
            wrap="word",
            insertbackground=GREEN,
            relief="flat",
            bd=6,
        )
        self._text.pack(fill="x", pady=(2, 8))

        # Status-Label
        self._status = _lbl(frm, "", fg=FG_DIM, font=FONT_SMALL, bg=BG)
        self._status.pack(anchor="w")

        btn_row = tk.Frame(self, bg=BG, padx=28, pady=12)
        btn_row.pack(fill="x")

        # Camera scan (only if cv2 is available)
        if importlib.util.find_spec("cv2") is not None:
            _ghost(btn_row, "📷 Scan camera", self._scan_camera).pack(side="left", padx=(0, 8))

        # Image file
        _ghost(btn_row, "🖼 Choose image", self._scan_file).pack(side="left", padx=(0, 8))
        _ghost(btn_row, "Cancel", self.destroy).pack(side="right", padx=(6, 0))
        _btn(btn_row, "Import", self._import_text).pack(side="right")

    def _set_status(self, msg: str, color: str = FG_MUTED):
        self._status.configure(text=msg, fg=color)
        self.update_idletasks()

    def _try_decode(self, data: str) -> bool:
        """Decodes and validates the QR payload. Returns True on success."""
        try:
            result = _decode_group_qr(data.strip())
            self._set_status(f"✓ Group found: {result['name']} ({result['currency']})", GREEN)
            self.result = result
            self.after(600, self.destroy)
            return True
        except Exception as e:
            self._set_status(f"Invalid: {e}", RED)
            return False

    def _import_text(self):
        data = self._text.get("1.0", "end").strip()
        if not data:
            self._set_status("No code entered.", RED)
            return
        self._try_decode(data)

    def _scan_camera(self):
        """OpenCV camera scan in a separate thread."""
        import threading

        self._set_status("Opening camera...", AMBER)
        threading.Thread(target=self._camera_thread, daemon=True).start()

    def _camera_thread(self):
        try:
            import cv2

            cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                self.after(0, lambda: self._set_status("Camera not found.", RED))
                return
            detector = cv2.QRCodeDetector()
            self.after(
                0,
                lambda: self._set_status(
                    "Camera active - hold QR code in front of camera...", AMBER
                ),
            )
            while True:
                ret, frame = cap.read()
                if not ret:
                    break
                data, _, _ = detector.detectAndDecode(frame)
                if data:
                    cap.release()
                    self.after(0, partial(self._try_decode, data))
                    return
                cv2.imshow("Scan QR code (ESC = cancel)", frame)
                if cv2.waitKey(1) & 0xFF == 27:  # ESC
                    break
            cap.release()
            cv2.destroyAllWindows()
            self.after(0, lambda: self._set_status("Scan cancelled.", FG_DIM))
        except Exception as e:
            self.after(0, partial(self._set_status, f"Camera error: {e}", RED))

    def _scan_file(self):
        """Reads a QR code from an image file."""
        path = fd.askopenfilename(
            title="Choose QR code image",
            filetypes=[
                ("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp"),
                ("All files", "*.*"),
            ],
            parent=self,
        )
        if not path:
            return
        try:
            import cv2

            img = cv2.imread(path)
            if img is None:
                self._set_status("Could not load image.", RED)
                return
            detector = cv2.QRCodeDetector()
            data, _, _ = detector.detectAndDecode(img)
            if data:
                self._try_decode(data)
            else:
                self._set_status("No QR code found in image.", RED)
        except ImportError:
            self._set_status(
                "cv2 (OpenCV) required for image scanning:\npip install opencv-python", AMBER
            )
        except Exception as e:
            self._set_status(f"Scan error: {e}", RED)


# ---------------------------------------------------------------------------
# Storage Setup Dialog
# ---------------------------------------------------------------------------


class StorageSetupDialog(tk.Toplevel):
    def __init__(self, parent, defaults: dict):
        super().__init__(parent)
        self.title("Set up storage location")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.result: dict | None = None
        self._build(defaults)
        self.wait_window()

    def _build(self, defaults):
        pad = {"padx": 28}
        _lbl(self, "STORAGE LOCATION", fg=GREEN, font=FONT_LARGE).pack(
            anchor="w", pady=(24, 4), **pad
        )
        _lbl(
            self,
            "Where should the database and attachments be stored?\n"
            "This can be changed later in settings.",
            fg=FG_DIM,
            font=FONT_SMALL,
            justify="left",
        ).pack(anchor="w", **pad)
        _div(self).pack(fill="x", padx=28, pady=10)
        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack(fill="x")

        def path_row(lbl_text, var, is_dir=False):
            _lbl(frm, lbl_text, fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
            row = tk.Frame(frm, bg=BG)
            row.pack(fill="x", pady=(2, 8))
            tk.Entry(
                row,
                textvariable=var,
                font=FONT_MONO,
                bg=PANEL,
                fg=FG,
                insertbackground=GREEN,
                relief="flat",
                bd=6,
            ).pack(side="left", fill="x", expand=True)

            def pick(v=var, d=is_dir):
                p = (
                    fd.askdirectory(title="Folder", parent=self)
                    if d
                    else fd.asksaveasfilename(
                        title="Database file",
                        parent=self,
                        defaultextension=".db",
                        filetypes=[("SQLite", "*.db"), ("All", "*.*")],
                        initialfile=Path(v.get()).name,
                        initialdir=Path(v.get()).resolve().parent,
                    )
                )
                if p:
                    v.set(p)

            _ghost(row, "…", pick).pack(side="left", padx=(6, 0))

        self._db_path = tk.StringVar(value=defaults.get("db_path", ""))
        self._att_dir = tk.StringVar(value=defaults.get("storage_dir", ""))
        path_row("DATABASE FILE (.db)", self._db_path)
        path_row("ATTACHMENT FOLDER", self._att_dir, is_dir=True)

        btn_row = tk.Frame(self, bg=BG, padx=28, pady=20)
        btn_row.pack(fill="x")
        _btn(btn_row, "NEXT", self._confirm).pack(side="right")

    def _confirm(self):
        db_path = self._db_path.get().strip()
        att_dir = self._att_dir.get().strip()
        if not db_path or not att_dir:
            mb.showerror("Error", "Both paths must be specified.", parent=self)
            return
        try:
            Path(db_path).resolve().parent.mkdir(parents=True, exist_ok=True)
            Path(att_dir).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            mb.showerror("Error", f"Could not create folder:\n{e}", parent=self)
            return
        self.result = {"db_path": db_path, "storage_dir": att_dir}
        self.destroy()


def _parse_number(text: str) -> float:
    """User input with "." or "," as decimal separator. ValueError if invalid."""
    value = float(text.strip().replace(",", "."))
    if not math.isfinite(value):
        raise ValueError(f"not a number: {text!r}")
    return value


# ---------------------------------------------------------------------------
# Expense Dialog
# ---------------------------------------------------------------------------


class ExpenseDialog(tk.Toplevel):
    def __init__(self, parent, members, own_pubkey, group_currency, rates, expense=None):
        super().__init__(parent)
        self.title("Edit expense" if expense else "New expense")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.members = members
        self.own_pubkey = own_pubkey
        self.group_currency = group_currency
        self.rates = rates
        self._expense = expense
        self.result: dict | None = None
        self._att_path: str | None = None
        self._att_data: bytes | None = None
        self._existing_att = getattr(expense, "attachment", None)
        self._build(expense)
        self.wait_window()

    def _build(self, exp):
        from currency import SUPPORTED_CURRENCIES
        from models import EXPENSE_CATEGORIES, from_minor

        pad = {"padx": 24}
        _lbl(self, "EDIT EXPENSE" if exp else "NEW EXPENSE", fg=GREEN, font=FONT_LARGE).pack(
            anchor="w", pady=(20, 2), **pad
        )
        _div(self).pack(fill="x", **pad)

        frm = tk.Frame(self, bg=BG, padx=24, pady=12)
        frm.pack(fill="x")

        # Description
        _lbl(frm, "DESCRIPTION", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._desc = tk.StringVar(value=exp.description if exp else "")
        tk.Entry(
            frm,
            textvariable=self._desc,
            font=FONT,
            bg=PANEL,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=6,
        ).pack(fill="x", pady=(2, 8))

        # Amount + currency
        _lbl(frm, "AMOUNT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        amt_row = tk.Frame(frm, bg=BG)
        amt_row.pack(fill="x", pady=(2, 2))

        default_amt = ""
        default_cur = self.group_currency
        if exp:
            if exp.original_amount and exp.original_currency:
                default_amt = str(from_minor(exp.original_amount, exp.original_currency))
                default_cur = exp.original_currency
            else:
                default_amt = str(from_minor(exp.amount, self.group_currency))

        self._amount = tk.StringVar(value=default_amt)
        self._input_currency = tk.StringVar(value=default_cur)
        tk.Entry(
            amt_row,
            textvariable=self._amount,
            font=FONT,
            bg=PANEL,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=6,
            width=14,
        ).pack(side="left")
        _combobox(amt_row, self._input_currency, SUPPORTED_CURRENCIES, width=8).pack(
            side="left", padx=6
        )

        self._conv_label = _lbl(frm, "", fg=AMBER, font=FONT_SMALL, bg=BG)
        self._conv_label.pack(anchor="w", pady=(2, 8))

        def _update_preview(*_):
            from currency import format_rate
            from models import format_amount

            ic = self._input_currency.get()
            total = self._total()
            try:
                _parse_number(self._amount.get())
            except ValueError:
                ic = self.group_currency  # nothing to convert yet
            if ic == self.group_currency:
                self._conv_label.configure(text="")
            elif total is not None:
                self._conv_label.configure(
                    text=f"= {format_amount(total, self.group_currency)} {self.group_currency}  "
                    f"({format_rate(ic, self.group_currency, self.rates)})",
                    fg=AMBER,
                )
            else:
                self._conv_label.configure(
                    text=f"⚠ rate {ic}->{self.group_currency} not available", fg=RED
                )

        self._amount.trace_add("write", _update_preview)
        self._input_currency.trace_add("write", _update_preview)
        _update_preview()

        # Date
        _lbl(frm, "DATE", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        initial_ts = (exp.expense_date or exp.timestamp) if exp else int(time.time())
        self._date_picker = DatePickerFrame(frm, initial_ts=initial_ts, bg=BG)
        self._date_picker.pack(anchor="w", pady=(2, 8))

        # Category
        _lbl(frm, "CATEGORY", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._category = tk.StringVar(value=getattr(exp, "category", "Other") if exp else "Other")
        _combobox(frm, self._category, EXPENSE_CATEGORIES, width=24).pack(anchor="w", pady=(2, 8))

        # Paid by
        _lbl(frm, "PAID BY", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._payer_var = tk.StringVar()
        payer_names = [_u(m)[1] for m in self.members]
        default_payer = next(
            (_u(m)[1] for m in self.members if _u(m)[0] == self.own_pubkey),
            payer_names[0] if payer_names else "",
        )
        if exp:
            default_payer = next(
                (_u(m)[1] for m in self.members if _u(m)[0] == exp.payer_key), default_payer
            )
        self._payer_var.set(default_payer)
        _combobox(frm, self._payer_var, payer_names).pack(fill="x", pady=(2, 8))

        # Split
        # When editing, infer the split from the existing amounts rather than
        # always resetting to "equal" — split mode itself isn't stored, only
        # the resulting per-debtor amounts, so "equal" (all shares within a
        # cent of each other, matching split_equally()'s remainder handling)
        # vs "custom" (prefilled with the exact existing amounts) is the best
        # we can recover.
        existing_debtor_keys: set | None = None
        existing_amounts: dict[str, int] = {}
        default_split_mode = "equal"
        if exp and exp.splits:
            existing_debtor_keys = {s.debtor_key for s in exp.splits}
            existing_amounts = {s.debtor_key: s.amount for s in exp.splits}
            values = list(existing_amounts.values())
            if max(values) - min(values) > 1:
                default_split_mode = "custom"

        _lbl(frm, "SPLIT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._split_mode = tk.StringVar(value=default_split_mode)
        mode_row = tk.Frame(frm, bg=BG)
        mode_row.pack(anchor="w")
        for val, txt in [("equal", "Equal"), ("custom", "Custom"), ("percent", "Percent %")]:
            tk.Radiobutton(
                mode_row,
                text=txt,
                variable=self._split_mode,
                value=val,
                bg=BG,
                fg=FG_MUTED,
                selectcolor=BG,
                activebackground=BG,
                activeforeground=FG,
                font=FONT_SMALL,
                command=self._update_splits,
            ).pack(side="left", padx=(0, 12))

        self._split_frame = tk.Frame(frm, bg=BG)
        self._split_frame.pack(fill="x", pady=4)
        self._remaining_label = _lbl(frm, "", fg=FG_DIM, font=FONT_SMALL, bg=BG)
        self._remaining_label.pack(anchor="w")
        self._member_vars: dict[str, tk.BooleanVar] = {}
        self._amount_vars: dict[str, tk.StringVar] = {}
        self._percent_vars: dict[str, tk.StringVar] = {}
        self._split_widgets: list = []
        for m in self.members:
            _pk, _nm = _u(m)
            selected = _pk in existing_debtor_keys if existing_debtor_keys is not None else True
            self._member_vars[_pk] = tk.BooleanVar(value=selected)
            prefill_amount = (
                str(from_minor(existing_amounts[_pk], self.group_currency))
                if _pk in existing_amounts
                else ""
            )
            self._amount_vars[_pk] = tk.StringVar(value=prefill_amount)
            self._percent_vars[_pk] = tk.StringVar(value="")
            self._member_vars[_pk].trace_add("write", self._update_remaining)
            self._amount_vars[_pk].trace_add("write", self._update_remaining)
        self._amount.trace_add("write", self._update_remaining)
        self._input_currency.trace_add("write", self._update_remaining)
        self._update_splits()

        # Attachment
        _div(frm).pack(fill="x", pady=8)
        _lbl(frm, "ATTACHMENT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        att_row = tk.Frame(frm, bg=BG)
        att_row.pack(fill="x", pady=(2, 4))
        self._att_label = _lbl(
            att_row,
            f"📎 {self._existing_att.filename} ({self._existing_att.size_str()})"
            if self._existing_att
            else "No attachment",
            fg=BLUE if self._existing_att else FG_DIM,
            font=FONT_SMALL,
            bg=BG,
        )
        self._att_label.pack(side="left")
        _ghost(att_row, "Choose file", self._pick_file).pack(side="left", padx=8)
        if self._existing_att:
            _ghost(att_row, "Remove", self._remove_att).pack(side="left")

        btn_row = tk.Frame(self, bg=BG, padx=24, pady=16)
        btn_row.pack(fill="x")
        _ghost(btn_row, "Cancel", self.destroy).pack(side="right", padx=(6, 0))
        _btn(btn_row, "Save", self._save).pack(side="right")

    def _total(self) -> int | None:
        """
        The entered amount in minor units of the group currency. None if it is
        invalid or there is no exchange rate.
        """
        from currency import convert
        from models import to_minor

        try:
            raw = _parse_number(self._amount.get())
        except ValueError:
            return None
        cur = self._input_currency.get()
        exp = self._expense
        if (
            exp
            and exp.original_amount
            and cur == exp.original_currency
            and to_minor(raw, cur) == exp.original_amount
        ):
            # Amount not edited: keep the rate of back then, or fixing a typo
            # in the description would change what everybody owes.
            return exp.amount
        converted = convert(raw, cur, self.group_currency, self.rates)
        return None if converted is None else to_minor(converted, self.group_currency)

    def _custom_amounts(self) -> dict[str, int]:
        """Entered shares of the selected members. ValueError if one is invalid."""
        from models import to_minor

        amounts = {}
        for m in self.members:
            pk = _u(m)[0]
            if self._member_vars[pk].get():
                share = _parse_number(self._amount_vars[pk].get())
                if share < 0:
                    raise ValueError("negative share")
                amounts[pk] = to_minor(share, self.group_currency)
        return amounts

    def _update_remaining(self, *_):
        """Shows how much of the total the custom shares leave undistributed."""
        from models import format_amount

        text, color = "", FG_DIM
        total = self._total()
        if self._split_mode.get() == "custom" and total is not None:
            try:
                rest = total - sum(self._custom_amounts().values())
            except ValueError:
                text = "Enter a share for every selected member."
            else:
                word = "Too much" if rest < 0 else "Remaining"
                text = f"{word}: {format_amount(abs(rest), self.group_currency)} "
                text += self.group_currency
                color = AMBER if rest else GREEN
        self._remaining_label.configure(text=text, fg=color)

    def _update_splits(self):
        for w in self._split_widgets:
            w.destroy()
        self._split_widgets.clear()
        mode = self._split_mode.get()
        for m in self.members:
            row = tk.Frame(self._split_frame, bg=BG)
            row.pack(fill="x", pady=1)
            self._split_widgets.append(row)
            _pk, _nm = _u(m)
            tk.Checkbutton(
                row,
                text=_nm,
                variable=self._member_vars[_pk],
                bg=BG,
                fg=FG,
                selectcolor=BG,
                activebackground=BG,
                activeforeground=FG,
                font=FONT,
                width=18,
                anchor="w",
            ).pack(side="left")
            if mode == "custom":
                tk.Entry(
                    row,
                    textvariable=self._amount_vars[_pk],
                    font=FONT,
                    bg=PANEL,
                    fg=FG,
                    insertbackground=GREEN,
                    relief="flat",
                    bd=4,
                    width=10,
                ).pack(side="left", padx=6)
                _lbl(row, self.group_currency, fg=FG_DIM, font=FONT_SMALL, bg=BG).pack(side="left")
            elif mode == "percent":
                e = tk.Entry(
                    row,
                    textvariable=self._percent_vars[_pk],
                    font=FONT,
                    bg=PANEL,
                    fg=FG,
                    insertbackground=GREEN,
                    relief="flat",
                    bd=4,
                    width=6,
                )
                e.pack(side="left", padx=6)
                _lbl(row, "%", fg=FG_DIM, font=FONT_SMALL, bg=BG).pack(side="left")
                # Live preview of the absolute amount
                preview = _lbl(row, "", fg=FG_DIM, font=FONT_SMALL, bg=BG)
                preview.pack(side="left", padx=(4, 0))

                def _upd_prev(*_, pv=preview, pk=_pk):
                    from models import format_amount

                    try:
                        pct = _parse_number(self._percent_vars[pk].get())
                        share = round((self._total() or 0) * pct / 100)
                        pv.configure(
                            text=f"= {format_amount(share, self.group_currency)} "
                            f"{self.group_currency}"
                        )
                    except ValueError:
                        pv.configure(text="")

                self._percent_vars[_pk].trace_add("write", _upd_prev)
                self._amount.trace_add("write", _upd_prev)
        self._update_remaining()

    def _pick_file(self):
        path = fd.askopenfilename(
            title="Choose attachment",
            filetypes=[
                ("Images & PDFs", "*.jpg *.jpeg *.png *.gif *.webp *.pdf"),
                ("All files", "*.*"),
            ],
            parent=self,
        )
        if not path:
            return
        with Path(path).open("rb") as f:
            self._att_data = f.read()
        self._att_path = path
        self._existing_att = None
        fname = Path(path).name
        sz = len(self._att_data)
        self._att_label.configure(
            text=f"📎 {fname} ({sz / 1024:.1f} KB)" if sz >= 1024 else f"📎 {fname} ({sz} B)",
            fg=BLUE,
        )

    def _remove_att(self):
        self._att_path = self._att_data = self._existing_att = None
        self._att_label.configure(text="No attachment", fg=FG_DIM)

    def _save(self):
        from crypto import hash_bytes, mime_type_from_path
        from models import format_amount, to_minor
        from storage import save_attachment_file

        desc = self._desc.get().strip()
        if not desc:
            mb.showerror("Error", "Description is required.", parent=self)
            return
        try:
            raw_amount = _parse_number(self._amount.get())
            if raw_amount <= 0:
                raise ValueError
        except ValueError:
            mb.showerror("Error", "Invalid amount.", parent=self)
            return

        input_cur = self._input_currency.get()
        original_amount = original_currency = None
        total = self._total()
        if total is None:
            if not mb.askyesno(
                "Rate missing",
                f"No rate for {input_cur}->{self.group_currency}.\nUse amount unchanged?",
                parent=self,
            ):
                return
            amount = to_minor(raw_amount, self.group_currency)
        else:
            amount = total
            if input_cur != self.group_currency:
                original_amount = to_minor(raw_amount, input_cur)
                original_currency = input_cur
        if amount <= 0:
            mb.showerror("Error", "Amount is too small.", parent=self)
            return

        payer = next((m for m in self.members if _u(m)[1] == self._payer_var.get()), None)
        if not payer:
            mb.showerror("Error", "Payer not found.", parent=self)
            return

        selected = [m for m in self.members if self._member_vars[_u(m)[0]].get()]
        if not selected:
            mb.showerror("Error", "Select at least one member.", parent=self)
            return

        mode = self._split_mode.get()
        debtor_keys = [_u(m)[0] for m in selected]
        split_percentages = None
        split_custom_amounts = None
        if mode == "percent":
            try:
                pcts = {
                    _u(m)[0]: _parse_number(self._percent_vars[_u(m)[0]].get()) for m in selected
                }
                total_pct = sum(pcts.values())
                if total_pct <= 0 or min(pcts.values()) < 0:
                    raise ValueError("0% or negative")
                if abs(total_pct - 100) > 0.01 and not mb.askyesno(
                    "Sum != 100%",
                    f"Percentages sum to {total_pct:.1f}%,\nnot 100%. Split proportionally?",
                    parent=self,
                ):
                    return
            except ValueError:
                mb.showerror("Error", "Percentages are invalid.", parent=self)
                return
            split_percentages = pcts
        elif mode == "custom":
            try:
                split_custom_amounts = self._custom_amounts()
            except ValueError:
                mb.showerror("Error", "Individual amounts are invalid.", parent=self)
                return
            shares = sum(split_custom_amounts.values())
            if shares != amount:
                cur = self.group_currency
                mb.showerror(
                    "Error",
                    f"The individual amounts add up to {format_amount(shares, cur)} {cur}, "
                    f"but the expense is {format_amount(amount, cur)} {cur}.",
                    parent=self,
                )
                return

        # The expense doesn't exist yet (no id), so we can't build a real
        # Attachment record here — that happens in App._build_attachment()
        # once the expense id is known. New file bytes are content-addressed
        # by sha256, so they can be written to disk right away regardless.
        new_attachment = None
        existing_attachment = None
        if self._att_data and self._att_path:
            sha = hash_bytes(self._att_data)
            save_attachment_file(self._att_data, sha)
            new_attachment = {
                "sha256": sha,
                "filename": Path(self._att_path).name,
                "size": len(self._att_data),
                "mime": mime_type_from_path(self._att_path),
            }
        elif self._existing_att:
            existing_attachment = self._existing_att

        self.result = {
            "description": desc,
            "amount": amount,
            "currency": self.group_currency,
            "payer_key": _u(payer)[0],
            "category": self._category.get(),
            "expense_date": self._date_picker.get_date(),
            "new_attachment": new_attachment,
            "existing_attachment": existing_attachment,
            "original_amount": original_amount,
            "original_currency": original_currency,
            "debtor_keys": debtor_keys,
            "split_mode": mode,
            "split_percentages": split_percentages,
            "split_custom_amounts": split_custom_amounts,
        }
        self.destroy()


# ---------------------------------------------------------------------------
# Settlement Dialog
# ---------------------------------------------------------------------------


class SettlementDialog(tk.Toplevel):
    """Dialog to record a payment between members."""

    def __init__(
        self, parent, members, own_pubkey, group_currency, rates, prefill: dict | None = None
    ):
        super().__init__(parent)
        self.title("Record payment")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.members = members
        self.own_pubkey = own_pubkey
        self.group_currency = group_currency
        self.rates = rates
        self.result: dict | None = None
        self._build(prefill or {})
        self.wait_window()

    def _build(self, prefill):
        from currency import SUPPORTED_CURRENCIES
        from models import from_minor

        pad = {"padx": 24}
        _lbl(self, "RECORD PAYMENT", fg=PURPLE, font=FONT_LARGE).pack(
            anchor="w", pady=(20, 2), **pad
        )
        _lbl(self, "Who paid whom, and how much?", fg=FG_DIM, font=FONT_SMALL).pack(
            anchor="w", **pad
        )
        _div(self).pack(fill="x", **pad, pady=4)

        frm = tk.Frame(self, bg=BG, padx=24, pady=12)
        frm.pack(fill="x")

        member_names = [_u(m)[1] for m in self.members]
        default_from = next(
            (
                _u(m)[1]
                for m in self.members
                if _u(m)[0] == prefill.get("from_key", self.own_pubkey)
            ),
            member_names[0] if member_names else "",
        )
        other_names = [n for n in member_names if n != default_from]
        default_to = next(
            (_u(m)[1] for m in self.members if _u(m)[0] == prefill.get("to_key", "")),
            other_names[-1] if other_names else (member_names[0] if member_names else ""),
        )

        _lbl(frm, "FROM (who paid)", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._from_var = tk.StringVar(value=default_from)
        _combobox(frm, self._from_var, member_names).pack(fill="x", pady=(2, 8))

        _lbl(frm, "TO (who received)", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._to_var = tk.StringVar(value=default_to)
        _combobox(frm, self._to_var, member_names).pack(fill="x", pady=(2, 8))

        # Amount + currency
        _lbl(frm, "AMOUNT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        amt_row = tk.Frame(frm, bg=BG)
        amt_row.pack(fill="x", pady=(2, 2))
        prefill_amount = prefill.get("amount")
        default_amt = str(from_minor(prefill_amount, self.group_currency)) if prefill_amount else ""
        self._amount = tk.StringVar(value=default_amt)
        self._input_currency = tk.StringVar(value=self.group_currency)
        tk.Entry(
            amt_row,
            textvariable=self._amount,
            font=FONT,
            bg=PANEL,
            fg=FG,
            insertbackground=PURPLE,
            relief="flat",
            bd=6,
            width=14,
        ).pack(side="left")
        _combobox(amt_row, self._input_currency, SUPPORTED_CURRENCIES, width=8).pack(
            side="left", padx=6
        )

        self._conv_label = _lbl(frm, "", fg=AMBER, font=FONT_SMALL, bg=BG)
        self._conv_label.pack(anchor="w", pady=(2, 8))

        def _preview(*_):
            from currency import convert, format_rate
            from models import format_amount, to_minor

            try:
                amt = _parse_number(self._amount.get())
            except ValueError:
                self._conv_label.configure(text="")
                return
            ic = self._input_currency.get()
            if ic == self.group_currency:
                self._conv_label.configure(text="")
                return
            c = convert(amt, ic, self.group_currency, self.rates)
            if c is not None:
                self._conv_label.configure(
                    text=f"= {format_amount(to_minor(c, self.group_currency), self.group_currency)}"
                    f" {self.group_currency}  "
                    f"({format_rate(ic, self.group_currency, self.rates)})",
                    fg=AMBER,
                )
            else:
                self._conv_label.configure(
                    text=f"⚠ rate {ic}->{self.group_currency} not available", fg=RED
                )

        self._amount.trace_add("write", _preview)
        self._input_currency.trace_add("write", _preview)

        # Date
        _lbl(frm, "DATE", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._date_picker = DatePickerFrame(frm, initial_ts=int(time.time()), bg=BG)
        self._date_picker.pack(anchor="w", pady=(2, 8))

        # Note
        _lbl(frm, "NOTE (optional)", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._note = tk.StringVar()
        tk.Entry(
            frm,
            textvariable=self._note,
            font=FONT,
            bg=PANEL,
            fg=FG,
            insertbackground=PURPLE,
            relief="flat",
            bd=6,
        ).pack(fill="x", pady=(2, 8))

        btn_row = tk.Frame(self, bg=BG, padx=24, pady=16)
        btn_row.pack(fill="x")
        _ghost(btn_row, "Cancel", self.destroy).pack(side="right", padx=(6, 0))
        _btn(btn_row, "Save", self._save, bg=PURPLE).pack(side="right")

    def _save(self):
        from currency import convert
        from models import to_minor

        frm_name = self._from_var.get()
        to_name = self._to_var.get()
        if frm_name == to_name:
            mb.showerror("Error", "From and To must be different.", parent=self)
            return

        frm_m = next((m for m in self.members if _u(m)[1] == frm_name), None)
        to_m = next((m for m in self.members if _u(m)[1] == to_name), None)
        if not frm_m or not to_m:
            mb.showerror("Error", "Member not found.", parent=self)
            return

        try:
            raw = _parse_number(self._amount.get())
            if raw <= 0:
                raise ValueError
        except ValueError:
            mb.showerror("Error", "Invalid amount.", parent=self)
            return

        input_cur = self._input_currency.get()
        orig_amount = orig_currency = None
        if input_cur != self.group_currency:
            converted = convert(raw, input_cur, self.group_currency, self.rates)
            if converted is None:
                if not mb.askyesno(
                    "Rate missing",
                    f"No rate for {input_cur}->{self.group_currency}.\nUse amount unchanged?",
                    parent=self,
                ):
                    return
                amount = raw
            else:
                orig_amount, orig_currency = raw, input_cur
                amount = converted
        else:
            amount = raw

        amount = to_minor(amount, self.group_currency)
        if orig_amount is not None and orig_currency:
            orig_amount = to_minor(orig_amount, orig_currency)
        if amount <= 0:
            mb.showerror("Error", "Amount is too small.", parent=self)
            return

        self.result = {
            "from_key": _u(frm_m)[0],
            "to_key": _u(to_m)[0],
            "amount": amount,
            "currency": self.group_currency,
            "settlement_date": self._date_picker.get_date(),
            "note": self._note.get().strip(),
            "original_amount": orig_amount,
            "original_currency": orig_currency,
        }
        self.destroy()


# ---------------------------------------------------------------------------
# Charts Window
# ---------------------------------------------------------------------------


class ChartsWindow(tk.Toplevel):
    """
    Four charts in one window:
      1. Expenses by category (bars)
      2. Balance per person (bars, positive/negative)
      3. Cumulative expenses over time (line chart)
      4. Balance history per person (line chart)

    Uses matplotlib with the TkAgg backend.
    Without matplotlib: shows how to install it.
    """

    def __init__(self, parent, expenses, settlements, members, group_currency, own_pubkey):
        super().__init__(parent)
        self.title(f"Charts - {group_currency}")
        self.configure(bg=BG)
        self.geometry("900x640")

        try:
            import matplotlib

            matplotlib.use("TkAgg")
            from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
            from matplotlib.figure import Figure
        except ImportError:
            _lbl(self, "matplotlib not installed.", fg=RED, font=FONT_BOLD).pack(pady=20)
            _lbl(self, "pip install matplotlib", fg=FG_DIM, font=FONT_MONO).pack()
            return

        pk_to_name = {_u(m)[0]: _u(m)[1] for m in members}

        def name(pk):
            return pk_to_name.get(pk, pk[:8] + "…")

        from models import format_amount, from_minor

        def major(minor):
            """Amounts are stored in cents; the axes show euros."""
            return from_minor(minor, group_currency)

        # Colors matching the app theme
        DARK = "#111318"
        PANEL_ = "#191c24"
        FG_ = "#dde2ee"
        DIM_ = "#5a6080"
        COLS = [
            "#2ecc8f",
            "#4d9de0",
            "#e0a03a",
            "#e05c6a",
            "#a78bfa",
            "#5dcaa5",
            "#f09595",
            "#fac775",
            "#85b7eb",
            "#ed93b1",
        ]

        fig = Figure(figsize=(13, 9.5), facecolor=DARK, tight_layout=True)
        fig.patch.set_facecolor(DARK)

        def style_ax(ax, title):
            ax.set_facecolor(PANEL_)
            ax.set_title(title, color=FG_, fontsize=11, pad=8)
            ax.tick_params(colors=DIM_, labelsize=9)
            for spine in ax.spines.values():
                spine.set_edgecolor("#252a36")
            ax.title.set_fontsize(10)

        # ── 1. Expenses by category ───────────────────────────────
        ax1 = fig.add_subplot(3, 2, 1)
        style_ax(ax1, "Expenses by Category")
        from collections import defaultdict

        by_cat: dict[str, int] = defaultdict(int)
        for e in expenses:
            by_cat[e.category] += e.amount
        if by_cat:
            cats = list(by_cat.keys())
            vals = [major(by_cat[c]) for c in cats]
            colors = [COLS[i % len(COLS)] for i in range(len(cats))]
            bars = ax1.barh(cats, vals, color=colors, height=0.6)
            ax1.margins(x=0.2)  # room for the amounts
            ax1.set_xlabel(group_currency, color=DIM_, fontsize=9)
            ax1.xaxis.label.set_color(DIM_)
            for bar, val in zip(bars, by_cat.values(), strict=True):
                ax1.text(
                    bar.get_width() + max(vals) * 0.01,
                    bar.get_y() + bar.get_height() / 2,
                    format_amount(val, group_currency),
                    va="center",
                    color=FG_,
                    fontsize=8,
                )
        else:
            ax1.text(
                0.5, 0.5, "No data", transform=ax1.transAxes, ha="center", va="center", color=DIM_
            )

        # ── 2. Balance per person ──────────────────────────────────────
        ax2 = fig.add_subplot(3, 2, 2)
        style_ax(ax2, "Balance per Person")
        from ledger import compute_balances

        balances = compute_balances(expenses, settlements)
        if balances:
            sorted_b = sorted(balances.items(), key=lambda x: x[1])
            pks = [name(pk) for pk, _ in sorted_b]
            bals = [major(b) for _, b in sorted_b]
            bar_colors = [COLS[0] if b >= 0 else "#e05c6a" for b in bals]
            ax2.barh(pks, bals, color=bar_colors, height=0.6)
            ax2.margins(x=0.25)
            ax2.axvline(0, color=DIM_, linewidth=0.8, linestyle="--")
            ax2.set_xlabel(group_currency, color=DIM_, fontsize=9)
            for i, (b, (_pk, minor)) in enumerate(zip(bals, sorted_b, strict=True)):
                ax2.text(
                    b
                    + (
                        max(abs(v) for v in bals) * 0.02
                        if b >= 0
                        else -max(abs(v) for v in bals) * 0.02
                    ),
                    i,
                    ("+" if minor > 0 else "") + format_amount(minor, group_currency),
                    va="center",
                    ha="left" if b >= 0 else "right",
                    color=FG_,
                    fontsize=8,
                )
        else:
            ax2.text(
                0.5, 0.5, "No data", transform=ax2.transAxes, ha="center", va="center", color=DIM_
            )

        # -- 3. Cumulative expenses over time ─────────────────────────
        ax3 = fig.add_subplot(3, 1, 2)
        style_ax(ax3, "Cumulative Expenses over Time")
        if expenses:
            import datetime

            sorted_exp = sorted(expenses, key=lambda e: e.display_date())
            dates: Any = [datetime.datetime.fromtimestamp(e.display_date()) for e in sorted_exp]
            cumsum = []
            total = 0
            for e in sorted_exp:
                total += e.amount
                cumsum.append(major(total))
            ax3.plot(dates, cumsum, color=COLS[0], linewidth=2)
            ax3.fill_between(dates, cumsum, alpha=0.15, color=COLS[0])
            ax3.set_ylabel(group_currency, color=DIM_, fontsize=9)
            ax3.yaxis.label.set_color(DIM_)
            # Category markers
            cat_colors = {}
            for i, cat in enumerate({e.category for e in sorted_exp}):
                cat_colors[cat] = COLS[i % len(COLS)]
            for e, d, cs in zip(sorted_exp, dates, cumsum, strict=True):
                ax3.scatter([d], [cs], color=cat_colors.get(e.category, DIM_), s=30, zorder=5)
            # Legend
            from matplotlib.patches import Patch

            legend_elements = [Patch(facecolor=c, label=cat) for cat, c in cat_colors.items()]
            ax3.legend(
                handles=legend_elements,
                facecolor=PANEL_,
                edgecolor=DIM_,
                labelcolor=FG_,
                fontsize=8,
                loc="upper left",
            )
            fig.autofmt_xdate(rotation=30, ha="right")
        else:
            ax3.text(
                0.5, 0.5, "No data", transform=ax3.transAxes, ha="center", va="center", color=DIM_
            )

        # ── 4. Balance history per person ─────────────────────────────
        ax4 = fig.add_subplot(3, 1, 3)
        style_ax(ax4, "Balance History per Person over Time")
        if expenses:
            import datetime

            from ledger import compute_balances

            # Sort all events (expenses + settlements) by time
            all_events = []
            for e in expenses:
                all_events.append((e.display_date(), "expense", e))
            for s in settlements:
                all_events.append((s.display_date(), "settlement", s))
            all_events.sort(key=lambda x: x[0])
            # Compute the balance step by step
            running_exp, running_set = [], []
            pk_series: dict[str, list[float]] = {_u(m)[0]: [] for m in members}
            ts_series: Any = []
            for ts, etype, obj in all_events:
                if etype == "expense":
                    running_exp.append(obj)
                else:
                    running_set.append(obj)
                running = compute_balances(running_exp, running_set)
                ts_series.append(datetime.datetime.fromtimestamp(ts))
                for m in members:
                    pk_series[_u(m)[0]].append(major(running.get(_u(m)[0], 0)))
            if ts_series:
                for i, m in enumerate(members):
                    series = pk_series[_u(m)[0]]
                    col = COLS[i % len(COLS)]
                    ax4.plot(ts_series, series, color=col, linewidth=1.8, label=name(_u(m)[0]))
                    ax4.fill_between(ts_series, series, alpha=0.08, color=col)
                ax4.axhline(0, color=DIM_, linewidth=0.8, linestyle="--")
                ax4.set_ylabel(group_currency, color=DIM_, fontsize=9)
                ax4.yaxis.label.set_color(DIM_)
                ax4.legend(facecolor=PANEL_, edgecolor=DIM_, labelcolor=FG_, fontsize=8, loc="best")
                fig.autofmt_xdate(rotation=30, ha="right")
        else:
            ax4.text(
                0.5, 0.5, "No data", transform=ax4.transAxes, ha="center", va="center", color=DIM_
            )

        canvas = FigureCanvasTkAgg(fig, master=self)
        canvas.draw()
        canvas.get_tk_widget().pack(fill="both", expand=True, padx=4, pady=4)

        btn_row = tk.Frame(self, bg=BG)
        btn_row.pack(fill="x", pady=6)

        def save_png():
            import tkinter.filedialog as fd2

            path = fd2.asksaveasfilename(
                title="Save charts",
                defaultextension=".png",
                filetypes=[("PNG", "*.png"), ("All", "*.*")],
                parent=self,
            )
            if path:
                fig.savefig(path, facecolor=DARK, dpi=150)
                mb.showinfo("Saved", f"Charts saved:\n{path}", parent=self)

        _ghost(btn_row, "Save as PNG", save_png).pack(side="right", padx=12)


# ---------------------------------------------------------------------------
# Export Dialog
# ---------------------------------------------------------------------------


class ExportDialog(tk.Toplevel):
    """
    Exports expenses and payments as CSV or PDF.
    CSV: stdlib, no extra dependencies.
    PDF: fpdf2 (pip install fpdf2). Without it: CSV only.
    """

    def __init__(self, parent, expenses, settlements, members, group_currency, group_name):
        super().__init__(parent)
        self.title("Export")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.expenses = expenses
        self.settlements = settlements
        self.members = members
        self.currency = group_currency
        self.group_name = group_name
        self.pk_to_name = {_u(m)[0]: _u(m)[1] for m in members}
        self._build()
        self.wait_window()

    def _member_name(self, pk):
        return self.pk_to_name.get(pk, pk[:8] + "…")

    def _build(self):
        pad = {"padx": 28}
        _lbl(self, "EXPORT", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(20, 2), **pad)
        _div(self).pack(fill="x", padx=28, pady=8)

        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack(fill="x")

        _lbl(frm, "CONTENT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        self._incl_exp = tk.BooleanVar(value=True)
        self._incl_set = tk.BooleanVar(value=True)
        self._incl_debt = tk.BooleanVar(value=True)
        for var, txt in [
            (self._incl_exp, "Expenses"),
            (self._incl_set, "Payments"),
            (self._incl_debt, "Debt summary"),
        ]:
            tk.Checkbutton(
                frm,
                text=txt,
                variable=var,
                bg=BG,
                fg=FG,
                selectcolor=BG,
                activebackground=BG,
                activeforeground=FG,
                font=FONT,
            ).pack(anchor="w")

        _div(frm).pack(fill="x", pady=10)
        _lbl(frm, "FORMAT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")

        btn_row = tk.Frame(frm, bg=BG)
        btn_row.pack(fill="x", pady=6)
        _btn(btn_row, "Export CSV", self._export_csv, width=18).pack(side="left", padx=(0, 8))
        _btn(btn_row, "Export PDF", self._export_pdf, bg=BLUE, width=18).pack(side="left")

        _lbl(frm, "PDF requires: pip install fpdf2", fg=FG_DIM, font=FONT_SMALL).pack(
            anchor="w", pady=(4, 0)
        )

        tk.Frame(self, bg=BG, height=16).pack()

    def _export_csv(self):
        import csv
        import tkinter.filedialog as fd2

        from models import format_amount

        path = fd2.asksaveasfilename(
            title="Save CSV",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("All", "*.*")],
            parent=self,
        )
        if not path:
            return
        with Path(path).open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if self._incl_exp.get():
                w.writerow(
                    [
                        "Type",
                        "Date",
                        "Description",
                        "Category",
                        "Amount",
                        "Currency",
                        "Paid by",
                        "Splits",
                        "Original amount",
                        "Original currency",
                    ]
                )
                for e in sorted(self.expenses, key=lambda x: x.display_date()):
                    splits = "; ".join(
                        f"{self._member_name(s.debtor_key)}:"
                        f"{format_amount(s.amount, self.currency)}"
                        for s in e.splits
                    )
                    original = (
                        format_amount(e.original_amount, e.original_currency)
                        if e.original_amount and e.original_currency
                        else ""
                    )
                    w.writerow(
                        [
                            "Expense",
                            time.strftime("%Y-%m-%d", time.localtime(e.display_date())),
                            e.description,
                            e.category,
                            format_amount(e.amount, self.currency),
                            self.currency,
                            self._member_name(e.payer_key),
                            splits,
                            original,
                            e.original_currency or "",
                        ]
                    )
            if self._incl_set.get():
                w.writerow([])
                w.writerow(["Type", "Date", "From", "To", "Amount", "Currency", "Note"])
                for s in sorted(self.settlements, key=lambda x: x.display_date()):
                    w.writerow(
                        [
                            "Payment",
                            time.strftime("%Y-%m-%d", time.localtime(s.display_date())),
                            self._member_name(s.from_key),
                            self._member_name(s.to_key),
                            format_amount(s.amount, self.currency),
                            self.currency,
                            s.note or "",
                        ]
                    )
            if self._incl_debt.get():
                from ledger import compute_balances, compute_settlements

                w.writerow([])
                w.writerow(["Debt summary", "", "", "", "", "", ""])
                w.writerow(["From", "To", "Amount", "Currency", "% of total"])
                _total = sum(e.amount for e in self.expenses) or 1
                balances = compute_balances(self.expenses, self.settlements)
                for debt in compute_settlements(balances):
                    pct = debt.amount / _total * 100
                    w.writerow(
                        [
                            self._member_name(debt.debtor),
                            self._member_name(debt.creditor),
                            format_amount(debt.amount, self.currency),
                            self.currency,
                            f"{pct:.1f}%",
                        ]
                    )
        mb.showinfo("Exported", "CSV saved: " + path, parent=self)

    def _export_pdf(self):
        import tkinter.filedialog as fd2

        from models import format_amount

        try:
            from fpdf import FPDF
        except ImportError:
            mb.showerror(
                "fpdf2 missing",
                "Please install:\npip install fpdf2\n\nAlternative: export CSV.",
                parent=self,
            )
            return

        path = fd2.asksaveasfilename(
            title="Save PDF",
            defaultextension=".pdf",
            filetypes=[("PDF", "*.pdf"), ("All", "*.*")],
            parent=self,
        )
        if not path:
            return

        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()

        # The built-in PDF fonts only know Western European characters. Use
        # the Unicode font that comes with matplotlib (needed for the charts).
        font, ellipsis = "Helvetica", "..."
        cmap: Any = {}
        with contextlib.suppress(ImportError, OSError):
            import matplotlib

            fonts = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
            pdf.add_font("DejaVu", "", fonts / "DejaVuSans.ttf")
            pdf.add_font("DejaVu", "B", fonts / "DejaVuSans-Bold.ttf")
            font, ellipsis = "DejaVu", "…"
            cmap = getattr(pdf.fonts["dejavu"], "cmap", {})

        def printable(text):
            """One line of text; characters the font lacks (some emoji, CJK) become "?"."""
            chars = []
            for ch in " ".join(str(text).split()):
                if ch in "\u200d\ufe0e\ufe0f":  # invisible parts of emoji
                    continue
                known = ord(ch) in cmap if font == "DejaVu" else ord(ch) < 256
                chars.append(ch if known else "?")
            return "".join(chars)

        def fit(text, width):
            """Shortens text to the width of its column in the current font."""
            text = printable(text)
            room = width - 2 * pdf.c_margin
            if pdf.get_string_width(text) <= room:
                return text
            while text and pdf.get_string_width(text + ellipsis) > room:
                text = text[:-1]
            return text.rstrip() + ellipsis

        # Title
        pdf.set_font(font, "B", 16)
        pdf.set_text_color(0, 0, 0)
        pdf.cell(
            0, 10, fit(f"SplitP2P - {self.group_name}", pdf.epw), new_x="LMARGIN", new_y="NEXT"
        )
        pdf.set_font(font, "", 9)
        pdf.set_text_color(100, 100, 100)
        pdf.cell(
            0,
            6,
            f"Exported {time.strftime('%Y-%m-%d %H:%M')}  | Currency: {self.currency}",
            new_x="LMARGIN",
            new_y="NEXT",
        )
        pdf.ln(4)

        def section(title):
            pdf.set_font(font, "B", 11)
            pdf.set_text_color(30, 158, 117)
            pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
            pdf.line(pdf.get_x(), pdf.get_y(), pdf.get_x() + pdf.epw, pdf.get_y())
            pdf.ln(2)

        def row(widths, *cells, bold=False, color=(0, 0, 0)):
            pdf.set_font(font, "B" if bold else "", 8)
            pdf.set_text_color(*color)
            for txt, w in zip(cells, widths, strict=True):
                pdf.cell(w, 6, fit(txt, w), border=0)
            pdf.ln()
            pdf.set_text_color(0, 0, 0)

        if self._incl_exp.get() and self.expenses:
            section("Expenses")
            widths: tuple[int, ...] = (22, 52, 30, 34, 32, 20)  # mm
            row(
                widths,
                "Date",
                "Description",
                "Category",
                "Amount",
                "Paid by",
                "% of total",
                bold=True,
                color=(80, 80, 80),
            )
            _exp_total = sum(e.amount for e in self.expenses) or 1
            for e in sorted(self.expenses, key=lambda x: x.display_date()):
                pct = e.amount / _exp_total * 100
                row(
                    widths,
                    time.strftime("%Y-%m-%d", time.localtime(e.display_date())),
                    e.description,
                    e.category,
                    f"{format_amount(e.amount, self.currency)} {self.currency}",
                    self._member_name(e.payer_key),
                    f"{pct:.1f}%",
                )
            total = sum(e.amount for e in self.expenses)
            pdf.set_font(font, "B", 9)
            pdf.cell(
                0,
                6,
                f"Total: {format_amount(total, self.currency)} {self.currency}",
                new_x="LMARGIN",
                new_y="NEXT",
            )
            pdf.ln(4)

        if self._incl_set.get() and self.settlements:
            section("Recorded payments")
            widths = (22, 40, 40, 34, 54)  # mm
            row(widths, "Date", "From", "To", "Amount", "Note", bold=True, color=(80, 80, 80))
            for s in sorted(self.settlements, key=lambda x: x.display_date()):
                row(
                    widths,
                    time.strftime("%Y-%m-%d", time.localtime(s.display_date())),
                    self._member_name(s.from_key),
                    self._member_name(s.to_key),
                    f"{format_amount(s.amount, self.currency)} {self.currency}",
                    s.note or "",
                )
            pdf.ln(4)

        if self._incl_debt.get():
            from ledger import compute_balances, compute_settlements

            balances = compute_balances(self.expenses, self.settlements)
            debts = compute_settlements(balances)
            _exp_total = sum(e.amount for e in self.expenses) or 1

            # Balance per person with % share of total
            section("Balance per person")
            widths = (56, 38, 38, 38, 20)  # mm
            row(
                widths,
                "Person",
                "Net balance",
                "Paid",
                "Owes",
                "% of total",
                bold=True,
                color=(80, 80, 80),
            )
            for m in self.members:
                paid = sum(
                    e.amount for e in self.expenses if e.payer_key == _u(m)[0] and not e.is_deleted
                )
                owes = sum(
                    s.amount
                    for e in self.expenses
                    if not e.is_deleted
                    for s in e.splits
                    if s.debtor_key == _u(m)[0]
                )
                net = balances.get(_u(m)[0], 0)
                pct = paid / _exp_total * 100
                sign = "+" if net >= 0 else ""
                row(
                    widths,
                    _u(m)[1],
                    f"{sign}{format_amount(net, self.currency)} {self.currency}",
                    format_amount(paid, self.currency),
                    format_amount(owes, self.currency),
                    f"{pct:.1f}%",
                )
            pdf.ln(4)

            # Open debts
            section("Open debts")
            widths = (60, 10, 60, 40, 20)  # mm
            if debts:
                for d in debts:
                    pct = d.amount / _exp_total * 100
                    row(
                        widths,
                        self._member_name(d.debtor),
                        "->",
                        self._member_name(d.creditor),
                        f"{format_amount(d.amount, self.currency)} {self.currency}",
                        f"{pct:.1f}%",
                    )
            else:
                pdf.set_font(font, "", 9)
                pdf.cell(0, 6, "All settled.", new_x="LMARGIN", new_y="NEXT")

        pdf.output(path)
        mb.showinfo("Exported", "PDF saved:\n" + path, parent=self)


# ---------------------------------------------------------------------------
# Activity Log Window
# ---------------------------------------------------------------------------


class ActivityLogWindow(tk.Toplevel):
    """
    Shows all group changes in chronological order.

    Sources:
      1. Persistent events  - reconstructed from expenses + settlements
         (who added/edited/deleted what and when)
      2. Runtime events     - P2P sync, peer connections, received files
         (current session only, not persisted)

    The window can stay open; new runtime entries are
    added live via append().
    """

    # Color per level
    LEVEL_COLOR: ClassVar[dict[str, str]] = {
        "info": "#2ecc8f",  # green  - own actions
        "sync": "#4d9de0",  # blue   - P2P sync
        "net": "#a78bfa",  # purple - network events
        "warn": "#e0a03a",  # amber  - warnings
        "recv": "#5dcaa5",  # teal   - received changes
        "comment": "#e05c6a",  # red    - comments
        "syscmt": "#ba7517",  # amber  - system/auto comments
    }

    def __init__(
        self,
        parent,
        expenses,
        settlements,
        members,
        runtime_log,
        group_currency,
        own_pubkey,
        db=None,
        group_key=b"",
    ):
        super().__init__(parent)
        self.title("Activity Log")
        self.configure(bg=BG)
        self.geometry("820x600")
        self.minsize(640, 420)

        self._own_pubkey = own_pubkey
        self._currency = group_currency
        self._pk_to_name = {_u(m)[0]: _u(m)[1] for m in members}
        self._db = db
        self._group_key = group_key

        self._build_chrome()
        self._populate(expenses, settlements, runtime_log)

    def _member_name(self, pk: str) -> str:
        return self._pk_to_name.get(pk, pk[:10] + "…")

    # ── UI ──────────────────────────────────────────────────────────

    def _build_chrome(self):
        # Header
        hdr = tk.Frame(self, bg=PANEL, height=46)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        _lbl(hdr, "ACTIVITY LOG", fg=GREEN, font=FONT_BOLD, bg=PANEL).pack(
            side="left", padx=14, pady=12
        )

        # Level filter buttons
        filter_row = tk.Frame(hdr, bg=PANEL)
        filter_row.pack(side="right", padx=8)
        self._filter_var = tk.StringVar(value="all")
        for val, label in [
            ("all", "All"),
            ("info", "Actions"),
            ("sync", "Sync"),
            ("net", "Network"),
            ("comment", "Comments"),
        ]:
            tk.Radiobutton(
                filter_row,
                text=label,
                variable=self._filter_var,
                value=val,
                command=self._apply_filter,
                bg=PANEL,
                fg=FG_MUTED,
                selectcolor=PANEL,
                activebackground=PANEL,
                activeforeground=FG,
                font=FONT_SMALL,
            ).pack(side="left", padx=4)

        _div(self).pack(fill="x")

        # Search bar
        search_bar = tk.Frame(self, bg=PANEL, pady=5)
        search_bar.pack(fill="x")
        _lbl(search_bar, "🔍", fg=FG_DIM, font=FONT, bg=PANEL, padx=8).pack(side="left")
        self._search_var = tk.StringVar()
        tk.Entry(
            search_bar,
            textvariable=self._search_var,
            font=FONT,
            bg=BORDER,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=4,
            width=30,
        ).pack(side="left")
        self._search_var.trace_add("write", lambda *_: self._apply_filter())
        self._count_lbl = _lbl(search_bar, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._count_lbl.pack(side="right", padx=10)
        _ghost(search_bar, "✕", self._clear_search).pack(side="right")
        _div(self).pack(fill="x")

        # Scrollable log list
        container = tk.Frame(self, bg=BG)
        container.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(container, bg=BG, highlightthickness=0)
        sb = tk.Scrollbar(
            container, orient="vertical", command=self._canvas.yview, bg=PANEL, troughcolor=BG
        )
        self._canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)
        self._inner = tk.Frame(self._canvas, bg=BG)
        self._win = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")
        self._inner.bind(
            "<Configure>", lambda e: self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        )
        self._canvas.bind(
            "<Configure>", lambda e: self._canvas.itemconfig(self._win, width=e.width)
        )
        self._canvas.bind_all(
            "<MouseWheel>", lambda e: self._canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        )

        # Status bar
        status = tk.Frame(self, bg=PANEL, height=32)
        status.pack(fill="x", side="bottom")
        status.pack_propagate(False)
        self._status_lbl = _lbl(status, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._status_lbl.pack(side="left", padx=12, pady=6)
        _ghost(status, "Export TXT", self._export_txt).pack(side="right", padx=8)

    # ── Prepare data ───────────────────────────────────────────

    def _populate(self, expenses, settlements, runtime_log):
        """Combines all entries: persisted + runtime."""
        from models import format_amount

        def money(minor):
            return f"{format_amount(minor, self._currency)} {self._currency}"

        self._all_entries: list[tuple[int, str, str]] = []  # (ts, level, msg)

        # Reconstruct from expenses
        for e in expenses:
            who = self._member_name(e.author_pubkey)
            is_own = e.author_pubkey == self._own_pubkey
            lvl = "info" if is_own else "recv"
            self._all_entries.append(
                (
                    e.timestamp,
                    lvl,
                    f"Expense {'added' if not e.is_deleted else 'deleted'}: "
                    f"'{e.description}'  {money(e.amount)}  "
                    f"[{e.category}]  by {who}",
                )
            )

        # Reconstruct from settlements
        for s in settlements:
            is_own = s.from_key == self._own_pubkey
            lvl = "info" if is_own else "recv"
            self._all_entries.append(
                (
                    s.timestamp,
                    lvl,
                    f"Payment recorded: {self._member_name(s.from_key)} -> "
                    f"{self._member_name(s.to_key)}  {money(s.amount)}"
                    + ('  "' + s.note + '"' if s.note else ""),
                )
            )

        # Comments (user + system) from DB
        if self._db is not None:
            from storage import get_comments

            for e in expenses:
                for c in get_comments(self._db, e.id):
                    is_system = c["kind"] == "system"
                    is_own = c["author_pubkey"] == self._own_pubkey
                    who = "" if is_system else f"{self._member_name(c['author_pubkey'])}: "
                    lvl = "syscmt" if is_system else ("comment" if is_own else "recv")
                    self._all_entries.append(
                        (c["timestamp"], lvl, f"[{e.description[:30]}] {who}{c['comment']}")
                    )

        # Runtime entries (P2P events of this session)
        for ts, lvl, msg in runtime_log:
            self._all_entries.append((ts, lvl, msg))

        # Sort chronologically (newest first)
        self._all_entries.sort(key=lambda x: x[0], reverse=True)

        self._status_lbl.configure(text=f"{len(self._all_entries)} entries total")
        self._render_all()

    def _render_all(self):
        """Re-renders all entries with current filter applied."""
        for w in self._inner.winfo_children():
            w.destroy()

        query = self._search_var.get().lower().strip()
        level = self._filter_var.get()

        shown = 0
        for ts, lvl, msg in self._all_entries:
            if level != "all" and lvl != level:
                continue
            if query and query not in msg.lower():
                continue
            self._render_row(ts, lvl, msg)
            shown += 1

        total = len(self._all_entries)
        self._count_lbl.configure(text=f"{shown} of {total}" if shown < total else "")

        if shown == 0:
            _lbl(
                self._inner, "No entries." if total else "No activity yet.", fg=FG_DIM, font=FONT
            ).pack(pady=30)

        # Scroll to top
        self._canvas.update_idletasks()
        self._canvas.yview_moveto(0)

    def _render_row(self, ts: int, level: str, msg: str):
        color = self.LEVEL_COLOR.get(level, FG_MUTED)
        ts_str = time.strftime("%Y-%m-%d  %H:%M:%S", time.localtime(ts))
        query = self._search_var.get().lower().strip()

        row = tk.Frame(self._inner, bg=PANEL, padx=12, pady=7)
        row.pack(fill="x", pady=1)

        # Colored level pill
        pill = tk.Frame(row, bg=color, width=4)
        pill.pack(side="left", fill="y", padx=(0, 10))

        content = tk.Frame(row, bg=PANEL)
        content.pack(side="left", fill="x", expand=True)

        # Timestamp + level badge
        meta = tk.Frame(content, bg=PANEL)
        meta.pack(fill="x")
        _lbl(meta, ts_str, fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")
        # Human-readable level label
        level_label = {
            "info": "ACTION",
            "recv": "RECEIVED",
            "sync": "SYNC",
            "net": "NETWORK",
            "warn": "WARN",
            "comment": "COMMENT",
            "syscmt": "SYSTEM",
        }.get(level, level.upper())
        _lbl(meta, level_label, fg=color, font=FONT_SMALL, bg=PANEL, padx=6).pack(side="left")

        # Message text — highlight search matches
        if query and query in msg.lower():
            # Split message around match and render with highlight
            msg_lower = msg.lower()
            idx = msg_lower.find(query)
            before = msg[:idx]
            match = msg[idx : idx + len(query)]
            after = msg[idx + len(query) :]
            msg_frame = tk.Frame(content, bg=PANEL)
            msg_frame.pack(anchor="w", pady=(2, 0))
            if before:
                _lbl(msg_frame, before, fg=FG, font=FONT_SMALL, bg=PANEL).pack(side="left")
            _lbl(msg_frame, match, fg=BG, font=FONT_BOLD, bg=AMBER).pack(side="left")
            if after:
                _lbl(msg_frame, after, fg=FG, font=FONT_SMALL, bg=PANEL).pack(side="left")
        else:
            _lbl(
                content, msg, fg=FG, font=FONT_SMALL, bg=PANEL, wraplength=640, justify="left"
            ).pack(anchor="w", pady=(2, 0))

        _div(self._inner).pack(fill="x")

    # -- Live update --

    def append(self, ts: int, level: str, msg: str) -> None:
        """Adds a new entry live (thread-safe via Tk.after)."""
        self._all_entries.insert(0, (ts, level, msg))
        if len(self._all_entries) > 500:
            self._all_entries.pop()
        self._status_lbl.configure(text=f"{len(self._all_entries)} entries total")
        # Only re-render if no active filter would hide this entry
        query = self._search_var.get().strip()
        flvl = self._filter_var.get()
        if not query and (flvl == "all" or flvl == level):
            self._render_row(ts, level, msg)

    # -- Filter / search --

    def _apply_filter(self):
        self._render_all()

    def _clear_search(self):
        self._search_var.set("")
        self._filter_var.set("all")

    # -- Export --

    def _export_txt(self):
        path = fd.asksaveasfilename(
            title="Export log",
            defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("All", "*.*")],
            parent=self,
        )
        if not path:
            return
        with Path(path).open("w", encoding="utf-8") as f:
            f.write("SplitP2P - Activity Log\n")
            f.write(f"Exported: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("=" * 60 + "\n\n")
            for ts, lvl, msg in self._all_entries:
                ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
                f.write(f"[{ts_str}] [{lvl.upper():4s}]  {msg}\n")
        mb.showinfo("Exported", "Log saved:\n" + path, parent=self)


class App(tk.Tk):
    SYNCING = "Syncing..."
    _refresh_job: str | None = None  # pending _schedule_refresh() timer
    # Set by _init_identity() before anything uses them
    _db: sqlite3.Connection
    _own_key: "SigningKey"
    # Set by the "Connect to peer" dialog, gets the error ("" = connected)
    _on_connect_result: Callable[[str], None] | None = None

    def __init__(self):
        super().__init__()
        self.withdraw()
        self.title("SplitP2P")
        self.configure(bg=BG)
        self.geometry("1020x720")
        self.minsize(760, 520)

        self._own_pubkey = ""
        self._own_name = ""
        self._group_name = ""
        self._group_key = b""  # 32-byte SecretBox key
        self._group_topic = ""  # UUID, P2P routing topic
        self._group_id = ""  # = group_topic, used as PK in group_info
        self._group_currency = "EUR"
        self._lamport_clock = 0  # local Lamport clock
        # Ledger cache: only recompute balances + settlements when needed
        self._ledger_cache_key = None
        self._cached_balances = {}
        self._cached_debts = []
        self._rates: dict = {}
        self._network: P2PNetwork | None = None
        self._pending_downloads: set[str] = set()
        # Activity log (in-memory, max 500 entries)
        self._log: list[tuple[int, str, str]] = []  # (ts, level, msg)
        self._log_window = None
        # Search / filter
        self._search_text = tk.StringVar()
        self._filter_cat = tk.StringVar(value="All")
        self._filter_member = tk.StringVar(value="All")

        self._build_ui()
        self._init_identity()

    # ── UI ──────────────────────────────────────────────────────────

    def _build_ui(self):
        self._build_header()
        paned = tk.PanedWindow(self, orient="horizontal", bg=BORDER, sashwidth=1, sashrelief="flat")
        paned.pack(fill="both", expand=True)
        self._build_sidebar(paned)
        self._build_main(paned)

    def _build_header(self):
        hdr = tk.Frame(self, bg=PANEL, height=52)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        _lbl(hdr, "SplitP2P", fg=GREEN, font=("Segoe UI", 14, "bold"), bg=PANEL).pack(
            side="left", padx=16, pady=12
        )
        self._group_badge = _lbl(hdr, "", fg=AMBER, font=FONT_BOLD, bg=PANEL)
        self._group_badge.pack(side="left", padx=4)
        self._identity_label = _lbl(hdr, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._identity_label.pack(side="left", padx=4)

        net_f = tk.Frame(hdr, bg=PANEL)
        net_f.pack(side="left", padx=12)
        self._net_dot = _lbl(net_f, "●", fg=FG_DIM, font=("Segoe UI", 9), bg=PANEL)
        self._net_dot.pack(side="left")
        self._net_label = _lbl(net_f, "offline", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._net_label.pack(side="left", padx=(3, 0))

        _ghost(hdr, "⚙ Settings", self._open_settings).pack(side="right", padx=8)
        _ghost(hdr, "🔑 Switch group", self._switch_group).pack(side="right", padx=4)
        _ghost(hdr, "📤 Show QR", self._show_qr).pack(side="right", padx=4)
        _ghost(hdr, "📥 Import QR", self._import_qr).pack(side="right", padx=4)
        _ghost(hdr, "🔗 Connect peer", self._manual_connect).pack(side="right", padx=4)

    def _build_sidebar(self, paned):
        sb = tk.Frame(paned, bg=PANEL, width=250)
        sb.pack_propagate(False)
        paned.add(sb, minsize=200)

        _lbl(sb, "MEMBERS", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14, pady=8).pack(fill="x")
        _div(sb).pack(fill="x")
        self._members_frame = tk.Frame(sb, bg=PANEL)
        self._members_frame.pack(fill="x", padx=12, pady=6)

        _div(sb).pack(fill="x", pady=8)
        _lbl(sb, "MY BALANCE", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14).pack(fill="x")
        self._balance_frame = tk.Frame(sb, bg=PANEL)
        self._balance_frame.pack(fill="x", padx=12, pady=6)

        _div(sb).pack(fill="x", pady=8)

        debt_hdr = tk.Frame(sb, bg=PANEL)
        debt_hdr.pack(fill="x")
        _lbl(debt_hdr, "OPEN DEBTS", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14).pack(
            side="left"
        )
        _ghost(debt_hdr, "+ Payment", self._record_settlement).pack(side="right", padx=6)
        self._debt_frame = tk.Frame(sb, bg=PANEL)
        self._debt_frame.pack(fill="x", padx=12, pady=6)

        _div(sb).pack(fill="x", pady=8)
        _lbl(sb, "EXCHANGE RATES", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14).pack(fill="x")
        self._rates_frame = tk.Frame(sb, bg=PANEL)
        self._rates_frame.pack(fill="x", padx=12, pady=4)
        self._rates_age_label = _lbl(sb, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14)
        self._rates_age_label.pack(fill="x")
        _btn(
            sb,
            "↻ Refresh",
            self._manual_refresh_rates,
            bg=BORDER,
            fg=FG_MUTED,
            font=FONT_SMALL,
            width=20,
        ).pack(padx=12, pady=4)

        _div(sb).pack(fill="x", pady=8)
        _lbl(sb, "P2P SYNC", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14).pack(fill="x")
        self._sync_label = _lbl(sb, "no sync", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14)
        self._sync_label.pack(fill="x")
        _btn(
            sb,
            "⟳ Fetch history",
            self._manual_history_sync,
            bg=BORDER,
            fg=FG_MUTED,
            font=FONT_SMALL,
            width=20,
        ).pack(padx=12, pady=4)

    def _build_main(self, paned):
        main = tk.Frame(paned, bg=BG)
        paned.add(main, minsize=500)

        toolbar = tk.Frame(main, bg=PANEL)
        toolbar.pack(fill="x")
        _lbl(
            toolbar, "EXPENSES & PAYMENTS", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=16, pady=10
        ).pack(side="left")
        _ghost(toolbar, "📋 Log", self._open_log).pack(side="right", padx=4, pady=6)
        _ghost(toolbar, "📊 Charts", self._open_charts).pack(side="right", padx=4, pady=6)
        _ghost(toolbar, "⬇ Export", self._open_export).pack(side="right", padx=4, pady=6)
        _ghost(toolbar, "+ Payment", self._record_settlement).pack(side="right", padx=4, pady=6)
        _btn(toolbar, "+ Expense", self._add_expense).pack(side="right", padx=8, pady=6)
        _div(main).pack(fill="x")

        # ── Search row ────────────────────────────────────────────
        search_bar = tk.Frame(main, bg=PANEL, pady=5)
        search_bar.pack(fill="x")
        _lbl(search_bar, "🔍", fg=FG_DIM, font=FONT, bg=PANEL, padx=8).pack(side="left")
        tk.Entry(
            search_bar,
            textvariable=self._search_text,
            font=FONT,
            bg=BORDER,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=4,
            width=22,
        ).pack(side="left", padx=(0, 10))
        self._search_text.trace_add("write", lambda *_: self._apply_filters())

        _lbl(search_bar, "Category:", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")
        from models import EXPENSE_CATEGORIES

        cat_cb = _combobox(search_bar, self._filter_cat, ["All", *EXPENSE_CATEGORIES], width=16)
        cat_cb.pack(side="left", padx=(2, 10))
        self._filter_cat.trace_add("write", lambda *_: self._apply_filters())

        _lbl(search_bar, "Member:", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")
        self._member_filter_cb = _combobox(search_bar, self._filter_member, ["All"], width=14)
        self._member_filter_cb.pack(side="left", padx=(2, 10))
        self._filter_member.trace_add("write", lambda *_: self._apply_filters())

        _ghost(search_bar, "✕ Reset", self._reset_filters).pack(side="left")
        self._result_count = _lbl(search_bar, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._result_count.pack(side="right", padx=10)
        _div(main).pack(fill="x")

        container = tk.Frame(main, bg=BG)
        container.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(container, bg=BG, highlightthickness=0)
        sb2 = tk.Scrollbar(
            container, orient="vertical", command=self._canvas.yview, bg=PANEL, troughcolor=BG
        )
        self._canvas.configure(yscrollcommand=sb2.set)
        sb2.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)
        self._event_list = tk.Frame(self._canvas, bg=BG)
        self._win = self._canvas.create_window((0, 0), window=self._event_list, anchor="nw")
        self._event_list.bind(
            "<Configure>", lambda e: self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        )
        self._canvas.bind(
            "<Configure>", lambda e: self._canvas.itemconfig(self._win, width=e.width)
        )
        self._canvas.bind_all(
            "<MouseWheel>", lambda e: self._canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        )

        self._statusbar = tk.Frame(main, bg=PANEL, height=36)
        self._statusbar.pack(fill="x", side="bottom")
        self._statusbar.pack_propagate(False)
        self._total_label = _lbl(self._statusbar, "", fg=FG_MUTED, font=FONT_SMALL, bg=PANEL)
        self._total_label.pack(side="right", padx=16, pady=8)
        self._rates_status = _lbl(self._statusbar, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._rates_status.pack(side="left", padx=16, pady=8)

    # -- Identity & group --

    def _restore_lamport_clock(self) -> None:
        """
        Loads the highest known Lamport clock from the DB and sets the
        local counter to that value. Called once after a group is opened.

        Without this, after a restart the local clock would start at 0,
        and new entries would have lamport_clock=1 - lower than many
        existing DB entries, causing them to lose every CRDT merge.
        """
        try:
            from storage import get_max_lamport_clock

            stored_max = get_max_lamport_clock(self._db, self._group_id)
            if stored_max > self._lamport_clock:
                self._lamport_clock = stored_max
                import logging as _log

                _log.getLogger(__name__).info("Lamport clock restored from DB: %d", stored_max)
        except Exception as e:
            import logging as _log

            _log.getLogger(__name__).warning("Could not restore Lamport clock: %s", e)

    def _next_lamport(self, received: int = 0) -> int:
        """Next Lamport timestamp: local = max(local, received) + 1."""
        self._lamport_clock = max(self._lamport_clock, received) + 1
        return self._lamport_clock

    def _get_cached_ledger(
        self,
        expenses: list,
        settlements: list,
    ) -> tuple:
        """
        Returns (balances, debts).
        Only recomputes when the cache key has changed.
        """
        from ledger import compute_balances, compute_settlements, ledger_cache_key

        key = ledger_cache_key(expenses, settlements)
        if key != self._ledger_cache_key:
            self._cached_balances = compute_balances(expenses, settlements)
            self._cached_debts = compute_settlements(self._cached_balances)
            self._ledger_cache_key = key
            # Log the cache miss (debug level only)
            import logging as _log

            _log.getLogger(__name__).debug(
                "Ledger cache miss: %d expenses + %d settlements", len(expenses), len(settlements)
            )
        return self._cached_balances, self._cached_debts

    @staticmethod
    def _default_paths() -> dict:
        home = Path.home()
        base = (
            home / "AppData" / "Local" / "SplitP2P"
            if os.name == "nt"
            else home / ".local" / "share" / "SplitP2P"
        )
        return {
            "db_path": str(base / "splitp2p.db"),
            "storage_dir": str(base / "attachments"),
        }

    def _init_identity(self):
        from config_manager import ConfigManager
        from crypto import (
            generate_private_key,
            get_public_key_hex,
            private_key_from_bytes,
            private_key_to_bytes,
        )
        from storage import init_db, set_paths

        self._cfg = ConfigManager("SplitP2P", "config.json")

        defaults = self._default_paths()
        db_path = self._cfg.get("db_path", defaults["db_path"])
        storage_dir = self._cfg.get("storage_dir", defaults["storage_dir"])

        if not self._cfg.has_key("db_path"):
            dlg = StorageSetupDialog(self, {"db_path": db_path, "storage_dir": storage_dir})
            if dlg.result:
                db_path = dlg.result["db_path"]
                storage_dir = dlg.result["storage_dir"]
            self._cfg.set("db_path", db_path)
            self._cfg.set("storage_dir", storage_dir)
            self._cfg.save()

        set_paths(db_path, storage_dir)
        self._db = init_db()

        raw = self._cfg.get("private_key_hex")
        if raw:
            self._own_key = private_key_from_bytes(bytes.fromhex(raw))
        else:
            self._own_key = generate_private_key()
            self._cfg.set("private_key_hex", private_key_to_bytes(self._own_key).hex())
            self._cfg.save()

        self._own_pubkey = get_public_key_hex(self._own_key)
        self._own_name = self._cfg.get("display_name", "")

        if not self._own_name:
            self._open_settings(first_run=True)
        else:
            self._do_group_select()

    def _do_group_select(self):
        groups = self._cfg.get("groups", {})
        last = self._cfg.get("last_group", "")
        dlg = GroupSelectDialog(self, groups, last)
        if not dlg.result:
            self.quit()
            return
        if dlg.result.get("_removed"):
            groups.pop(dlg.result["_removed"], None)
            self._cfg.set("groups", groups)
            self._cfg.save()
            self._do_group_select()
            return

        self._group_name = dlg.result["group_name"]
        self._group_currency = dlg.result["group_currency"]
        self._group_key = dlg.result["group_key"]
        self._group_topic = dlg.result["group_topic"]
        self._group_id = self._group_topic
        groups[self._group_name] = {
            "key": self._group_key.hex(),
            "topic": self._group_topic,
            "currency": self._group_currency,
        }
        self._cfg.set("groups", groups)
        self._cfg.set("last_group", self._group_name)
        self._cfg.save()

        self._group_badge.configure(text=f"[{self._group_name}  ·  {self._group_currency}]")
        self._identity_label.configure(text=f"{self._own_name}  ·  {self._own_pubkey[:12]}…")
        if self._db and self._group_id and self._group_key:
            from storage import save_group_info

            save_group_info(
                self._db, self._group_id, self._group_name, self._group_currency, self._group_key
            )

        self._save_own_user()

        self.deiconify()
        self._load_rates_async()
        # Restore Lamport clock from DB so new entries always
        # have a higher clock than anything already stored.
        self._restore_lamport_clock()
        self._start_network()
        self._refresh()
        # Auto-show QR code when a new group was just created
        if getattr(dlg, "result", None) and getattr(dlg, "_show_qr_after", False):
            self.after(500, self._show_qr)

    def _switch_group(self):
        self.withdraw()
        self._group_key = b""
        self._group_topic = ""
        self._group_id = ""
        self._rates = {}
        self._stop_network()
        self._do_group_select()

    def _show_qr(self):
        """Shows the QR code of the current group."""
        if not self._group_name or not self._group_key:
            mb.showinfo("No group", "Please open a group first.", parent=self)
            return
        QRShowDialog(
            self, self._group_name, self._group_key, self._group_topic, self._group_currency
        )

    def _import_qr(self):
        """Reads the QR code of another group."""
        dlg = QRImportDialog(self)
        if not dlg.result:
            return
        r = dlg.result
        groups = self._cfg.get("groups", {})
        name = _unique_group_name(groups, r["name"], r["topic"])
        groups[name] = {
            "key": r["key"],
            "topic": r["topic"],
            "currency": r["currency"],
        }
        self._cfg.set("groups", groups)
        self._cfg.save()
        mb.showinfo(
            "Group imported",
            f"Group '{name}' was imported.\nUse 'Switch group' to open it.",
            parent=self,
        )

    def _manual_connect(self):
        """
        Opens a dialog to manually connect to a peer by entering
        their multiaddr or just IP:port.  Useful when mDNS does not
        work (e.g. different subnets, VMs, VPN).

        The same dialog shows the address to enter on the other device.
        """
        if not self._network or not self._network.is_online:
            mb.showinfo("Offline", "Start the network first (needs a group open).", parent=self)
            return

        dlg = tk.Toplevel(self)
        dlg.title("Connect to peer")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        dlg.grab_set()

        pad = {"padx": 24}
        _lbl(dlg, "CONNECT TO PEER", fg=GREEN, font=FONT_LARGE).pack(
            anchor="w", pady=(20, 2), **pad
        )
        _lbl(
            dlg,
            "Enter the address shown in this window on the other device.\n"
            "Examples:  192.168.1.42:8000   [2001:db8::1]:8000\n"
            "           /ip4/192.168.1.42/tcp/8000/p2p/16Uiu2HA...",
            fg=FG_DIM,
            font=FONT_SMALL,
            justify="left",
        ).pack(anchor="w", **pad)
        _div(dlg).pack(fill="x", **pad, pady=6)

        frm = tk.Frame(dlg, bg=BG, padx=24)
        frm.pack(fill="x")
        _lbl(frm, "ADDRESS", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        addr_var = tk.StringVar()
        tk.Entry(
            frm,
            textvariable=addr_var,
            font=FONT_MONO,
            bg=PANEL,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=6,
            width=52,
        ).pack(fill="x", pady=(2, 4))

        # Own addresses, to be typed in on the other device
        from discovery import lan_ipv4_addresses

        own = "\n".join(f"{ip}:{self._network.port}" for ip in lan_ipv4_addresses())
        _lbl(frm, "YOUR ADDRESS (enter on the other device)", fg=FG_DIM, font=FONT_SMALL).pack(
            anchor="w", pady=(10, 0)
        )
        own_frame = tk.Frame(frm, bg=BORDER, padx=1, pady=1)
        own_frame.pack(fill="x", pady=(2, 4))
        _lbl(
            own_frame,
            own or "no local network found",
            fg=FG_MUTED,
            font=FONT_MONO,
            bg=PANEL,
            padx=6,
            pady=4,
            justify="left",
        ).pack(anchor="w")

        def copy_address():
            dlg.clipboard_clear()
            dlg.clipboard_append(own.split("\n")[0])

        _ghost(frm, "Copy address", copy_address).pack(anchor="w", pady=(0, 8))

        status_lbl = _lbl(frm, "", fg=FG_DIM, font=FONT_SMALL, bg=BG)
        status_lbl.pack(anchor="w", pady=(4, 0))

        def do_connect():
            addr = addr_var.get().strip()
            if not addr:
                mb.showerror("Error", "Address is required.", parent=dlg)
                return
            from network import parse_peer_address

            try:
                addr = parse_peer_address(addr)
            except ValueError as e:
                mb.showerror("Error", f"Invalid address: {e}", parent=dlg)
                return
            if not self._network:
                return
            status_lbl.configure(text="Connecting...", fg=AMBER)
            self._network.connect_to_peer(addr)

        def show_result(error):
            if status_lbl.winfo_exists():
                status_lbl.configure(
                    text=f"Failed: {error}" if error else "Connected.", fg=RED if error else GREEN
                )

        self._on_connect_result = show_result

        btn_row = tk.Frame(dlg, bg=BG, padx=24, pady=16)
        btn_row.pack(fill="x")
        _ghost(btn_row, "Close", dlg.destroy).pack(side="right", padx=(6, 0))
        _btn(btn_row, "Connect", do_connect).pack(side="right")
        dlg.wait_window()

    def _open_settings(self, first_run=False):
        dlg = tk.Toplevel(self)
        dlg.title("Settings")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        dlg.grab_set()

        _lbl(dlg, "IDENTITY", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(20, 2), padx=24)
        _div(dlg).pack(fill="x", padx=24)
        frm = tk.Frame(dlg, bg=BG, padx=24, pady=12)
        frm.pack(fill="x")
        _lbl(frm, "DISPLAY NAME", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
        name_var = tk.StringVar(value=self._own_name)
        inet_var = tk.BooleanVar(value=self._cfg.get("internet_discovery", False))
        tk.Entry(
            frm,
            textvariable=name_var,
            font=FONT,
            bg=PANEL,
            fg=FG,
            insertbackground=GREEN,
            relief="flat",
            bd=6,
        ).pack(fill="x", pady=4)
        if self._own_pubkey:
            _lbl(frm, "PUBLIC KEY", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w", pady=(8, 0))
            _lbl(
                frm, self._own_pubkey, fg=FG_DIM, font=FONT_MONO, wraplength=340, justify="left"
            ).pack(anchor="w", pady=2)

        if not first_run:
            _div(dlg).pack(fill="x", padx=24, pady=(12, 0))
            _lbl(dlg, "STORAGE LOCATION", fg=GREEN, font=FONT_LARGE).pack(
                anchor="w", pady=(12, 2), padx=24
            )
            _div(dlg).pack(fill="x", padx=24)
            sfrm = tk.Frame(dlg, bg=BG, padx=24, pady=8)
            sfrm.pack(fill="x")

            def _path_row(lbl_text, var, is_dir=False):
                _lbl(sfrm, lbl_text, fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
                row = tk.Frame(sfrm, bg=BG)
                row.pack(fill="x", pady=(2, 6))
                tk.Entry(
                    row,
                    textvariable=var,
                    font=FONT_MONO,
                    bg=PANEL,
                    fg=FG,
                    insertbackground=GREEN,
                    relief="flat",
                    bd=6,
                ).pack(side="left", fill="x", expand=True)

                def pick(v=var, d=is_dir):
                    p = (
                        fd.askdirectory(title="Folder", parent=dlg)
                        if d
                        else fd.asksaveasfilename(
                            title="Database file",
                            parent=dlg,
                            defaultextension=".db",
                            filetypes=[("SQLite", "*.db"), ("All", "*.*")],
                            initialfile=Path(v.get()).name,
                            initialdir=Path(v.get()).resolve().parent,
                        )
                    )
                    if p:
                        v.set(p)

                _ghost(row, "…", pick).pack(side="left", padx=(6, 0))

            db_var = tk.StringVar(value=self._cfg.get("db_path", ""))
            att_var = tk.StringVar(value=self._cfg.get("storage_dir", ""))
            _path_row("DATABASE FILE", db_var)
            _path_row("ATTACHMENT FOLDER", att_var, is_dir=True)
            _lbl(
                sfrm,
                "⚠  Changes take effect on next start. Please move data files manually.",
                fg=AMBER,
                font=FONT_SMALL,
                justify="left",
                wraplength=340,
            ).pack(anchor="w")

            _div(dlg).pack(fill="x", padx=24, pady=(12, 0))
            _lbl(dlg, "NETWORK", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(12, 2), padx=24)
            _div(dlg).pack(fill="x", padx=24)
            nfrm = tk.Frame(dlg, bg=BG, padx=24, pady=8)
            nfrm.pack(fill="x")
            tk.Checkbutton(
                nfrm,
                text="Find group members over the internet",
                variable=inet_var,
                bg=BG,
                fg=FG,
                selectcolor=PANEL,
                activebackground=BG,
                activeforeground=FG,
                font=FONT,
            ).pack(anchor="w")
            _lbl(
                nfrm,
                "Uses the public IPFS network. It publishes this device's IP address under a "
                "key only group members can compute, and asks your router to open a port. "
                "At least one member must be reachable from the internet.",
                fg=FG_DIM,
                font=FONT_SMALL,
                justify="left",
                wraplength=340,
            ).pack(anchor="w")

        def save():
            n = name_var.get().strip()
            if not n:
                mb.showerror("Error", "Name must not be empty.", parent=dlg)
                return
            self._own_name = n
            self._cfg.set("display_name", n)
            self._cfg.save()
            if self._save_own_user() and self._network:
                self._network.publish_member(self._own_user())
            self._identity_label.configure(text=f"{self._own_name}  ·  {self._own_pubkey[:12]}…")
            if not first_run:
                new_db = db_var.get().strip()
                new_att = att_var.get().strip()
                if new_db and new_att:
                    self._cfg.set("db_path", new_db)
                    self._cfg.set("storage_dir", new_att)
                    self._cfg.save()
                if inet_var.get() != self._cfg.get("internet_discovery", False):
                    self._cfg.set("internet_discovery", inet_var.get())
                    self._cfg.save()
                    if self._network:
                        self._stop_network()
                        self._start_network()
            dlg.destroy()
            if first_run:
                self._do_group_select()
            else:
                self._refresh()

        btn_row = tk.Frame(dlg, bg=BG, padx=24, pady=16)
        btn_row.pack(fill="x")
        if not first_run:
            _ghost(btn_row, "Cancel", dlg.destroy).pack(side="right", padx=(6, 0))
        _btn(btn_row, "Save", save).pack(side="right")
        dlg.wait_window()

    # ── Exchange rates ────────────────────────────────────────────────

    def _load_rates_async(self):
        def _work():
            from currency import get_rates, rates_age_str

            self._rates = get_rates(self._db, self._group_currency)
            age = rates_age_str(self._db, self._group_currency)
            self.after(0, lambda: self._update_rates_ui(age))

        threading.Thread(target=_work, daemon=True, name="rates-fetch").start()

    def _manual_refresh_rates(self):
        self._rates_status.configure(text="Fetching rates...", fg=AMBER)

        def _work():
            from currency import force_refresh, load_rates, rates_age_str

            ok = force_refresh(self._db, self._group_currency)
            self._rates = load_rates(self._db, self._group_currency)
            age = rates_age_str(self._db, self._group_currency)
            self.after(0, lambda: self._update_rates_ui(age, force=True, ok=ok))

        threading.Thread(target=_work, daemon=True, name="rates-force").start()

    def _update_rates_ui(self, age_str, force=False, ok=True):
        self._rates_age_label.configure(text=f"Updated: {age_str}")
        if force:
            self._rates_status.configure(
                text=f"✓ Rates updated ({age_str})" if ok else "⚠ Online fetch failed",
                fg=GREEN if ok else RED,
            )
        else:
            self._rates_status.configure(text="", fg=FG_DIM)
        self._render_rates_sidebar()

    def _render_rates_sidebar(self):
        for w in self._rates_frame.winfo_children():
            w.destroy()
        if not self._rates:
            _lbl(self._rates_frame, "No rates", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(
                anchor="w"
            )
            return
        from currency import exchange_rate, rate_str

        for cur in ["USD", "GBP", "CHF", "JPY", "CNY", "CAD", "SEK"]:
            if cur == self._group_currency or cur not in self._rates:
                continue
            rate = exchange_rate(cur, self._group_currency, self._rates)
            if rate is None:
                continue
            row = tk.Frame(self._rates_frame, bg=PANEL)
            row.pack(fill="x", pady=1)
            _lbl(row, f"1 {cur}", fg=FG_MUTED, font=FONT_SMALL, bg=PANEL, width=7, anchor="w").pack(
                side="left"
            )
            _lbl(
                row, f"= {rate_str(rate)} {self._group_currency}", fg=FG, font=FONT_SMALL, bg=PANEL
            ).pack(side="left", padx=4)

    # ── Expenses ────────────────────────────────────────────────────

    def _load_expenses(self):
        from models import Attachment, Expense, Split
        from storage import get_attachments, get_expenses, get_splits

        result = []
        for row in get_expenses(self._db, self._group_id):
            exp = Expense.from_wire_dict(dict(row))
            # Only splits of the current version: those of a newer one may
            # arrive before the expense itself.
            exp.splits = [
                Split.from_wire_dict(dict(s))
                for s in get_splits(self._db, exp.id)
                if s["lamport_clock"] == exp.lamport_clock
            ]
            att_rows = [
                a
                for a in get_attachments(self._db, exp.id)
                if a["author_pubkey"] == exp.author_pubkey
            ]
            exp.attachment = Attachment(**dict(att_rows[0])) if att_rows else None
            result.append(exp)
        return result

    def _load_settlements(self):
        from models import Settlement
        from storage import get_settlements

        return [
            Settlement.from_wire_dict(dict(r)) for r in get_settlements(self._db, self._group_id)
        ]

    def _save_expense(self, expense):
        from crypto import sign_record
        from storage import mark_attachment_stored, save_expense, save_splits

        expense.lamport_clock = self._next_lamport()
        expense.signature = sign_record(expense, self._own_key)
        for s in expense.splits:
            s.lamport_clock = expense.lamport_clock
            s.signature = sign_record(s, self._own_key)
        save_expense(
            self._db,
            id=expense.id,
            group_id=self._group_id,
            timestamp=expense.timestamp,
            expense_date=expense.expense_date,
            lamport_clock=expense.lamport_clock,
            author_pubkey=expense.author_pubkey,
            is_deleted=expense.is_deleted,
            amount=expense.amount,
            description=expense.description,
            category=expense.category,
            original_amount=expense.original_amount,
            original_currency=expense.original_currency,
            signature=expense.signature,
        )
        save_splits(self._db, expense.id, [s.to_wire_dict() for s in expense.splits])
        self._remove_old_attachments(expense)
        if expense.attachment and not expense.attachment.signature:
            # A brand-new attachment (not one already saved/signed on a
            # previous edit) — sign, persist the metadata row, mark stored.
            expense.attachment.lamport_clock = expense.lamport_clock
            expense.attachment.signature = sign_record(expense.attachment, self._own_key)
            self._store_attachment(expense.attachment)
            mark_attachment_stored(self._db, expense.attachment.sha256)
            if self._network:
                self._network.publish_attachment(expense.attachment)
        if self._network:
            self._network.publish_expense(expense)
            self._network.publish_splits(expense.splits)

    def _store_attachment(self, att) -> bool:
        from storage import save_attachment

        return save_attachment(self._db, **att.to_wire_dict())

    def _remove_old_attachments(self, expense) -> None:
        """Tombstones attachments that were removed or replaced in the dialog.
        The file itself stays on disk; it is just no longer shown or served."""
        from crypto import sign_record
        from models import Attachment
        from storage import get_attachments

        keep = expense.attachment.id if expense.attachment else None
        for row in get_attachments(self._db, expense.id):
            if row["id"] == keep or row["author_pubkey"] != self._own_pubkey:
                continue
            old = Attachment(**dict(row))
            old.is_deleted = 1
            old.timestamp = int(time.time())
            old.lamport_clock = expense.lamport_clock
            old.signature = sign_record(old, self._own_key)
            self._store_attachment(old)
            if self._network:
                self._network.publish_attachment(old)

    def _save_settlement(self, settlement):
        from crypto import sign_record
        from storage import save_settlement

        settlement.lamport_clock = self._next_lamport()
        settlement.signature = sign_record(settlement, self._own_key)
        save_settlement(
            self._db,
            id=settlement.id,
            group_id=self._group_id,
            timestamp=settlement.timestamp,
            lamport_clock=settlement.lamport_clock,
            author_pubkey=settlement.author_pubkey,
            is_deleted=settlement.is_deleted,
            from_key=settlement.from_key,
            to_key=settlement.to_key,
            amount=settlement.amount,
            settlement_date=settlement.settlement_date,
            original_amount=settlement.original_amount,
            original_currency=settlement.original_currency,
            note=settlement.note,
            signature=settlement.signature,
        )
        if self._network:
            self._network.publish_settlement(settlement)

    def _build_splits(self, expense_id, amount, payer_key, debtor_keys, r):
        """Builds Split records for an expense according to its chosen split mode."""
        from models import split_by_percent, split_custom, split_equally

        # Signed by us as the expense's author, even if somebody else paid
        author = self._own_pubkey
        mode = r.get("split_mode", "equal")
        if mode == "percent" and r.get("split_percentages"):
            return split_by_percent(
                expense_id, payer_key, amount, r["split_percentages"], author_pubkey=author
            )
        if mode == "custom" and r.get("split_custom_amounts"):
            return split_custom(
                expense_id, payer_key, r["split_custom_amounts"], author_pubkey=author
            )
        return split_equally(expense_id, amount, payer_key, debtor_keys, author_pubkey=author)

    def _build_attachment(self, expense_id, r):
        """Builds (or carries over) the Attachment for an expense, now that
        its real id is known — ExpenseDialog only writes the raw file bytes
        and returns metadata, since the expense doesn't exist yet at that point."""
        from models import Attachment

        new_att = r.get("new_attachment")
        if new_att:
            return Attachment.create(
                belongs_to=expense_id,
                sha256=new_att["sha256"],
                filename=new_att["filename"],
                author_pubkey=self._own_pubkey,
                size=new_att.get("size"),
                mime=new_att.get("mime"),
            )
        return r.get("existing_attachment")

    def _add_expense(self):
        from models import format_amount
        from storage import get_all_users

        users = get_all_users(self._db, self._group_id)
        if not users:
            mb.showwarning("No members", "Please add members first.", parent=self)
            return
        dlg = ExpenseDialog(self, users, self._own_pubkey, self._group_currency, self._rates)
        if not dlg.result:
            return
        from models import Expense

        r = dlg.result
        exp = Expense.create(
            group_id=self._group_id,
            description=r["description"],
            amount=r["amount"],
            author_pubkey=self._own_pubkey,
            expense_date=r.get("expense_date"),
            category=r.get("category"),
            original_amount=r.get("original_amount"),
            original_currency=r.get("original_currency"),
            lamport_clock=self._lamport_clock,
        )
        debtor_keys = r.get("debtor_keys", [_u(u)[0] for u in users])
        payer_key = r.get("payer_key", self._own_pubkey)
        exp.splits = self._build_splits(exp.id, exp.amount, payer_key, debtor_keys, r)
        exp.attachment = self._build_attachment(exp.id, r)
        self._save_expense(exp)
        self._append_log(
            "info",
            f"Expense added: '{exp.description}' "
            f"{format_amount(exp.amount, self._group_currency)} {self._group_currency}",
        )
        self._refresh()

    def _edit_expense(self, expense):
        if expense.author_pubkey != self._own_pubkey:
            mb.showerror(
                "Permission denied", "Only the original creator can edit this expense.", parent=self
            )
            return
        from models import format_amount
        from storage import get_all_users

        users = get_all_users(self._db, self._group_id)
        dlg = ExpenseDialog(
            self, users, self._own_pubkey, self._group_currency, self._rates, expense
        )
        if not dlg.result:
            return
        r = dlg.result
        expense.description = r["description"]
        expense.amount = r["amount"]
        expense.expense_date = r.get("expense_date", expense.expense_date)
        expense.category = r.get("category")
        expense.original_amount = r.get("original_amount")
        expense.original_currency = r.get("original_currency")
        expense.timestamp = int(time.time())
        expense.signature = ""
        debtor_keys = r.get("debtor_keys", [s.debtor_key for s in expense.splits])
        default_payer = expense.splits[0].payer_key if expense.splits else self._own_pubkey
        payer_key = r.get("payer_key", default_payer)
        expense.splits = self._build_splits(expense.id, expense.amount, payer_key, debtor_keys, r)
        expense.attachment = self._build_attachment(expense.id, r)
        self._save_expense(expense)
        self._append_log(
            "info",
            f"Expense edited: '{expense.description}' "
            f"{format_amount(expense.amount, self._group_currency)}",
        )
        self._refresh()

    def _delete_expense(self, expense):
        if expense.author_pubkey != self._own_pubkey:
            mb.showerror(
                "Permission denied",
                "Only the original creator can delete this expense.",
                parent=self,
            )
            return
        if not mb.askyesno("Delete", f"Delete '{expense.description}'?", parent=self):
            return
        from crypto import sign_record
        from storage import save_expense

        expense.is_deleted = 1
        expense.splits = []  # they belong to the previous version
        expense.timestamp = int(time.time())
        expense.lamport_clock = self._next_lamport()
        expense.signature = sign_record(expense, self._own_key)
        save_expense(
            self._db,
            id=expense.id,
            group_id=self._group_id,
            timestamp=expense.timestamp,
            expense_date=expense.expense_date,
            lamport_clock=expense.lamport_clock,
            author_pubkey=expense.author_pubkey,
            is_deleted=1,
            amount=expense.amount,
            description=expense.description,
            category=expense.category,
            original_amount=expense.original_amount,
            original_currency=expense.original_currency,
            signature=expense.signature,
        )
        if self._network:
            self._network.publish_expense(expense)
        self._append_log("info", f"Expense deleted: '{expense.description}'")
        self._post_system_comment(expense.id, f"Deleted by {self._own_name}")
        self._refresh()

    def _post_system_comment(self, belongs_to: str, text: str) -> None:
        """Local-only note on an expense, never synced."""
        import uuid as _uuid

        from storage import save_comment_system

        save_comment_system(
            self._db,
            id=str(_uuid.uuid4()),
            belongs_to=belongs_to,
            timestamp=int(time.time()),
            comment=text,
        )

    # ── Payments ─────────────────────────────────────────

    def _record_settlement(self, prefill: dict | None = None):
        from models import format_amount
        from storage import get_all_users

        users = get_all_users(self._db, self._group_id)
        if len(users) < 2:
            mb.showwarning("Too few members", "At least 2 members required.", parent=self)
            return
        dlg = SettlementDialog(
            self, users, self._own_pubkey, self._group_currency, self._rates, prefill
        )
        if not dlg.result:
            return
        from models import Settlement

        r = dlg.result
        rs = Settlement.create(
            group_id=self._group_id,
            from_key=r["from_key"],
            to_key=r["to_key"],
            amount=r["amount"],
            author_pubkey=self._own_pubkey,
            settlement_date=r.get("settlement_date", 0),
            original_amount=r.get("original_amount"),
            original_currency=r.get("original_currency"),
            note=r.get("note") or None,
            lamport_clock=self._lamport_clock,
        )
        self._save_settlement(rs)
        _m = {_u(u)[0]: _u(u)[1] for u in users}
        self._append_log(
            "info",
            f"Payment: {_m.get(rs.from_key, rs.from_key[:8])} "
            f"→ {_m.get(rs.to_key, rs.to_key[:8])} "
            f"{format_amount(rs.amount, self._group_currency)} {self._group_currency}",
        )
        self._refresh()

    def _delete_settlement(self, settlement):
        if settlement.author_pubkey != self._own_pubkey:
            mb.showerror(
                "Permission denied",
                "Only the original creator can delete this payment.",
                parent=self,
            )
            return
        if not mb.askyesno("Delete", "Delete payment?", parent=self):
            return
        from crypto import sign_record
        from storage import save_settlement

        settlement.is_deleted = 1
        settlement.timestamp = int(time.time())
        settlement.lamport_clock = self._next_lamport()
        settlement.signature = sign_record(settlement, self._own_key)
        save_settlement(
            self._db,
            id=settlement.id,
            group_id=self._group_id,
            timestamp=settlement.timestamp,
            lamport_clock=settlement.lamport_clock,
            author_pubkey=settlement.author_pubkey,
            is_deleted=1,
            from_key=settlement.from_key,
            to_key=settlement.to_key,
            amount=settlement.amount,
            settlement_date=settlement.settlement_date,
            original_amount=settlement.original_amount,
            original_currency=settlement.original_currency,
            note=settlement.note,
            signature=settlement.signature,
        )
        if self._network:
            self._network.publish_settlement(settlement)
        self._refresh()

    # ── Refresh / Render ────────────────────────────────────────────

    def _schedule_refresh(self) -> None:
        """Coalesces the refreshes of a burst of incoming records into one."""
        if self._refresh_job is None:
            self._refresh_job = self.after(100, self._run_scheduled_refresh)

    def _run_scheduled_refresh(self) -> None:
        self._refresh_job = None
        self._refresh()

    def _refresh(self):
        from models import format_amount
        from storage import get_all_users

        if not self._db or not self._group_id:
            return
        users = get_all_users(self._db, self._group_id)
        expenses = self._load_expenses()
        settlements = self._load_settlements()
        self._render_members(users)
        self._render_balance(expenses, settlements, users)
        self._render_debts(expenses, settlements, users)
        self._render_events(expenses, settlements, users)
        total = sum(e.amount for e in expenses)
        self._total_label.configure(
            text=f"Total: {format_amount(total, self._group_currency)}"
            f" {self._group_currency}  ·  "
            f"{len(expenses)} expenses  ·  {len(settlements)} payments"
        )

    def _render_members(self, users):
        for w in self._members_frame.winfo_children():
            w.destroy()
        if not users:
            _lbl(self._members_frame, "No members yet", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(
                anchor="w"
            )
            return
        for u in users:
            pk, nm = _u(u)
            row = tk.Frame(self._members_frame, bg=PANEL)
            row.pack(fill="x", pady=1)
            _lbl(
                row,
                "●",
                fg=GREEN if pk == self._own_pubkey else FG_DIM,
                font=("Segoe UI", 8),
                bg=PANEL,
            ).pack(side="left")
            _lbl(row, nm, fg=FG, font=FONT_SMALL, bg=PANEL).pack(side="left", padx=4)
            if pk == self._own_pubkey:
                _lbl(row, "(you)", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")

    def _render_balance(self, expenses, settlements, members):
        from ledger import balance_summary

        for w in self._balance_frame.winfo_children():
            w.destroy()
        balances, _ = self._get_cached_ledger(expenses, settlements)
        info = balance_summary(self._own_pubkey, balances)
        net = info["net"]

        if abs(net) < 1:
            _lbl(self._balance_frame, "All settled ✓", fg=GREEN, font=FONT_SMALL, bg=PANEL).pack(
                anchor="w"
            )
            return

        from models import format_amount as _fa

        color = GREEN if net > 0 else RED
        sign = "+" if net > 0 else ""
        _lbl(
            self._balance_frame,
            f"{sign}{_fa(abs(net), self._group_currency)} {self._group_currency}",
            fg=color,
            font=FONT_BOLD,
            bg=PANEL,
        ).pack(anchor="w")
        _lbl(
            self._balance_frame,
            "you are owed" if net > 0 else "you owe",
            fg=FG_DIM,
            font=FONT_SMALL,
            bg=PANEL,
        ).pack(anchor="w")

        # Detailed per-person breakdown kept in debt section (_render_debts)

    def _render_debts(self, expenses, settlements, users):
        for w in self._debt_frame.winfo_children():
            w.destroy()
        pk_to_name = {_u(u)[0]: _u(u)[1] for u in users}

        def name(pk):
            return pk_to_name.get(pk, pk[:8] + "…")

        _, sugg = self._get_cached_ledger(expenses, settlements)
        if not sugg:
            _lbl(self._debt_frame, "All settled ✓", fg=GREEN, font=FONT_SMALL, bg=PANEL).pack(
                anchor="w"
            )
            return

        for s in sugg:
            is_me_d = s.debtor == self._own_pubkey
            is_me_c = s.creditor == self._own_pubkey
            color = RED if is_me_d else (GREEN if is_me_c else FG_MUTED)
            f = tk.Frame(self._debt_frame, bg=PANEL)
            f.pack(fill="x", pady=2)
            _lbl(
                f,
                f"{name(s.debtor)} -> {name(s.creditor)}",
                fg=color,
                font=FONT_SMALL,
                bg=PANEL,
                wraplength=180,
                justify="left",
            ).pack(anchor="w")
            amt_row = tk.Frame(f, bg=PANEL)
            amt_row.pack(fill="x")
            from models import format_amount as _fa2

            _lbl(
                amt_row,
                f"{_fa2(s.amount, self._group_currency)} {self._group_currency}",
                fg=color,
                font=FONT_BOLD,
                bg=PANEL,
            ).pack(side="left")
            if is_me_d:
                _ghost(
                    amt_row,
                    "✓ paid",
                    lambda s=s: self._record_settlement(
                        {"from_key": s.debtor, "to_key": s.creditor, "amount": s.amount}
                    ),
                ).pack(side="left", padx=6)

    def _render_events(self, expenses, settlements, users):
        """Expenses and settlements — filtered and sorted."""
        for w in self._event_list.winfo_children():
            w.destroy()
        pk_to_name = {_u(u)[0]: _u(u)[1] for u in users}

        # Update member filter dropdown
        names = ["All"] + [_u(u)[1] for u in users]
        self._member_filter_cb.configure(values=names)

        # Read search term + filters
        query = self._search_text.get().lower().strip()
        cat_f = self._filter_cat.get()
        mbr_f = self._filter_member.get()
        mbr_pk = next((_u(m)[0] for m in users if _u(m)[1] == mbr_f), None)

        def matches_expense(e):
            if cat_f and cat_f != "All" and e.category != cat_f:
                return False
            if (
                mbr_pk
                and mbr_pk not in (e.author_pubkey, e.payer_key)
                and not any(s.debtor_key == mbr_pk for s in e.splits)
            ):
                return False
            return not (
                query and query not in e.description.lower() and query not in e.category.lower()
            )

        def matches_settlement(s):
            if cat_f and cat_f != "All":
                return False
            if mbr_pk and s.from_key != mbr_pk and s.to_key != mbr_pk:
                return False
            if query:
                n_from = pk_to_name.get(s.from_key, "")
                n_to = pk_to_name.get(s.to_key, "")
                if (
                    query not in (s.note or "").lower()
                    and query not in n_from.lower()
                    and query not in n_to.lower()
                ):
                    return False
            return True

        events = []
        for e in expenses:
            if matches_expense(e):
                events.append(("expense", e.display_date(), e))
        for s in settlements:
            if matches_settlement(s):
                events.append(("settlement", s.display_date(), s))
        events.sort(key=lambda x: x[1], reverse=True)

        total_all = len(expenses) + len(settlements)
        if total_all > 0:
            self._result_count.configure(
                text=f"{len(events)} of {total_all}" if len(events) < total_all else ""
            )

        if not events:
            msg = (
                "No results." if (query or cat_f != "All" or mbr_f != "All") else "No expenses yet."
            )
            _lbl(self._event_list, msg, fg=FG_DIM, font=FONT).pack(pady=40)
            return

        for etype, _, obj in events:
            if etype == "expense":
                self._render_expense_row(obj, pk_to_name)
            else:
                self._render_settlement_row(obj, pk_to_name)

    def _render_expense_row(self, exp, pk_to_name):
        from models import format_amount

        def name(pk):
            return pk_to_name.get(pk, pk[:8] + "…")

        row = tk.Frame(self._event_list, bg=PANEL, padx=16, pady=10)
        row.pack(fill="x", pady=1)

        left = tk.Frame(row, bg=PANEL)
        left.pack(side="left", fill="x", expand=True)

        # Category badge + description
        top = tk.Frame(left, bg=PANEL)
        top.pack(fill="x")
        _lbl(top, exp.category, fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=0, pady=0).pack(
            side="left"
        )
        _lbl(top, "  " + exp.description, fg=FG, font=FONT_BOLD, bg=PANEL).pack(side="left")

        ts_str = time.strftime("%Y-%m-%d", time.localtime(exp.display_date()))
        _lbl(
            left,
            f"{name(exp.payer_key)} paid  ·  {ts_str}",
            fg=FG_DIM,
            font=FONT_SMALL,
            bg=PANEL,
        ).pack(anchor="w")
        splits_txt = "  ".join(
            f"{name(s.debtor_key)}: {format_amount(s.amount, self._group_currency)}"
            for s in exp.splits
        )
        _lbl(left, splits_txt, fg=FG_MUTED, font=FONT_SMALL, bg=PANEL).pack(anchor="w")

        if exp.original_amount and exp.original_currency:
            _lbl(
                left,
                f"originally: {format_amount(exp.original_amount, exp.original_currency)} "
                f"{exp.original_currency}",
                fg=AMBER,
                font=FONT_SMALL,
                bg=PANEL,
            ).pack(anchor="w")

        if exp.attachment:
            from storage import attachment_exists

            sha = exp.attachment.sha256
            exists = attachment_exists(sha)
            # If file is missing and not already being downloaded: retry.
            # _pending_downloads tracks active requests to avoid
            # re-queuing on every _refresh() tick.
            if (
                not exists
                and self._network
                and getattr(self._network, "_peers", None)
                and sha not in self._pending_downloads
            ):
                self._pending_downloads.add(sha)
                self._network.request_file(sha)
                import logging as _lg

                _lg.getLogger(__name__).debug("Re-requesting missing attachment %s", sha[:12])
            tk.Button(
                left,
                text=f"📎 {exp.attachment.filename} ({exp.attachment.size_str()})"
                + ("" if exists else "  ⚠ missing locally"),
                fg=BLUE if exists else FG_DIM,
                bg=PANEL,
                font=FONT_SMALL,
                relief="flat",
                bd=0,
                cursor="hand2",
                activebackground=PANEL,
                activeforeground=FG,
                command=partial(AttachmentViewer, self, sha, exp.attachment.filename),
            ).pack(anchor="w")

        right = tk.Frame(row, bg=PANEL)
        right.pack(side="right")
        from models import format_amount as _fa

        _lbl(
            right,
            f"{_fa(exp.amount, self._group_currency)} {self._group_currency}",
            fg=GREEN,
            font=FONT_LARGE,
            bg=PANEL,
        ).pack(anchor="e")
        btn_r = tk.Frame(right, bg=PANEL)
        btn_r.pack(anchor="e")
        if exp.author_pubkey == self._own_pubkey:
            _ghost(btn_r, "✎", lambda e=exp: self._edit_expense(e)).pack(side="left", padx=2)
            _ghost(btn_r, "✕", lambda e=exp: self._delete_expense(e)).pack(side="left", padx=2)
        else:
            # Read only: no edit/delete for other people's expenses
            _lbl(btn_r, "(read only)", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(
                side="left", padx=4
            )

        _div(self._event_list).pack(fill="x")

    def _render_settlement_row(self, s, pk_to_name):
        from models import format_amount

        def name(pk):
            return pk_to_name.get(pk, pk[:8] + "…")

        row = tk.Frame(self._event_list, bg=BG, padx=16, pady=8)
        row.pack(fill="x", pady=1)

        left = tk.Frame(row, bg=BG)
        left.pack(side="left", fill="x", expand=True)

        ts_str = time.strftime("%Y-%m-%d", time.localtime(s.display_date()))
        _lbl(
            left,
            f"↔  {name(s.from_key)} paid {name(s.to_key)}  ·  {ts_str}",
            fg=PURPLE,
            font=FONT_BOLD,
            bg=BG,
        ).pack(anchor="w")
        if s.note:
            _lbl(left, s.note, fg=FG_DIM, font=FONT_SMALL, bg=BG).pack(anchor="w")
        if s.original_amount and s.original_currency:
            _lbl(
                left,
                f"originally: {format_amount(s.original_amount, s.original_currency)} "
                f"{s.original_currency}",
                fg=AMBER,
                font=FONT_SMALL,
                bg=BG,
            ).pack(anchor="w")

        right = tk.Frame(row, bg=BG)
        right.pack(side="right")

        _lbl(
            right,
            f"{format_amount(s.amount, self._group_currency)} {self._group_currency}",
            fg=PURPLE,
            font=FONT_LARGE,
            bg=BG,
        ).pack(anchor="e")
        if s.author_pubkey == self._own_pubkey:
            _ghost(right, "✕", lambda s=s: self._delete_settlement(s)).pack(anchor="e")
        else:
            _lbl(right, "(read only)", fg=FG_DIM, font=FONT_SMALL, bg=BG).pack(anchor="e")

        _div(self._event_list).pack(fill="x")

    # ── Network ────────────────────────────────────────────────────

    def _start_network(self):
        from network import NetworkCallbacks, P2PNetwork

        class _CB(NetworkCallbacks):
            def __init__(self2, app):
                self2._app = app

            def _ui(self2, fn, *a):
                def run():
                    # Late events of a network that was replaced (group
                    # switched, settings changed) would hit the wrong group
                    if self2._app._network is network:
                        fn(*a)

                self2._app.after(0, run)

            def on_expense_received(self2, expense):
                self2._ui(self2._app._on_net_expense, expense)

            def on_settlement_received(self2, settlement):
                self2._ui(self2._app._on_net_settlement, settlement)

            def on_comment_received(self2, comment):
                self2._ui(self2._app._on_net_comment, comment)

            def on_split_received(self2, split):
                self2._ui(self2._app._on_net_split, split)

            def on_attachment_received(self2, attachment):
                self2._ui(self2._app._on_net_attachment, attachment)

            def on_user_received(self2, user):
                self2._ui(self2._app._on_net_user, user)

            def on_peer_connected(self2, pid):
                def _on_connect():
                    self2._app._pending_downloads.clear()
                    self2._app._on_peer_change()
                    self2._app._append_log("net", f"Peer connected: {pid[:20]}...")

                self2._ui(_on_connect)

            def on_peer_disconnected(self2, pid):
                self2._ui(self2._app._on_peer_change)
                self2._ui(self2._app._append_log, "net", f"Peer disconnected: {pid[:20]}...")

            def on_connect_result(self2, address, error):
                result = f"failed: {error}" if error else "connected"
                self2._ui(self2._app._append_log, "net", f"Connect to {address[-50:]}: {result}")
                if self2._app._on_connect_result:
                    self2._ui(self2._app._on_connect_result, error)

            def on_status_changed(self2, online, pid):
                self2._ui(self2._app._on_net_status, online, pid)
                self2._ui(
                    self2._app._append_log,
                    "net",
                    f"Status: {'online' if online else 'offline'}"
                    + (f"  id={pid[:16]}..." if online else ""),
                )

            def on_file_received(self2, sha256):
                self2._ui(self2._app._refresh)
                self2._ui(self2._app._append_log, "sync", f"File received: {sha256[:16]}...")

            def on_history_synced(self2, counts):
                self2._ui(self2._app._on_history_synced, counts)
                self2._ui(self2._app._append_log, "sync", f"History sync: +{counts}")

            def on_history_failed(self2, pid):
                self2._ui(self2._app._on_history_failed)
                self2._ui(self2._app._append_log, "warn", f"History sync failed: {pid[:20]}...")

        network = P2PNetwork(
            self._group_key,
            self._group_topic,
            _CB(self),
            db=self._db,
            group_id=self._group_id,
            internet_discovery=self._cfg.get("internet_discovery", False),
        )
        self._network = network
        network.set_own_user(self._own_user())
        network.start_in_thread()

    def _stop_network(self):
        if self._network:
            self._network.stop()
            self._network = None
        self._pending_downloads.clear()
        self._net_dot.configure(fg=FG_DIM)
        self._net_label.configure(text="offline")
        self._sync_label.configure(text="no sync", fg=FG_DIM)

    def _own_user(self):
        """The own member record of the current group, as stored and signed."""
        from models import User
        from storage import get_user

        row = get_user(self._db, self._own_pubkey, self._group_id)
        assert row is not None  # _save_own_user() runs when the group is opened
        return User.from_wire_dict(dict(row))

    def _save_own_user(self) -> bool:
        """
        Stores the own member record of the current group if it is missing,
        renamed or unsigned (peers refuse those). Returns whether it changed.
        """
        if not self._group_id:
            return False
        from crypto import sign_record, verify_record
        from models import User
        from storage import get_user, save_user

        row = get_user(self._db, self._own_pubkey, self._group_id)
        me = User.from_wire_dict(dict(row)) if row else None
        if me and me.name == self._own_name and verify_record(me, self._own_pubkey):
            return False
        clock = me.lamport_clock + 1 if me else 0
        me = User.create(self._own_pubkey, self._own_name, self._group_id, clock)
        me.signature = sign_record(me, self._own_key)
        return save_user(self._db, **me.to_wire_dict())

    def _on_net_status(self, online, peer_id):
        if online:
            short = peer_id[:20] + "..." if len(peer_id) > 20 else peer_id
            self._net_dot.configure(fg=GREEN)
            self._net_label.configure(text=f"online  {short}", fg=FG_MUTED)
            # Members that connect later get the announcement when they do
            if self._network:
                self._network.publish_member(self._own_user())
        else:
            self._net_dot.configure(fg=FG_DIM)
            self._net_label.configure(
                text="offline-mode" if peer_id == "offline-mode" else "offline", fg=FG_DIM
            )
            self._on_history_failed()

    def _on_peer_change(self):
        if not self._network:
            return
        n = self._network.peer_count
        self._net_label.configure(
            text=f"online  {n} peer{'s' if n != 1 else ''}" if n else "online  no peers"
        )

    def _on_net_expense(self, expense):
        from storage import save_expense, save_split

        self._next_lamport(expense.lamport_clock)
        changed = save_expense(
            self._db,
            id=expense.id,
            group_id=expense.group_id,
            timestamp=expense.timestamp,
            expense_date=expense.expense_date,
            lamport_clock=expense.lamport_clock,
            author_pubkey=expense.author_pubkey,
            is_deleted=expense.is_deleted,
            amount=expense.amount,
            description=expense.description,
            category=expense.category,
            original_amount=expense.original_amount,
            original_currency=expense.original_currency,
            signature=expense.signature,
        )
        if not changed:
            return
        for s in expense.splits:
            save_split(self._db, s.to_wire_dict())
        self._schedule_refresh()

    def _on_net_settlement(self, settlement):
        from storage import save_settlement

        self._next_lamport(settlement.lamport_clock)
        if save_settlement(self._db, **settlement.to_wire_dict()):
            self._schedule_refresh()

    def _belongs_to_other_group(self, record_id: str) -> bool:
        """Child records carry no group, so check the parent's (if known yet)."""
        from storage import get_record_group

        return get_record_group(self._db, record_id) not in (None, self._group_id)

    def _on_net_split(self, split):
        from storage import save_split

        if self._belongs_to_other_group(split.belongs_to):
            return
        if save_split(self._db, split.to_wire_dict()):
            self._schedule_refresh()

    def _on_net_comment(self, comment):
        from storage import save_comment_user

        if self._belongs_to_other_group(comment.belongs_to):
            return
        if save_comment_user(
            self._db,
            id=comment.id,
            belongs_to=comment.belongs_to,
            timestamp=comment.timestamp,
            lamport_clock=comment.lamport_clock,
            author_pubkey=comment.author_pubkey,
            is_deleted=comment.is_deleted,
            comment=comment.comment,
            signature=comment.signature,
        ):
            self._schedule_refresh()

    def _on_net_attachment(self, attachment):
        from storage import attachment_exists, get_expense

        if self._belongs_to_other_group(attachment.belongs_to):
            return
        parent = get_expense(self._db, attachment.belongs_to)
        if parent and parent["author_pubkey"] != attachment.author_pubkey:
            return
        if self._store_attachment(attachment):
            self._schedule_refresh()
        if (
            not attachment.is_deleted
            and not attachment_exists(attachment.sha256)
            and self._network
            and attachment.sha256 not in self._pending_downloads
        ):
            self._pending_downloads.add(attachment.sha256)
            self._network.request_file(attachment.sha256)

    def _on_net_user(self, user):
        from storage import get_user, save_user

        existing = get_user(self._db, user.public_key, user.group_id)
        is_new = not existing
        changed = save_user(
            self._db,
            group_id=user.group_id,
            public_key=user.public_key,
            name=user.name,
            timestamp=user.timestamp,
            lamport_clock=user.lamport_clock,
            signature=user.signature,
        )
        if changed:
            label = f"Member joined: {user.name}" if is_new else f"Member updated: {user.name}"
            self._append_log("recv", label)
            self._schedule_refresh()

    # -- Activity log --

    def _append_log(self, level: str, msg: str) -> None:
        """
        Appends an entry to the in-memory log.
        level: 'info' | 'sync' | 'net' | 'warn'
        Updates the log window if it is open.
        """
        import time as _t

        self._log.append((int(_t.time()), level, msg))
        if len(self._log) > 500:
            self._log.pop(0)
        if self._log_window and self._log_window.winfo_exists():
            self._log_window.append(int(_t.time()), level, msg)

    def _open_log(self) -> None:
        """Opens the log window (or brings it to front)."""
        from storage import get_all_users

        members = get_all_users(self._db, self._group_id)
        expenses = self._load_expenses()
        settlements = self._load_settlements()
        if self._log_window and self._log_window.winfo_exists():
            self._log_window.lift()
            self._log_window.focus_force()
            return
        self._log_window = ActivityLogWindow(
            self,
            expenses=expenses,
            settlements=settlements,
            members=members,
            runtime_log=list(self._log),
            group_currency=self._group_currency,
            own_pubkey=self._own_pubkey,
            db=self._db,
            group_key=self._group_key,
        )

    # ── P2P History-Sync ─────────────────────────────────────────────

    def _on_history_synced(self, counts: dict) -> None:
        now = time.strftime("%H:%M")
        msg = f"Sync {now}: +{counts['expenses']} expenses, +{counts['settlements']} payments"
        self._sync_label.configure(text=msg, fg=GREEN)
        if any(counts.values()):
            self._refresh()

        def fade():
            if self._sync_label.cget("text") == msg:  # not replaced since
                self._sync_label.configure(text=f"last sync: {now}", fg=FG_DIM)

        self.after(8000, fade)

    def _on_history_failed(self) -> None:
        # With several peers one success is enough, so only end the waiting
        if self._sync_label.cget("text") == self.SYNCING:
            self._sync_label.configure(text="sync failed", fg=AMBER)

    def _manual_history_sync(self) -> None:
        if not self._network or not self._network.is_online:
            mb.showinfo("Offline", "No P2P network connected.", parent=self)
            return
        if not self._network.peer_count:
            self._sync_label.configure(text="no peers connected", fg=AMBER)
            return
        self._sync_label.configure(text=self.SYNCING, fg=AMBER)
        self._network.request_history_from_all()

    # ── Filter helpers ────────────────────────────────────────────────

    def _apply_filters(self):
        """Called on every search bar change."""
        from storage import get_all_users

        members = get_all_users(self._db, self._group_id)
        expenses = self._load_expenses()
        settlements = self._load_settlements()
        self._render_events(expenses, settlements, members)

    def _reset_filters(self):
        self._search_text.set("")
        self._filter_cat.set("All")
        self._filter_member.set("All")

    # ── Charts ───────────────────────────────────────────────────────

    def _open_charts(self):
        from storage import get_all_users

        members = get_all_users(self._db, self._group_id)
        expenses = self._load_expenses()
        settlements = self._load_settlements()
        ChartsWindow(self, expenses, settlements, members, self._group_currency, self._own_pubkey)

    # -- Export --─

    def _open_export(self):
        from storage import get_all_users

        members = get_all_users(self._db, self._group_id)
        expenses = self._load_expenses()
        settlements = self._load_settlements()
        ExportDialog(self, expenses, settlements, members, self._group_currency, self._group_name)


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------


def run():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    run()
