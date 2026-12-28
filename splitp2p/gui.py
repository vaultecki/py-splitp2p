# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
The main window. It owns the store and the network; dialogs.py and reports.py
hold everything that opens in a window of its own.

Other threads never touch Tk: they put functions into a queue that the main
window empties regularly.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
import tkinter as tk
import tkinter.messagebox as mb
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from splitp2p import currency, sync, views
from splitp2p import network as net
from splitp2p.attachments import FileStore
from splitp2p.config_manager import data_dir
from splitp2p.crypto import generate_private_key, private_key_from_bytes, private_key_to_bytes
from splitp2p.currency import format_amount
from splitp2p.dialogs import (
    DetailWindow,
    Dialog,
    ExpenseDialog,
    GroupSelectDialog,
    QRImportDialog,
    QRShowDialog,
    SettlementDialog,
    StorageSetupDialog,
    path_row,
)
from splitp2p.records import (
    CATEGORIES,
    MAX_NAME,
    Expense,
    Record,
    Settlement,
    ValidationError,
    clean,
    is_line,
)
from splitp2p.reports import ActivityLogWindow, ChartsWindow, ExportDialog, LogEntry
from splitp2p.storage import AlreadyRunningError, ForeignDatabaseError, Store, StoreError, now_ms
from splitp2p.widgets import (
    AMBER,
    BG,
    BORDER,
    FG_DIM,
    FG_MUTED,
    FONT_BOLD,
    FONT_LARGE,
    FONT_MONO,
    FONT_SMALL,
    GREEN,
    PANEL,
    PURPLE,
    RED,
    apply_theme,
    btn,
    caption,
    checkbutton,
    combobox,
    div,
    entry,
    ghost,
    lbl,
    link,
    px,
    scroll_area,
    set_size,
)

if TYPE_CHECKING:
    from nacl.signing import SigningKey

    from splitp2p.invite import Invite

logger = logging.getLogger(__name__)

POLL_MS = 100  # how often results of other threads are picked up
PAGE = 100  # entries shown at once; Tk gets slow with thousands
MAX_LOG = 500
SYNC_PATIENCE = 15_000  # ms until "Syncing..." gives up


def default_paths() -> dict[str, str]:
    base = data_dir()
    return {"db_path": str(base / "splitp2p.db"), "storage_dir": str(base / "attachments")}


class App(tk.Tk):
    # Set by _open_storage() before anything uses them
    store: Store
    files: FileStore
    _key: SigningKey
    _network_key: SigningKey

    def __init__(self) -> None:
        from splitp2p.config_manager import ConfigManager

        super().__init__(className="SplitP2P")
        self.withdraw()
        self.title("SplitP2P")
        with contextlib.suppress(tk.TclError):  # missing if installed as a package
            self._icon = tk.PhotoImage(file=Path(__file__).with_name("icon.png"))
            self.iconphoto(True, self._icon)
        self.configure(bg=BG)
        apply_theme(self)
        set_size(self, (1020, 720), (760, 520))
        self.protocol("WM_DELETE_WINDOW", self.quit)

        self.view: views.GroupView | None = None  # the open group
        self.rates: dict[str, str] = {}
        self.network: net.Network | None = None
        self.on_connect_result: Callable[[str], None] | None = None
        self._from_threads: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._refresh_wanted = False
        self._syncing: str | None = None  # timer while waiting for a sync
        self._full_groups: set[bytes] = set()  # already reported
        self._shown_entries = PAGE
        self._details: list[DetailWindow] = []
        self._log: list[LogEntry] = []
        self._log_window: ActivityLogWindow | None = None
        self._search_text = tk.StringVar()
        self._filter_category = tk.StringVar(value="All")
        self._filter_member = tk.StringVar(value="All")
        self._build_ui()

        self._cfg = ConfigManager("SplitP2P", "config.json")
        self._poll()
        # False if the user gives up here: quit() has no effect before mainloop()
        self.running = self._open_storage() and self._ensure_profile()
        if self.running:
            self._start_network()
            self._select_group()

    def close(self) -> None:
        """Frees port and database. Must be called after the main loop."""
        self._stop_network()
        self.after_cancel(self._poll_timer)
        if hasattr(self, "store"):
            self.store.close()
        self.destroy()

    # ------------------------------------------------------------------
    # Other threads
    # ------------------------------------------------------------------

    def from_thread(self, action: Callable[[], None]) -> None:
        """Runs something in the GUI. The only method other threads may call."""
        self._from_threads.put(action)

    def _poll(self) -> None:
        for _ in range(self._from_threads.qsize()):
            try:
                self._from_threads.get()()
            except Exception:
                logger.exception("Error while handling an event")
        if self._refresh_wanted:
            self._refresh_wanted = False
            self.refresh()
        self._poll_timer = self.after(POLL_MS, self._poll)

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._build_header()
        paned = tk.PanedWindow(self, orient="horizontal", bg=BORDER, sashwidth=1, sashrelief="flat")
        paned.pack(fill="both", expand=True)
        self._build_sidebar(paned)
        self._build_main(paned)

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=PANEL)
        header.pack(fill="x")
        # First what must not be cut off in a narrow window
        for text, command in (
            ("⚙ Settings", self._open_settings),
            ("🔑 Groups", self._select_group),
            ("📤 Invite", self._show_invitation),
            ("📥 Join", self._join_group),
            ("🔗 Connect", self._connect_device),
        ):
            ghost(header, text, command).pack(side="right", padx=4, pady=6)
        lbl(header, "SplitP2P", fg=GREEN, font=("Segoe UI", 14, "bold"), bg=PANEL).pack(
            side="left", padx=16, pady=12
        )
        self._group_badge = lbl(header, "", fg=AMBER, font=FONT_BOLD, bg=PANEL)
        self._group_badge.pack(side="left", padx=4)
        self._identity_label = lbl(header, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._identity_label.pack(side="left", padx=4)
        self._net_dot = lbl(header, "●", fg=FG_DIM, font=("Segoe UI", 9), bg=PANEL)
        self._net_dot.pack(side="left", padx=(12, 0))
        self._net_label = lbl(header, "offline", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._net_label.pack(side="left", padx=(3, 0))

    def _build_sidebar(self, paned) -> None:
        side = tk.Frame(paned, bg=PANEL, width=px(self, 250))
        side.pack_propagate(False)
        paned.add(side, minsize=px(self, 200))

        def section(title: str) -> tk.Frame:
            head = tk.Frame(side, bg=PANEL)
            head.pack(fill="x", pady=(8, 0))
            lbl(head, title, fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=14).pack(side="left")
            frame = tk.Frame(side, bg=PANEL)
            frame.pack(fill="x", padx=12, pady=6)
            div(side).pack(fill="x")
            return frame

        self._members_frame = section("MEMBERS")
        self._balance_frame = section("MY BALANCE")
        self._debt_frame = section("OPEN DEBTS")
        rates = section("EXCHANGE RATES")
        self._rates_frame = tk.Frame(rates, bg=PANEL)
        self._rates_frame.pack(fill="x")
        self._rates_age = lbl(rates, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._rates_age.pack(anchor="w")
        link(rates, currency.ATTRIBUTION, currency.ATTRIBUTION_URL, bg=PANEL).pack(anchor="w")
        button: dict = {"bg": BORDER, "fg": FG_MUTED, "font": FONT_SMALL}
        btn(rates, "↻ Refresh", lambda: self._load_rates(force=True), **button).pack(
            fill="x", pady=4
        )
        frame = section("SYNC")
        self._sync_label = lbl(
            frame, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, wraplength=210, justify="left"
        )
        self._sync_label.pack(anchor="w")
        btn(frame, "⟳ Sync now", self._sync_now, **button).pack(fill="x", pady=4)

    def _build_main(self, paned) -> None:
        main = tk.Frame(paned, bg=BG)
        paned.add(main, minsize=px(self, 500))

        toolbar = tk.Frame(main, bg=PANEL)
        toolbar.pack(fill="x")
        ghost(toolbar, "📋 Log", self._open_log).pack(side="right", padx=4, pady=6)
        ghost(toolbar, "📊 Charts", self._open_charts).pack(side="right", padx=4, pady=6)
        ghost(toolbar, "⬇ Export", self._open_export).pack(side="right", padx=4, pady=6)
        ghost(toolbar, "+ Payment", self._add_settlement).pack(side="right", padx=4, pady=6)
        btn(toolbar, "+ Expense", self._add_expense).pack(side="right", padx=8, pady=6)
        lbl(
            toolbar, "EXPENSES & PAYMENTS", fg=FG_DIM, font=FONT_SMALL, bg=PANEL, padx=16, pady=10
        ).pack(side="left")
        div(main).pack(fill="x")

        search = tk.Frame(main, bg=PANEL, pady=5)
        search.pack(fill="x")
        lbl(search, "🔍", fg=FG_DIM, bg=PANEL, padx=8).pack(side="left")
        entry(search, self._search_text, bg=BORDER, bd=4, width=22).pack(side="left", padx=(0, 10))
        lbl(search, "Category:", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")
        combobox(search, self._filter_category, ["All", *CATEGORIES], width=16).pack(
            side="left", padx=(2, 10)
        )
        lbl(search, "Person:", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")
        self._member_filter = combobox(search, self._filter_member, ["All"], width=16)
        self._member_filter.pack(side="left", padx=(2, 10))
        for var in (self._search_text, self._filter_category, self._filter_member):
            var.trace_add("write", self._filters_changed)
        ghost(search, "✕ Reset", self._reset_filters).pack(side="left")
        self._result_count = lbl(search, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._result_count.pack(side="right", padx=10)
        div(main).pack(fill="x")

        status = tk.Frame(main, bg=PANEL)
        status.pack(fill="x", side="bottom")
        self._total_label = lbl(status, "", fg=FG_MUTED, font=FONT_SMALL, bg=PANEL)
        self._total_label.pack(side="right", padx=16, pady=8)
        self._status_label = lbl(status, "", fg=FG_DIM, font=FONT_SMALL, bg=PANEL)
        self._status_label.pack(side="left", padx=16, pady=8)
        self._canvas, self._entry_list = scroll_area(main)

    # ------------------------------------------------------------------
    # Start
    # ------------------------------------------------------------------

    def _open_storage(self) -> bool:
        defaults = default_paths()
        db_path = self._cfg.get("db_path", defaults["db_path"])
        folder = self._cfg.get("storage_dir", defaults["storage_dir"])
        if not self._cfg.has_key("db_path"):
            dialog = StorageSetupDialog(self, {"db_path": db_path, "storage_dir": folder})
            if dialog.result:
                db_path, folder = dialog.result["db_path"], dialog.result["storage_dir"]
            self._save_config(db_path=db_path, storage_dir=folder)
        try:
            try:
                self.store = Store(db_path)
            except ForeignDatabaseError:
                old = Path(db_path)
                db_path = str(old.with_name(f"{old.stem}-v2{old.suffix}"))
                folder = str(Path(folder).with_name(f"{Path(folder).name}-v2"))
                self.store = Store(db_path)
                self._save_config(db_path=db_path, storage_dir=folder)
                mb.showinfo(
                    "New data format",
                    "This version stores and syncs data in a new format, the same as the Rust "
                    "version of SplitP2P. Groups of the old format can't be taken over; please "
                    "create them again and invite the members anew.\n\n"
                    f"Your old data stays untouched in\n{old}",
                )
            self.files = FileStore(folder)
        except AlreadyRunningError as e:
            mb.showerror("SplitP2P", str(e))
            return False
        except (StoreError, OSError) as e:
            mb.showerror("SplitP2P", f"Cannot open the database {db_path}:\n\n{e}")
            return False
        return True

    def _save_config(self, **values: object) -> None:
        for key, value in values.items():
            self._cfg.set(key, value)
        self._cfg.save()

    def _load_key(self, name: str) -> SigningKey:
        stored = self._cfg.get(name)
        if stored:
            return private_key_from_bytes(bytes.fromhex(stored))
        key = generate_private_key()
        self._save_config(**{name: private_key_to_bytes(key).hex()})
        return key

    def _ensure_profile(self) -> bool:
        """Makes sure that name and key are there. False if the user gives up."""
        self._key = self._load_key("private_key_hex")
        self._network_key = self._load_key("network_key_hex")
        profile = self.store.profile
        if profile and not self.store.can_sign(self._key):
            if not mb.askyesno(
                "Other identity",
                "The entries in this database were made with another private key than the one "
                "in the configuration.\n\nContinue with a new identity? You then appear in "
                "your groups as an additional person and can't change earlier entries any more. "
                "Choose No if you can restore the old configuration file.",
                icon="warning",
                default="no",
            ):
                return False
            self.store.set_profile(self._key, profile[1])
            for info in self.store.groups():
                self.store.rename_member(info.id, self._key, profile[1])
        elif not profile:
            name = clean(self._cfg.get("display_name", ""))
            if not is_line(name, MAX_NAME):
                name = NameDialog(self).result
            if not name:
                return False
            self.store.set_profile(self._key, name)
        return True

    @property
    def own_name(self) -> str:
        return self.store.profile[1] if self.store.profile else ""

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------

    def _select_group(self) -> None:
        while True:
            last = self._cfg.get("last_group", "")
            result = GroupSelectDialog(self, self.store.groups(), last).result
            if result is None:
                # Without an open group there is nothing to go back to
                if self.view is None:
                    self.running = False
                    self.quit()
                return
            action, value = result
            try:
                if action == "open":
                    return self.open_group(value)
                if action == "join":
                    return self._join(value)
                if action == "new":
                    self.open_group(self.store.create_group(self._key, *value))
                    self._groups_changed()
                    self.after(300, self._show_invitation)
                    return
                if action == "rename":
                    self.store.rename_group(*value)
                    self._group_renamed()
                elif action == "delete":
                    self._delete_group(value)
            except StoreError as e:
                mb.showerror("Error", str(e), parent=self)

    def _delete_group(self, group_id: bytes) -> None:
        self.files.remove(self.store.delete_group(group_id))
        self._groups_changed()
        if self.view and self.view.info.id == group_id:
            self.view = None
            self._close_windows()
            self.withdraw()

    def _group_renamed(self) -> None:
        if self.view:
            self.open_group(self.view.info.id)

    def _groups_changed(self) -> None:
        if self.network:
            self.network.groups_changed()

    def open_group(self, group_id: bytes) -> None:
        if self.view is None or self.view.info.id != group_id:
            self._close_windows()
            self._reset_filters()
        self.view = views.load(self.store, group_id)
        self._save_config(last_group=group_id.hex())
        label = views.group_label(self.store.groups(), self.view.info)
        self._group_badge.configure(text=f"[{label}  ·  {self.view.currency}]")
        self._identity_label.configure(text=f"{self.own_name}  ·  {self.view.own.hex()[:8]}")
        self.deiconify()
        self._load_rates()
        self.refresh()

    def _close_windows(self) -> None:
        """Windows that show the group that was open."""
        for window in [*self._details, self._log_window]:
            if window and window.winfo_exists():
                window.destroy()
        self._details, self._log_window = [], None

    def _show_invitation(self) -> None:
        if self.view:
            QRShowDialog(self, self.store.info(self.view.info.id).invite())

    def _join_group(self) -> None:
        if invite := QRImportDialog(self).result:
            try:
                self._join(invite)
            except StoreError as e:
                mb.showerror("Error", str(e), parent=self)

    def _join(self, invite: Invite) -> None:
        """A known group is just opened."""
        group_id = self.store.join(self._key, invite)
        self._groups_changed()
        self.open_group(group_id)

    # ------------------------------------------------------------------
    # Own changes
    # ------------------------------------------------------------------

    def change(
        self, action: Callable[[Store, bytes, SigningKey], Record], parent=None
    ) -> Record | None:
        """
        Changes something in the open group and tells the other devices.
        Shows errors and returns None then.
        """
        try:
            return self._change(action)
        except (StoreError, ValidationError) as e:
            mb.showerror("Error", str(e), parent=parent or self)
            return None

    def _change(self, action: Callable[[Store, bytes, SigningKey], Record]) -> Record:
        assert self.view is not None
        record = action(self.store, self.view.info.id, self._key)
        if self.network:
            self.network.created(record)
        self.refresh()
        return record

    def _add_expense(self) -> None:
        if self.view:
            ExpenseDialog(
                self,
                self.view,
                self.rates,
                self.files,
                lambda id_, expense: self._change(
                    lambda store, group, key: store.create(group, key, expense, id_)
                ),
            )

    def _add_settlement(self, prefill: Settlement | None = None) -> None:
        if self.view and len(self.view.people) < 2:
            mb.showinfo(
                "Nobody else here",
                "A payment needs two people. Invite the others first.",
                parent=self,
            )
        elif self.view:
            SettlementDialog(
                self,
                self.view,
                self.rates,
                lambda settlement: self._change(
                    lambda store, group, key: store.create(group, key, settlement)
                ),
                prefill,
            )

    def edit_entry(self, record: Record) -> None:
        if self.view is None:
            return

        def save(content: Expense | Settlement) -> Record:
            return self._change(
                lambda store, group, key: store.change(group, key, record.key, content)
            )

        if isinstance(record.content, Expense):
            ExpenseDialog(self, self.view, self.rates, self.files, lambda id_, e: save(e), record)
        elif isinstance(record.content, Settlement):
            SettlementDialog(self, self.view, self.rates, save, record.content, editing=True)

    def delete_entry(self, record: Record) -> None:
        title = (
            f"'{record.content.title}'" if isinstance(record.content, Expense) else "this payment"
        )
        if mb.askyesno("Delete", f"Delete {title} for all members?", parent=self):
            self.change(lambda store, group, key: store.delete(group, key, record.key))

    # ------------------------------------------------------------------
    # Showing the group
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        if self.view is None:
            return
        self.files.remove(self.store.take_unused_files())
        self.view = view = views.load(self.store, self.view.info.id)
        self._render_members(view)
        self._render_balance(view)
        self._render_debts(view)
        self._render_entries(view)
        self._show_sync_status()
        expenses = [e for _, e in view.expenses()]
        total = format_amount(sum(e.amount for e in expenses), view.currency)
        text = (
            f"Total: {total} {view.currency}  ·  {len(expenses)} expenses  ·  "
            f"{len(view.entries) - len(expenses)} payments"
        )
        self._total_label.configure(text=text)
        if view.damaged:
            self._status_label.configure(
                text=f"⚠ {view.damaged} damaged entries in the database are left out", fg=AMBER
            )
        for window in self._details:
            if window.winfo_exists():
                window.refresh()
        self._details = [w for w in self._details if w.winfo_exists()]

    def _members_online(self, view: views.GroupView) -> set[bytes]:
        if not self.network:
            return set()
        return {member for _, member in self.network.status(view.info.id).peers if member}

    def _render_members(self, view: views.GroupView) -> None:
        for widget in self._members_frame.winfo_children():
            widget.destroy()
        online = self._members_online(view)
        for key in view.people:
            if key not in view.members:
                continue
            row = tk.Frame(self._members_frame, bg=PANEL)
            row.pack(fill="x", pady=1)
            here = key == view.own or key in online
            lbl(row, "●", fg=GREEN if here else FG_DIM, font=("Segoe UI", 8), bg=PANEL).pack(
                side="left"
            )
            lbl(row, view.label(key), font=FONT_SMALL, bg=PANEL).pack(side="left", padx=4)
            if key == view.own:
                lbl(row, "(you)", fg=FG_DIM, font=FONT_SMALL, bg=PANEL).pack(side="left")

    def _render_balance(self, view: views.GroupView) -> None:
        for widget in self._balance_frame.winfo_children():
            widget.destroy()
        net_balance = view.balances.get(view.own, 0)
        if not net_balance:
            lbl(self._balance_frame, "All settled ✓", fg=GREEN, font=FONT_SMALL, bg=PANEL).pack(
                anchor="w"
            )
            return
        text = f"{format_amount(net_balance, view.currency)} {view.currency}"
        lbl(
            self._balance_frame,
            f"+{text}" if net_balance > 0 else text,
            fg=GREEN if net_balance > 0 else RED,
            font=FONT_BOLD,
            bg=PANEL,
        ).pack(anchor="w")
        lbl(
            self._balance_frame,
            "you are owed" if net_balance > 0 else "you owe",
            fg=FG_DIM,
            font=FONT_SMALL,
            bg=PANEL,
        ).pack(anchor="w")

    def _render_debts(self, view: views.GroupView) -> None:
        for widget in self._debt_frame.winfo_children():
            widget.destroy()
        if not view.suggestions:
            lbl(self._debt_frame, "All settled ✓", fg=GREEN, font=FONT_SMALL, bg=PANEL).pack(
                anchor="w"
            )
        for t in view.suggestions:
            is_mine = view.own in (t.debtor, t.creditor)
            color = RED if t.debtor == view.own else GREEN if is_mine else FG_MUTED
            frame = tk.Frame(self._debt_frame, bg=PANEL)
            frame.pack(fill="x", pady=2)
            lbl(
                frame,
                f"{view.label(t.debtor)} -> {view.label(t.creditor)}",
                fg=color,
                font=FONT_SMALL,
                bg=PANEL,
                wraplength=180,
                justify="left",
            ).pack(anchor="w")
            row = tk.Frame(frame, bg=PANEL)
            row.pack(fill="x")
            amount = f"{format_amount(t.amount, view.currency)} {view.currency}"
            lbl(row, amount, fg=color, font=FONT_BOLD, bg=PANEL).pack(side="left")
            if is_mine:
                payment = Settlement(t.debtor, t.creditor, t.amount, views.today())
                ghost(row, "✓ paid", partial(self._add_settlement, payment)).pack(
                    side="left", padx=6
                )

    # -- List of entries --

    def _filters_changed(self, *_) -> None:
        self._shown_entries = PAGE
        if self.view:
            self._render_entries(self.view)
            self._canvas.yview_moveto(0)

    def _reset_filters(self) -> None:
        self._search_text.set("")
        self._filter_category.set("All")
        self._filter_member.set("All")

    def _matches(self, view: views.GroupView, record: Record, person: bytes | None) -> bool:
        query = self._search_text.get().lower().strip()
        category = self._filter_category.get()
        content = record.content
        if isinstance(content, Expense):
            name = views.category_name(content.category)
            people = {record.author, content.payer, *(s.who for s in content.shares)}
            texts = [content.title, name, content.note or ""]
        elif isinstance(content, Settlement):
            name = ""
            people = {content.sender, content.receiver}
            texts = [*(view.label(p) for p in people), content.note or ""]
        else:
            return False
        return (
            (category == "All" or category == name)
            and (person is None or person in people)
            and (not query or any(query in text.lower() for text in texts))
        )

    def _render_entries(self, view: views.GroupView) -> None:
        for widget in self._entry_list.winfo_children():
            widget.destroy()
        labels = {view.label(key): key for key in view.people}
        self._member_filter.configure(values=["All", *labels])
        person = labels.get(self._filter_member.get())
        found = [r for r in view.entries if self._matches(view, r, person)]
        filtered = len(found) < len(view.entries)
        self._result_count.configure(
            text=f"{len(found)} of {len(view.entries)}" if filtered else ""
        )
        if not found:
            text = "No results." if view.entries else "No expenses yet."
            lbl(self._entry_list, text, fg=FG_DIM).pack(pady=40)
        for record in found[: self._shown_entries]:
            self._render_entry(view, record)
        if len(found) > self._shown_entries:
            rest = len(found) - self._shown_entries
            ghost(self._entry_list, f"Show more ({rest} older entries)", self._show_more).pack(
                pady=12
            )

    def _show_more(self) -> None:
        self._shown_entries += PAGE
        if self.view:
            self._render_entries(self.view)

    def _render_entry(self, view: views.GroupView, record: Record) -> None:
        content = record.content
        assert isinstance(content, Expense | Settlement)
        is_expense = isinstance(content, Expense)
        bg, color = (PANEL, GREEN) if is_expense else (BG, PURPLE)
        row = tk.Frame(self._entry_list, bg=bg, padx=16, pady=9)
        row.pack(fill="x", pady=1)
        right = tk.Frame(row, bg=bg)
        right.pack(side="right", anchor="n")
        left = tk.Frame(row, bg=bg)
        left.pack(side="left", fill="x", expand=True)

        def wrap(event) -> None:
            for label in left.winfo_children():
                label["wraplength"] = event.width

        left.bind("<Configure>", wrap)

        def small(text: str, fg: str = FG_DIM) -> None:
            lbl(left, text, fg=fg, font=FONT_SMALL, bg=bg, justify="left").pack(anchor="w")

        creator = view.label(record.author)
        if isinstance(content, Expense):
            lbl(left, content.title, font=FONT_BOLD, bg=bg, justify="left").pack(anchor="w")
            about = f"{view.label(content.payer)} paid  ·  {views.iso_date(content.date)}"
            about += f"  ·  {views.category_name(content.category)}"
            is_involved = record.author == content.payer
        else:
            text = f"↔  {view.label(content.sender)} paid {view.label(content.receiver)}"
            lbl(left, text, fg=color, font=FONT_BOLD, bg=bg, justify="left").pack(anchor="w")
            about = views.iso_date(content.date)
            is_involved = record.author in (content.sender, content.receiver)
        if not is_involved:
            about += f"  ·  entered by {creator}"
        if record.rev > 1:
            about += "  ·  edited"
        small(about)
        if isinstance(content, Expense):
            shares = [
                f"{view.label(s.who)}: {format_amount(s.amount, view.currency)}"
                for s in content.shares[:8]
            ]
            more = f"  and {len(content.shares) - 8} more" if len(content.shares) > 8 else ""
            small("   ".join(shares) + more, FG_MUTED)
        if o := content.original:
            small(f"originally: {format_amount(o.amount, o.currency)} {o.currency}", AMBER)
        if content.note:
            note = content.note.split("\n")[0]
            small(note[:100] + ("…" if note != content.note or len(note) > 100 else ""))

        amount = f"{format_amount(content.amount, view.currency)} {view.currency}"
        lbl(right, amount, fg=color, font=FONT_LARGE, bg=bg).pack(anchor="e")
        buttons = tk.Frame(right, bg=bg)
        buttons.pack(anchor="e")
        marks = []
        if isinstance(content, Expense) and content.attachments:
            marks.append(f"📎 {len(content.attachments)}")
        if comments := view.comments_on(record.key):
            marks.append(f"💬 {len(comments)}")
        ghost(buttons, "  ".join([*marks, "Details"]), partial(self.show_details, record)).pack(
            side="left", padx=2
        )
        if record.author == view.own:
            ghost(buttons, "✎", partial(self.edit_entry, record)).pack(side="left", padx=2)
            ghost(buttons, "✕", partial(self.delete_entry, record)).pack(side="left", padx=2)
        div(self._entry_list).pack(fill="x")

    def show_details(self, record: Record) -> None:
        for window in self._details:
            if window.winfo_exists() and window.key == record.key:
                window.lift()
                return
        self._details.append(DetailWindow(self, record.key))

    # ------------------------------------------------------------------
    # Exchange rates
    # ------------------------------------------------------------------

    def _load_rates(self, force: bool = False) -> None:
        """From the database at once, and new ones in the background if needed."""
        assert self.view is not None
        base = self.view.currency
        self.rates, fetched_at = self.store.rates(base)
        self._render_rates(fetched_at)
        if force:
            self._status_label.configure(text="Fetching rates...", fg=AMBER)

        def work() -> None:
            rates, ok = currency.load_rates(self.store, base, force)
            self.from_thread(lambda: show(rates, ok))

        def show(rates: dict[str, str], ok: bool) -> None:
            if self.view is None or self.view.currency != base:
                return
            self.rates = rates
            self._render_rates(self.store.rates(base)[1])
            if force:
                text = "✓ Rates updated" if ok else "⚠ Exchange rates are not available right now"
                self._status_label.configure(text=text, fg=GREEN if ok else RED)

        threading.Thread(target=work, daemon=True, name="rates").start()

    def _render_rates(self, fetched_at: int | None) -> None:
        assert self.view is not None
        self._rates_age.configure(text=f"Updated: {currency.age_text(fetched_at)}")
        for widget in self._rates_frame.winfo_children():
            widget.destroy()
        for code in ("EUR", "USD", "GBP", "CHF", "JPY", "SEK"):
            rate = currency.exchange_rate(code, self.view.currency, self.rates)
            if code == self.view.currency or rate is None:
                continue
            text = f"1 {code} = {rate[:9].rstrip('.')} {self.view.currency}"
            lbl(self._rates_frame, text, fg=FG_MUTED, font=FONT_SMALL, bg=PANEL).pack(anchor="w")

    # ------------------------------------------------------------------
    # Network
    # ------------------------------------------------------------------

    def _start_network(self) -> None:
        port = int(self.store.setting("port") or 0)
        if not port:
            port = net.random_port()
            self.store.set_setting("port", str(port))

        def on_event(event: net.NetworkEvent) -> None:
            # Late events of a network that has been replaced are ignored
            self.from_thread(
                lambda: self._on_network_event(event) if self.network is network else None
            )

        network = net.Network(
            self.store,
            self._key,
            self._network_key,
            on_event,
            files=self.files,
            port=port,
            internet_discovery=self._cfg.get("internet_discovery", False),
        )
        self.network = network
        network.start()

    def _stop_network(self) -> None:
        network, self.network = self.network, None
        if network:
            network.stop()

    def _on_network_event(self, event: net.NetworkEvent) -> None:
        group = getattr(event, "group", None)
        is_open = self.view is not None and self.view.info.id == group
        match event:
            case net.Online():
                self._add_log("net", f"Online as {event.peer_id}" if event.peer_id else "Offline")
                self._show_sync_status()
            case net.ConnectResult():
                result = f"failed: {event.error}" if event.error else "connected"
                self._add_log("net", f"Connect to {event.address[-60:]}: {result}")
                if self.on_connect_result:
                    self.on_connect_result(event.error)
            case sync.Changed() | sync.FileReceived() if is_open:
                self._refresh_wanted = True
            case sync.PeersChanged() if is_open and self.view:
                online = self._members_online(self.view)
                names = ", ".join(sorted(self.view.label(key) for key in online)) or "nobody"
                self._add_log("net", f"Connected with: {names}")
                self._render_members(self.view)
                self._show_sync_status()
            case sync.Synced() if is_open:
                self._stop_waiting()
            case sync.GroupFull() if group not in self._full_groups:
                self._full_groups.add(event.group)
                self._add_log("warn", "A received entry was left out: the group is full.")
                mb.showwarning(
                    "Group is full",
                    f"The group '{self.store.info(event.group).name}' has reached the limit of "
                    f"{self.store.max_records} entries. Further ones can't be stored on this "
                    "device.",
                    parent=self,
                )
            case sync.OwnReplaced():
                self._add_log(
                    "warn",
                    "One of your entries was replaced by another version. Do you use the same "
                    "identity on two devices?",
                )

    def why_file_is_missing(self) -> str:
        status = self.network.status(self.view.info.id) if self.network and self.view else None
        if status and status.peers and status.relayed == len(status.peers):
            return "waiting for a direct connection"
        return "waiting for another device"

    def _show_sync_status(self) -> None:
        """What the network does for the open group."""
        network = self.network
        if not network or not network.is_online:
            self._net_dot.configure(fg=FG_DIM)
            self._net_label.configure(text="offline")
            self._sync_label.configure(text="offline", fg=FG_DIM)
            return
        status = network.status(self.view.info.id) if self.view else sync.GroupStatus()
        n = len(status.peers)
        self._net_dot.configure(fg=GREEN if n else AMBER)
        devices = f"{n} device{'s' if n != 1 else ''}"
        if status.relayed:
            devices += " via relay" if status.relayed == n else f", {status.relayed} via relay"
        self._net_label.configure(text=devices if n else "searching", fg=FG_MUTED)
        if self._syncing:
            self._sync_label.configure(text="Syncing...", fg=AMBER)
            return
        last = (
            f"in sync at {views.local_time(status.last_sync, '%H:%M')}"
            if status.last_sync
            else "not synced since the start"
        )
        self._sync_label.configure(
            text=last if n else f"no device of this group connected, {last}",
            fg=GREEN if n and status.last_sync else FG_DIM,
        )

    def _sync_now(self) -> None:
        if not self.network or not self.network.is_online:
            mb.showinfo("Offline", "The network is not running.", parent=self)
            return
        self.network.sync_now()
        if self.view and self.network.status(self.view.info.id).peers:
            self._stop_waiting()
            self._syncing = self.after(SYNC_PATIENCE, self._stop_waiting)
        self._show_sync_status()

    def _stop_waiting(self) -> None:
        if self._syncing:
            self.after_cancel(self._syncing)
            self._syncing = None
        self._show_sync_status()

    def _connect_device(self) -> None:
        if not self.network or not self.network.is_online:
            mb.showinfo("Offline", "The network is not running.", parent=self)
            return
        ConnectDialog(self, self.network)

    # ------------------------------------------------------------------
    # Other windows
    # ------------------------------------------------------------------

    def _open_settings(self) -> None:
        SettingsDialog(self)

    def rename_self(self, name: str, groups: list[bytes]) -> None:
        """StoreError if the name is not possible."""
        self.store.set_profile(self._key, name)
        for group_id in groups:
            record = self.store.rename_member(group_id, self._key, name)
            if self.network:
                self.network.created(record)
        if self.view:
            self.open_group(self.view.info.id)

    def settings(self) -> dict[str, object]:
        return self._cfg.get_all()

    def save_settings(self, db_path: str, storage_dir: str, internet: bool) -> None:
        restart = internet != self._cfg.get("internet_discovery", False)
        self._save_config(db_path=db_path, storage_dir=storage_dir, internet_discovery=internet)
        if restart:
            self._stop_network()
            self._start_network()
            self._show_sync_status()

    def _add_log(self, level: str, message: str) -> None:
        item = (now_ms(), level, message)
        self._log = [*self._log[-MAX_LOG + 1 :], item]
        if self._log_window and self._log_window.winfo_exists():
            self._log_window.append(*item)

    def _open_log(self) -> None:
        if self._log_window and self._log_window.winfo_exists():
            self._log_window.lift()
        elif self.view:
            self._log_window = ActivityLogWindow(self, self.view, self._log)

    def _open_charts(self) -> None:
        if self.view:
            ChartsWindow(self, self.view)

    def _open_export(self) -> None:
        if self.view:
            ExportDialog(self, self.view)


# ---------------------------------------------------------------------------
# Dialogs that belong to the app itself
# ---------------------------------------------------------------------------


class NameDialog(Dialog):
    """Asks for the name at the first start."""

    def __init__(self, parent) -> None:
        super().__init__(parent, "Welcome")
        self.heading("YOUR NAME", "The members of your groups will see it.")
        self.name = tk.StringVar()
        field = entry(self, self.name, width=36)
        field.pack(padx=28)
        field.focus_set()
        self.buttons("NEXT", self._confirm)
        self.wait_window()

    def _confirm(self) -> None:
        name = clean(self.name.get())
        if not is_line(name, MAX_NAME):
            self.error(f"The name must have 1 to {MAX_NAME} characters.")
            return
        self.result = name
        self.destroy()


class SettingsDialog(Dialog):
    def __init__(self, app: App) -> None:
        super().__init__(app, "Settings")
        self._app = app
        settings = app.settings()

        self.heading("IDENTITY")
        frame = tk.Frame(self, bg=BG, padx=28)
        frame.pack(fill="x")
        caption(frame, "DISPLAY NAME")
        self.name = tk.StringVar(value=app.own_name)
        entry(frame, self.name).pack(fill="x", pady=(2, 6))
        self.rename_in: dict[bytes, tk.BooleanVar] = {}
        groups = app.store.groups()
        if groups:
            caption(frame, "A NEW NAME IS USED IN FUTURE GROUPS AND IN:")
        for info in groups:
            self.rename_in[info.id] = tk.BooleanVar(value=True)
            checkbutton(frame, views.group_label(groups, info), self.rename_in[info.id]).pack(
                anchor="w"
            )
        caption(frame, "PUBLIC KEY", pady=4)
        key = app.store.profile[0].hex() if app.store.profile else ""
        lbl(frame, key, fg=FG_DIM, font=FONT_MONO, wraplength=400, justify="left").pack(anchor="w")

        self.heading("STORAGE LOCATION")
        frame = tk.Frame(self, bg=BG, padx=28)
        frame.pack(fill="x")
        self.db_path = tk.StringVar(value=str(settings.get("db_path", "")))
        self.folder = tk.StringVar(value=str(settings.get("storage_dir", "")))
        path_row(self, frame, "DATABASE FILE", self.db_path)
        path_row(self, frame, "ATTACHMENT FOLDER", self.folder, is_dir=True)
        lbl(
            frame,
            "⚠  Changes take effect on next start. Please move data files manually.",
            fg=AMBER,
            font=FONT_SMALL,
            justify="left",
            wraplength=400,
        ).pack(anchor="w")

        self.heading("NETWORK")
        frame = tk.Frame(self, bg=BG, padx=28)
        frame.pack(fill="x")
        self.internet = tk.BooleanVar(value=bool(settings.get("internet_discovery", False)))
        checkbutton(frame, "Find group members over the internet", self.internet).pack(anchor="w")
        lbl(
            frame,
            "Uses the public IPFS network. It publishes this device's IP address under a "
            "key only group members can compute, and asks your router to open a port. "
            "If two devices can't reach each other directly, their encrypted connection runs "
            "through a relay of that network, which passes on entries but no receipts.",
            fg=FG_DIM,
            font=FONT_SMALL,
            justify="left",
            wraplength=400,
        ).pack(anchor="w")
        self.buttons("Save", self._save)
        self.wait_window()

    def _save(self) -> None:
        db_path, folder = self.db_path.get().strip(), self.folder.get().strip()
        if not db_path or not folder:
            self.error("Both paths must be specified.")
            return
        name = clean(self.name.get())
        if name != self._app.own_name:
            try:
                self._app.rename_self(name, [g for g, var in self.rename_in.items() if var.get()])
            except (StoreError, ValidationError) as e:
                self.error(e)
                return
        self._app.save_settings(db_path, folder, self.internet.get())
        self.result = True
        self.destroy()


class ConnectDialog(Dialog):
    """
    Connects to a device by its address, for when it is not found in the local
    network by itself (other subnet, virtual machine, VPN).
    """

    def __init__(self, app: App, network: net.Network) -> None:
        from splitp2p.discovery import lan_ipv4_addresses

        super().__init__(app, "Connect to a device")
        self._app = app
        self._network = network
        self.heading(
            "CONNECT TO A DEVICE",
            "Enter the address shown in this window on the other device.\n"
            "Examples:  192.168.1.42:12345   [2001:db8::1]:12345\n"
            "           /ip4/192.168.1.42/tcp/12345/p2p/12D3KooW...",
        )
        frame = tk.Frame(self, bg=BG, padx=28)
        frame.pack(fill="x")
        caption(frame, "ADDRESS")
        self.address = tk.StringVar()
        entry(frame, self.address, font=FONT_MONO, width=56).pack(fill="x", pady=(2, 4))
        self.status = lbl(frame, "", fg=FG_DIM, font=FONT_SMALL)
        self.status.pack(anchor="w")

        ips = lan_ipv4_addresses()
        caption(frame, "YOUR ADDRESS (enter on the other device)")
        short = [f"{ip}:{network.port}" for ip in ips]
        lbl(
            frame,
            "\n".join(short) or "no local network found",
            fg=FG_MUTED,
            font=FONT_MONO,
            bg=PANEL,
            padx=6,
            pady=4,
            justify="left",
        ).pack(anchor="w", fill="x", pady=2)
        if ips:
            full = f"/ip4/{ips[0]}/tcp/{network.port}/p2p/{network.peer_id}"
            row = tk.Frame(frame, bg=BG)
            row.pack(anchor="w")
            ghost(row, "Copy address", partial(self._copy, short[0])).pack(side="left")
            ghost(row, "Copy full address (for the Rust version)", partial(self._copy, full)).pack(
                side="left", padx=6
            )
        self.buttons("Connect", self._connect)
        app.on_connect_result = self._show_result
        self.wait_window()
        app.on_connect_result = None

    def _copy(self, text: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)

    def _connect(self) -> None:
        try:
            address = net.parse_peer_address(self.address.get())
        except ValueError as e:
            self.error(f"Invalid address: {e}")
            return
        self.status.configure(text="Connecting...", fg=AMBER)
        self._network.connect_to_peer(address)

    def _show_result(self, error: str) -> None:
        self.status.configure(
            text=f"Failed: {error}" if error else "Connected.", fg=RED if error else GREEN
        )


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------


def run() -> None:
    app = App()
    if app.running:
        app.mainloop()
    app.close()


if __name__ == "__main__":
    run()
