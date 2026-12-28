# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""Charts, export and activity log of a group."""

from __future__ import annotations

import contextlib
import time
import tkinter as tk
import tkinter.filedialog as fd
import tkinter.messagebox as mb
from collections import Counter
from pathlib import Path
from typing import Any, ClassVar

from splitp2p import currency, views
from splitp2p.currency import format_amount
from splitp2p.ledger import compute_balances
from splitp2p.records import Expense, Settlement
from splitp2p.widgets import (
    AMBER,
    BG,
    BLUE,
    BORDER,
    FG,
    FG_DIM,
    FG_MUTED,
    FONT,
    FONT_BOLD,
    FONT_LARGE,
    FONT_MONO,
    FONT_SMALL,
    GREEN,
    PANEL,
    RED,
    btn,
    div,
    ghost,
    lbl,
    px,
    scroll_area,
    set_size,
)

LogEntry = tuple[int, str, str]  # unix ms, level, message
MAX_ROWS = 300  # Tk gets slow with more


def _cell(text: str) -> str:
    """Keeps spreadsheets from taking a text for a formula."""
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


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

    def __init__(self, parent, view: views.GroupView) -> None:
        super().__init__(parent)
        group_currency = view.currency
        self.title(f"Charts - {view.info.name}")
        self.configure(bg=BG)
        set_size(self, (900, 640))

        try:
            import matplotlib

            matplotlib.use("TkAgg")
            from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
            from matplotlib.figure import Figure
        except ImportError:
            lbl(self, "matplotlib not installed.", fg=RED, font=FONT_BOLD).pack(pady=20)
            lbl(self, "pip install matplotlib", fg=FG_DIM, font=FONT_MONO).pack()
            return

        name = view.label
        expenses = [e for _, e in view.expenses()]

        def major(minor: int) -> float:
            """Amounts are stored in cents; the axes show euros."""
            return currency.major(minor, group_currency)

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

        fig = Figure(figsize=(13, 9.5), dpi=px(self, 100), facecolor=DARK, tight_layout=True)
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
            by_cat[views.category_name(e.category)] += e.amount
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
        balances = view.balances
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
            sorted_exp = sorted(expenses, key=lambda e: e.date)
            dates: Any = [views.to_date(e.date) for e in sorted_exp]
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
            for i, cat in enumerate(sorted({e.category for e in sorted_exp})):
                cat_colors[cat] = COLS[i % len(COLS)]
            for e, d, cs in zip(sorted_exp, dates, cumsum, strict=True):
                ax3.scatter([d], [cs], color=cat_colors.get(e.category, DIM_), s=30, zorder=5)
            # Legend
            from matplotlib.patches import Patch

            legend_elements = [
                Patch(facecolor=c, label=views.category_name(cat)) for cat, c in cat_colors.items()
            ]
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
        if view.entries:
            # Balances after each day with an entry
            running: Counter[bytes] = Counter()
            people = view.people
            series: dict[bytes, list[float]] = {key: [] for key in people}
            days: Any = []
            for record in sorted(view.entries, key=lambda r: r.content.date):  # type: ignore[union-attr]
                assert isinstance(record.content, Expense | Settlement)
                running.update(compute_balances([record]))
                day = views.to_date(record.content.date)
                if not days or days[-1] != day:
                    days.append(day)
                    for values in series.values():
                        values.append(0)
                for key, values in series.items():
                    values[-1] = major(running[key])
            for i, (key, values) in enumerate(series.items()):
                color = COLS[i % len(COLS)]
                ax4.plot(days, values, color=color, linewidth=1.8, label=name(key))
                ax4.fill_between(days, values, alpha=0.08, color=color)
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
            path = fd.asksaveasfilename(
                title="Save charts",
                defaultextension=".png",
                filetypes=[("PNG", "*.png"), ("All", "*.*")],
                parent=self,
            )
            if path:
                fig.savefig(path, facecolor=DARK, dpi=150)
                mb.showinfo("Saved", f"Charts saved:\n{path}", parent=self)

        ghost(btn_row, "Save as PNG", save_png).pack(side="right", padx=12)


class ExportDialog(tk.Toplevel):
    """
    Exports expenses and payments as CSV or PDF.
    CSV: one file per kind of data, no extra dependencies.
    PDF: fpdf2 (pip install fpdf2). Without it: CSV only.
    """

    def __init__(self, parent, view: views.GroupView) -> None:
        super().__init__(parent)
        self.title("Export")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self.view = view
        self.currency = view.currency
        # Oldest first, as in a ledger
        self.expenses = view.expenses()[::-1]
        self.settlements = view.settlements()[::-1]
        self._build()
        self.wait_window()

    def _build(self):
        pad = {"padx": 28}
        lbl(self, "EXPORT", fg=GREEN, font=FONT_LARGE).pack(anchor="w", pady=(20, 2), **pad)
        div(self).pack(fill="x", padx=28, pady=8)

        frm = tk.Frame(self, bg=BG, padx=28)
        frm.pack(fill="x")

        lbl(frm, "CONTENT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")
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

        div(frm).pack(fill="x", pady=10)
        lbl(frm, "FORMAT", fg=FG_DIM, font=FONT_SMALL).pack(anchor="w")

        btn_row = tk.Frame(frm, bg=BG)
        btn_row.pack(fill="x", pady=6)
        btn(btn_row, "Export CSV", self._export_csv, width=18).pack(side="left", padx=(0, 8))
        btn(btn_row, "Export PDF", self._export_pdf, bg=BLUE, width=18).pack(side="left")

        lbl(frm, "PDF requires: pip install fpdf2", fg=FG_DIM, font=FONT_SMALL).pack(
            anchor="w", pady=(4, 0)
        )

        tk.Frame(self, bg=BG, height=16).pack()

    def csv_tables(self) -> dict[str, list[list[str]]]:
        """The rows of each file, starting with the heading."""

        def money(amount: int) -> str:
            return format_amount(amount, self.currency)

        name = self.view.label
        tables: dict[str, list[list[str]]] = {}
        if self._incl_exp.get():
            tables["expenses"] = [
                [
                    "Id",
                    "Date",
                    "Description",
                    "Category",
                    "Amount",
                    "Currency",
                    "Paid by",
                    "Created by",
                    "Original amount",
                    "Original currency",
                    "Rate",
                    "Note",
                ]
            ]
            tables["splits"] = [
                ["Expense id", "Date", "Description", "Person", "Amount", "Currency"]
            ]
            for r, e in self.expenses:
                start = [r.id.hex(), views.iso_date(e.date), _cell(e.title)]
                original = ["", "", ""]
                if o := e.original:
                    original = [format_amount(o.amount, o.currency), o.currency, o.rate]
                tables["expenses"].append(
                    [
                        *start,
                        views.category_name(e.category),
                        money(e.amount),
                        self.currency,
                        _cell(name(e.payer)),
                        _cell(name(r.author)),
                        *original,
                        _cell(e.note or ""),
                    ]
                )
                tables["splits"] += [
                    [*start, _cell(name(s.who)), money(s.amount), self.currency] for s in e.shares
                ]
        if self._incl_set.get():
            tables["payments"] = [
                [
                    "Id",
                    "Date",
                    "From",
                    "To",
                    "Amount",
                    "Currency",
                    "Original amount",
                    "Original currency",
                    "Rate",
                    "Note",
                ]
            ]
            for r, s in self.settlements:
                original = ["", "", ""]
                if o := s.original:
                    original = [format_amount(o.amount, o.currency), o.currency, o.rate]
                tables["payments"].append(
                    [
                        r.id.hex(),
                        views.iso_date(s.date),
                        _cell(name(s.sender)),
                        _cell(name(s.receiver)),
                        money(s.amount),
                        self.currency,
                        *original,
                        _cell(s.note or ""),
                    ]
                )
        if self._incl_debt.get():
            tables["debts"] = [["From", "To", "Amount", "Currency"]]
            for t in self.view.suggestions:
                tables["debts"].append(
                    [
                        _cell(name(t.debtor)),
                        _cell(name(t.creditor)),
                        money(t.amount),
                        self.currency,
                    ]
                )
        return tables

    def _export_csv(self) -> None:
        import csv

        path = fd.asksaveasfilename(
            title="Save CSV (one file per kind of data)",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("All", "*.*")],
            confirmoverwrite=False,  # the names are completed below
            parent=self,
        )
        if not path:
            return
        base = Path(path)
        files = {
            base.with_name(f"{base.stem}-{kind}.csv"): rows
            for kind, rows in self.csv_tables().items()
        }
        existing = [f.name for f in files if f.exists()]
        if existing and not mb.askyesno(
            "Replace files", "Replace these files?\n\n" + "\n".join(existing), parent=self
        ):
            return
        try:
            for file, rows in files.items():
                with file.open("w", newline="", encoding="utf-8") as f:
                    csv.writer(f).writerows(rows)
        except OSError as e:
            mb.showerror("Error", f"Cannot write the files: {e}", parent=self)
            return
        mb.showinfo("Exported", "Saved:\n" + "\n".join(f.name for f in files), parent=self)

    def _export_pdf(self):
        try:
            from fpdf import FPDF
        except ImportError:
            mb.showerror(
                "fpdf2 missing",
                "Please install:\npip install fpdf2\n\nAlternative: export CSV.",
                parent=self,
            )
            return

        path = fd.asksaveasfilename(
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
            0, 10, fit(f"SplitP2P - {self.view.info.name}", pdf.epw), new_x="LMARGIN", new_y="NEXT"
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
            _exp_total = sum(e.amount for _, e in self.expenses) or 1
            for _, e in self.expenses:
                pct = e.amount / _exp_total * 100
                row(
                    widths,
                    views.iso_date(e.date),
                    e.title,
                    views.category_name(e.category),
                    f"{format_amount(e.amount, self.currency)} {self.currency}",
                    self.view.label(e.payer),
                    f"{pct:.1f}%",
                )
            total = sum(e.amount for _, e in self.expenses)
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
            for _, s in self.settlements:
                row(
                    widths,
                    views.iso_date(s.date),
                    self.view.label(s.sender),
                    self.view.label(s.receiver),
                    f"{format_amount(s.amount, self.currency)} {self.currency}",
                    s.note or "",
                )
            pdf.ln(4)

        if self._incl_debt.get():
            balances, debts = self.view.balances, self.view.suggestions
            _exp_total = sum(e.amount for _, e in self.expenses) or 1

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
            for key in self.view.people:
                paid = sum(e.amount for _, e in self.expenses if e.payer == key)
                owes = sum(s.amount for _, e in self.expenses for s in e.shares if s.who == key)
                net = balances.get(key, 0)
                pct = paid / _exp_total * 100
                sign = "+" if net >= 0 else ""
                row(
                    widths,
                    self.view.label(key),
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
                        self.view.label(d.debtor),
                        "->",
                        self.view.label(d.creditor),
                        f"{format_amount(d.amount, self.currency)} {self.currency}",
                        f"{pct:.1f}%",
                    )
            else:
                pdf.set_font(font, "", 9)
                pdf.cell(0, 6, "All settled.", new_x="LMARGIN", new_y="NEXT")

        pdf.output(path)
        mb.showinfo("Exported", "PDF saved:\n" + path, parent=self)


class ActivityLogWindow(tk.Toplevel):
    """
    Shows all group changes in chronological order.

    Sources:
      1. Persistent events  - reconstructed from the records
         (who added/edited what and when)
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
    }

    def __init__(self, parent, view: views.GroupView, runtime_log: list[LogEntry]) -> None:
        super().__init__(parent)
        self.title("Activity Log")
        self.configure(bg=BG)
        set_size(self, (820, 600), (640, 420))
        self._render_timer: str | None = None
        self._build_chrome()
        self._populate(view, runtime_log)

    # ── UI ──────────────────────────────────────────────────────────

    def _build_chrome(self):
        # Header
        hdr = tk.Frame(self, bg=PANEL)
        hdr.pack(fill="x")
        lbl(hdr, "ACTIVITY LOG", fg=GREEN, font=FONT_BOLD, bg=PANEL).pack(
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

        div(self).pack(fill="x")

        # Search bar
        search_bar = tk.Frame(self, bg=PANEL, pady=5)
        search_bar.pack(fill="x")
        lbl(search_bar, "🔍", fg=FG_DIM, font=FONT, bg=PANEL, padx=8).pack(side="left")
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
        self._count_lbl = lbl(search_bar, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._count_lbl.pack(side="right", padx=10)
        ghost(search_bar, "✕", self._clear_search).pack(side="right")
        div(self).pack(fill="x")

        # Status bar
        status = tk.Frame(self, bg=PANEL)
        status.pack(fill="x", side="bottom")
        self._status_lbl = lbl(status, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._status_lbl.pack(side="left", padx=12, pady=6)
        ghost(status, "Export TXT", self._export_txt).pack(side="right", padx=8)

        # Scrollable log list
        self._canvas, self._inner = scroll_area(self)

    # ── Prepare data ───────────────────────────────────────────

    def _populate(self, view: views.GroupView, runtime_log: list[LogEntry]) -> None:
        """Combines all entries: persisted + runtime."""
        entries: list[LogEntry] = list(runtime_log)
        titles = {}
        for record in view.entries:
            c = record.content
            if isinstance(c, Expense):
                titles[record.key] = c.title
                text = f"'{c.title}'  {self._money(view, c.amount)}  "
                text += f"[{views.category_name(c.category)}]"
                kind = "Expense"
            else:
                assert isinstance(c, Settlement)
                titles[record.key] = "payment"
                text = f"{view.label(c.sender)} -> {view.label(c.receiver)}  "
                text += self._money(view, c.amount) + (f'  "{c.note}"' if c.note else "")
                kind = "Payment"
            level = "info" if record.author == view.own else "recv"
            who = view.label(record.author)
            entries.append((record.created_at, level, f"{kind} added by {who}: {text}"))
            if record.rev > 1:
                entries.append((record.updated_at, level, f"{kind} edited by {who}: {text}"))
        for target, title in titles.items():
            for record, comment in view.comments_on(target):
                text = f"[{title[:30]}] {view.label(record.author)}: {comment.text}"
                entries.append((record.created_at, "comment", text))

        # Newest first
        self._all_entries = sorted(entries, key=lambda x: x[0], reverse=True)
        self._status_lbl.configure(text=f"{len(self._all_entries)} entries total")
        self._render_all()

    @staticmethod
    def _money(view: views.GroupView, amount: int) -> str:
        return f"{format_amount(amount, view.currency)} {view.currency}"

    def _render_all(self):
        """Re-renders all entries with current filter applied."""
        if self._render_timer:
            self.after_cancel(self._render_timer)
            self._render_timer = None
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
            shown += 1
            if shown <= MAX_ROWS:
                self._render_row(ts, lvl, msg)

        total = len(self._all_entries)
        self._count_lbl.configure(text=f"{shown} of {total}" if shown < total else "")
        if shown > MAX_ROWS:
            lbl(self._inner, f"… and {shown - MAX_ROWS} older ones", fg=FG_DIM).pack(pady=8)

        if shown == 0:
            lbl(
                self._inner, "No entries." if total else "No activity yet.", fg=FG_DIM, font=FONT
            ).pack(pady=30)

        # Scroll to top
        self._canvas.update_idletasks()
        self._canvas.yview_moveto(0)

    def _render_row(self, ts: int, level: str, msg: str):
        color = self.LEVEL_COLOR.get(level, FG_MUTED)
        ts_str = views.local_time(ts, "%Y-%m-%d  %H:%M:%S")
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
        lbl(meta, ts_str, fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")
        # Human-readable level label
        level_label = {
            "info": "ACTION",
            "recv": "RECEIVED",
            "sync": "SYNC",
            "net": "NETWORK",
            "warn": "WARN",
            "comment": "COMMENT",
        }.get(level, level.upper())
        lbl(meta, level_label, fg=color, font=FONT_SMALL, bg=PANEL, padx=6).pack(side="left")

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
                lbl(msg_frame, before, fg=FG, font=FONT_SMALL, bg=PANEL).pack(side="left")
            lbl(msg_frame, match, fg=BG, font=FONT_BOLD, bg=AMBER).pack(side="left")
            if after:
                lbl(msg_frame, after, fg=FG, font=FONT_SMALL, bg=PANEL).pack(side="left")
        else:
            lbl(
                content, msg, fg=FG, font=FONT_SMALL, bg=PANEL, wraplength=640, justify="left"
            ).pack(anchor="w", pady=(2, 0))

        div(self._inner).pack(fill="x")

    # -- Live update --

    def append(self, ts: int, level: str, msg: str) -> None:
        """Adds a new entry live."""
        self._all_entries.insert(0, (ts, level, msg))
        self._status_lbl.configure(text=f"{len(self._all_entries)} entries total")
        # Only re-render if no active filter would hide this entry
        query = self._search_var.get().strip()
        flvl = self._filter_var.get()
        if not query and (flvl == "all" or flvl == level) and not self._render_timer:
            # Several events often come at once, and drawing the list is slow
            self._render_timer = self.after(200, self._render_all)

    def destroy(self) -> None:
        if self._render_timer:
            self.after_cancel(self._render_timer)
        super().destroy()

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
                ts_str = views.local_time(ts, "%Y-%m-%d %H:%M:%S")
                f.write(f"[{ts_str}] [{lvl.upper():4s}]  {msg}\n")
        mb.showinfo("Exported", "Log saved:\n" + path, parent=self)
