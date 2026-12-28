# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""The real application with a real database, only without network and rates."""

import csv
import json
import sqlite3
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import trio  # noqa: F401  # needs the real Path.home when it is imported
from PIL import Image

from splitp2p import currency, dialogs, gui, reports, sync, widgets
from splitp2p import network as net
from splitp2p.invite import Invite
from splitp2p.records import (
    SPLIT_AMOUNTS,
    SPLIT_EQUAL,
    SPLIT_PERCENT,
    SPLIT_SHARES,
    Comment,
    Original,
    Settlement,
)
from tests.helpers import Person, expense, texts, use_dialog

RATES = {"USD": "1.25", "JPY": "160"}


class Boxes:
    """Stands in for tkinter.messagebox and answers every question."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []
        self.answer = True

    def _show(self, title, message, **_options):
        self.shown.append((title, message))
        return self.answer

    showinfo = showerror = showwarning = askyesno = _show

    def pop(self) -> str:
        """The only message since the last call."""
        ((_, message),) = self.shown
        self.shown.clear()
        return message


@pytest.fixture
def boxes(monkeypatch):
    boxes = Boxes()
    for module in (gui, dialogs, reports):
        monkeypatch.setattr(module, "mb", boxes)
    return boxes


@pytest.fixture
def start(tmp_path, monkeypatch, boxes):
    """Starts the app. `choices` are the answers to the list of groups."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(gui.App, "_start_network", lambda self: None)
    monkeypatch.setattr(gui, "QRShowDialog", lambda *_: None)
    monkeypatch.setattr(currency, "_fetch", lambda base: dict(RATES))
    config = tmp_path / ".config" / "SplitP2P" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "display_name": "Anna",
                "db_path": str(tmp_path / "data" / "splitp2p.db"),
                "storage_dir": str(tmp_path / "data" / "files"),
            }
        )
    )
    running: list[gui.App] = []

    def start(*choices) -> gui.App:
        answers = iter([*choices, None])
        monkeypatch.setattr(
            gui, "GroupSelectDialog", lambda *_: SimpleNamespace(result=next(answers))
        )
        app = gui.App()
        app.report_callback_exception = _raise  # type: ignore[assignment]
        running.append(app)
        return app

    yield start
    for app in running:
        if app.tk is not None and not getattr(app, "closed", False):
            app.close()


def _raise(_type, value, _traceback):
    raise value


@pytest.fixture
def app(start):
    app = start(("new", ("Trip", "EUR")))
    app.rates = RATES
    return app


@pytest.fixture
def ben():
    return Person("Ben")


@pytest.fixture
def group(app, ben):
    """The id of the open group, with Ben as second member."""
    group = app.view.info.id
    ben.join(app.store, group)
    app.refresh()
    return group


def _me(app) -> bytes:
    return app.view.own


def _only(app):
    (record,) = app.view.entries
    return record


# -- Expenses --------------------------------------------------------------


def _fill(dialog, title="Dinner", amount="10,00"):
    dialog._title.set(title)
    dialog.amount.amount.set(amount)


def _choose(dialog, mode, values):
    dialog._mode.set(mode)
    dialog._show_split_fields()
    for who, text in values.items():
        dialog._values[mode][who].set(text)


def test_add_edit_and_delete_an_expense(app, group, ben, boxes):
    use_dialog(app, app._add_expense, lambda d: (_fill(d), d._save()))
    content = _only(app).content
    assert (content.title, content.amount, content.split_mode) == ("Dinner", 1000, SPLIT_EQUAL)
    assert {s.who: s.amount for s in content.shares} == {_me(app): 500, ben.me: 500}
    assert "Dinner" in texts(app._entry_list)
    assert "Total: 10.00 EUR  ·  1 expenses  ·  0 payments" in app._total_label.cget("text")
    assert "Ben -> Anna" in texts(app._debt_frame)
    assert "+5.00 EUR" in texts(app._balance_frame)

    # Nothing changed: the same content again
    use_dialog(app, lambda: app.edit_entry(_only(app)), lambda d: d._save())
    assert _only(app).content == content
    use_dialog(app, lambda: app.edit_entry(_only(app)), lambda d: (_fill(d, "Lunch"), d._save()))
    assert (_only(app).content.title, _only(app).rev) == ("Lunch", 3)

    boxes.answer = False
    app.delete_entry(_only(app))
    assert app.view.entries
    boxes.answer = True
    app.delete_entry(_only(app))
    assert not app.view.entries
    assert "No expenses yet." in texts(app._entry_list)


@pytest.mark.parametrize(
    "mode, anna, bens, expected",
    [
        (SPLIT_AMOUNTS, "7.50", "2,50", (750, 250)),
        (SPLIT_PERCENT, "33.33", "66.67", (333, 667)),
        (SPLIT_SHARES, "3", "1", (750, 250)),
        (SPLIT_SHARES, "1", "0", (1000, 0)),
    ],
)
def test_split_modes_survive_editing(app, group, ben, mode, anna, bens, expected):
    def enter(dialog):
        _fill(dialog)
        _choose(dialog, mode, {_me(app): anna, ben.me: bens})
        dialog._save()

    use_dialog(app, app._add_expense, enter)
    content = _only(app).content
    amounts = {s.who: s.amount for s in content.shares}
    assert (amounts[_me(app)], amounts[ben.me]) == expected
    use_dialog(app, lambda: app.edit_entry(_only(app)), lambda d: d._save())
    assert _only(app).content == content


def test_split_preview(app, group, ben):
    def check(dialog):
        _fill(dialog, amount="0.01")
        shown = texts(dialog)
        dialog._save()
        amounts = {s.who: s.amount for s in _only(app).content.shares}
        assert "= 0.01 EUR" in shown
        assert "= 0.00 EUR" in shown
        # The spare cent goes to the person shown in the preview
        payer = next(who for who, amount in amounts.items() if amount)
        assert dialog_previews[payer] == "= 0.01 EUR"

    dialog_previews = {}

    def remember(dialog):
        _fill(dialog, amount="0.01")
        for who, (_, preview) in dialog._fields.items():
            dialog_previews[who] = preview.cget("text")
        check(dialog)

    use_dialog(app, app._add_expense, remember)

    def rest(dialog):
        _fill(dialog)
        _choose(dialog, SPLIT_AMOUNTS, {_me(app): "3", ben.me: "8"})
        assert dialog._split_label.cget("text") == "Too much: 1.00 EUR"
        _choose(dialog, SPLIT_PERCENT, {_me(app): "30", ben.me: "60"})
        assert dialog._split_label.cget("text") == "Remaining: 10.00 %"
        dialog._values[SPLIT_PERCENT][ben.me].set("x")
        assert "Enter a value" in dialog._split_label.cget("text")

    use_dialog(app, app._add_expense, rest)


def test_invalid_input_keeps_the_dialog_open(app, group, ben, boxes):
    def enter(dialog):
        for title, amount, part in (
            ("", "10", "description"),
            ("Dinner", "", "valid amount"),
            ("Dinner", "1.234", "valid amount"),
            ("Dinner", "0", "valid amount"),
            ("x" * 121, "5", "description"),
        ):
            _fill(dialog, title, amount)
            dialog._save()
            assert part in boxes.pop().lower()
        _fill(dialog)
        dialog._date.day.set("32")
        dialog._save()
        assert "no such date" in boxes.pop()
        dialog._date.day.set("01")
        _choose(dialog, SPLIT_AMOUNTS, {_me(app): "1", ben.me: "1"})
        dialog._save()
        boxes.pop()
        for selected in dialog._selected.values():
            selected.set(False)
        dialog._save()
        boxes.pop()
        assert dialog.winfo_exists()

    use_dialog(app, app._add_expense, enter)
    assert not app.view.entries


def test_foreign_currency(app, group):
    def enter(dialog):
        dialog.amount.currency.set("USD")
        _fill(dialog, amount="10")
        assert (dialog.amount.rate.get(), dialog.amount.converted.get()) == ("0.8", "8.00")
        dialog.amount.converted.set("7.93")  # what the bank has charged
        dialog._save()

    use_dialog(app, app._add_expense, enter)
    content = _only(app).content
    assert (content.amount, content.original) == (793, Original(1000, "USD", "0.8"))
    assert "originally: 10.00 USD" in texts(app._entry_list)

    use_dialog(app, lambda: app.edit_entry(_only(app)), lambda d: d._save())
    assert _only(app).content == content

    def back(dialog):
        dialog.amount.currency.set("EUR")
        dialog._save()

    use_dialog(app, lambda: app.edit_entry(_only(app)), back)
    assert (_only(app).content.amount, _only(app).content.original) == (1000, None)


def test_rates_name_their_source(app, group, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    assert currency.ATTRIBUTION in texts(app)
    label = widgets.link(app, currency.ATTRIBUTION, currency.ATTRIBUTION_URL)
    label.pack()
    app.update()
    label.event_generate("<Button-1>")
    assert opened == [currency.ATTRIBUTION_URL]
    use_dialog(app, app._add_expense, lambda d: _shows_source(d))


def _shows_source(dialog):
    dialog.amount.currency.set("USD")
    assert currency.ATTRIBUTION in texts(dialog)


def test_currency_without_rate_can_be_entered_by_hand(app, group, boxes):
    def enter(dialog):
        dialog.amount.currency.set("KWD")
        _fill(dialog, amount="1.234")
        dialog._save()
        assert "exchange rate" in boxes.pop()
        dialog.amount.rate.set("3")
        assert dialog.amount.converted.get() == "3.70"
        dialog._save()

    use_dialog(app, app._add_expense, enter)
    assert _only(app).content.original == Original(1234, "KWD", "3")


def test_members_of_the_same_name_can_be_told_apart(app, group):
    other = Person("Anna")
    other.join(app.store, group)
    app.refresh()
    labels = [app.view.label(key) for key in app.view.people]
    assert len(set(labels)) == 3

    def enter(dialog):
        _fill(dialog)
        dialog._payer.set(app.view.label(other.me))
        dialog._save()

    use_dialog(app, app._add_expense, enter)
    assert _only(app).content.payer == other.me
    assert _only(app).author == _me(app)
    assert "entered by" in texts(app._entry_list)


def test_attachments(app, group, tmp_path, monkeypatch, boxes):
    picture, text = tmp_path / "bill.png", tmp_path / "x.txt"
    Image.new("RGB", (20, 20), "red").save(picture)
    text.write_text("no")
    monkeypatch.setattr(dialogs.fd, "askopenfilenames", lambda **_: [str(picture), str(text)])

    def enter(dialog):
        _fill(dialog)
        dialog._pick_files()
        assert "x.txt" in boxes.pop()
        dialog._pick_files()  # the same again
        boxes.pop()
        assert "bill.png" in texts(dialog)
        dialog._save()

    use_dialog(app, app._add_expense, enter)
    (file,) = _only(app).content.attachments
    assert app.files.has(file.hash)
    assert "📎 1" in texts(app._entry_list)
    app.show_details(_only(app))
    dialogs.show_attachment(app, app.files, file)
    window = app.winfo_children()[-1]
    assert window.title() == "bill.png"
    window.destroy()
    monkeypatch.setattr(dialogs.fd, "asksaveasfilename", lambda **_: str(tmp_path / "copy.png"))
    dialogs.save_attachment(app, app.files, file)
    assert (tmp_path / "copy.png").read_bytes() == app.files.path(file.hash).read_bytes()

    app.delete_entry(_only(app))
    assert not app.files.has(file.hash)


# -- Payments --------------------------------------------------------------


def test_payment_from_a_suggestion(app, group, ben, boxes):
    app.store.create(group, app._key, expense(ben, 900, shares={_me(app): 900}))
    app.refresh()
    assert "-9.00 EUR" in texts(app._balance_frame)
    (transfer,) = app.view.suggestions
    prefill = Settlement(transfer.debtor, transfer.creditor, transfer.amount, 1)
    use_dialog(app, lambda: app._add_settlement(prefill), lambda d: d._save())
    assert not app.view.suggestions
    assert "All settled" in texts(app._debt_frame)

    (payment,) = (r for r, _ in app.view.settlements())

    def edit(dialog):
        dialog._to.set(dialog._from.get())
        dialog._save()
        boxes.pop()
        dialog._to.set("Ben")
        dialog.amount.amount.set("4")
        dialog._save()

    use_dialog(app, lambda: app.edit_entry(payment), edit)
    assert app.view.balances[ben.me] == 500


def test_new_payment_starts_with_what_i_owe(app, group, ben):
    def check(dialog):
        assert (dialog._from.get(), dialog._to.get()) == ("Anna", "Ben")

    use_dialog(app, app._add_settlement, check)


def test_payment_needs_somebody_else(app, boxes):
    app._add_settlement()
    assert "two people" in boxes.pop()


# -- Details and comments --------------------------------------------------


def test_details_follow_changes(app, group, ben):
    record = app.store.create(group, app._key, expense(ben, 1000, shares={ben.me: 1000}))
    app.refresh()
    app.show_details(record)
    app.show_details(record)
    (window,) = app._details
    window.comment.insert("1.0", "  Was it that much?\n")
    window._send()
    assert "Was it that much?" in texts(window)
    assert window.comment.get("1.0", "end").strip() == ""
    window._send()  # nothing to send
    ((mine, _),) = app.view.comments_on(record.key)

    def edit(dialog):
        dialog.text.insert("end", " Yes.")
        dialog._confirm()

    use_dialog(app, lambda: window._edit_comment(mine, "It was."), edit)
    assert "It was. Yes." in texts(window)

    answer = ben.sign(app.store, group, Comment(_me(app), record.id, "Fine", 2))
    app.store.receive(group, [answer.to_envelope()])
    app.refresh()
    assert "Fine" in texts(window)
    assert "💬 2" in texts(app._entry_list)
    window._delete_comment(app.view.comments_on(record.key)[0][0])
    assert "It was" not in texts(window)

    app.delete_entry(app.view.entry(record.key))
    assert not window.winfo_exists()
    assert app._details == []


def test_entries_of_others_can_not_be_changed(app, group, ben):
    record = ben.sign(app.store, group, expense(ben))
    app.store.receive(group, [record.to_envelope()])
    app.refresh()
    app.show_details(app.view.entries[0])
    shown = texts(app._details[0])
    assert "Only Ben can change this entry" in shown
    assert "Edit" not in shown
    assert "✎" not in texts(app._entry_list)


# -- List ------------------------------------------------------------------


def test_filters_and_paging(app, group, ben):
    for i in range(120):
        payer = ben.me if i % 2 else _me(app)
        content = expense(ben, 100, title=f"Item {i}", shares={payer: 100}, category=1 + i % 2)
        app.store.create(group, app._key, content)
    app.store.create(group, app._key, Settlement(ben.me, _me(app), 5, 1, note="cash"))
    app.refresh()
    assert "Show more (21 older entries)" in texts(app._entry_list)
    app._show_more()
    assert "Show more" not in texts(app._entry_list)

    app._search_text.set("item 11")
    assert app._result_count.cget("text") == "11 of 121"
    app._filter_category.set(gui.CATEGORIES[1])
    assert app._result_count.cget("text") == "5 of 121"
    app._reset_filters()
    app._search_text.set("cash")
    assert app._result_count.cget("text") == "1 of 121"
    app._search_text.set("nothing like that")
    assert "No results." in texts(app._entry_list)
    app._reset_filters()
    assert app._result_count.cget("text") == ""
    app._filter_member.set("Ben")
    assert app._result_count.cget("text") == ""  # Ben has paid everything


# -- Reports ---------------------------------------------------------------


def test_csv(app, group, ben, tmp_path, monkeypatch):
    app.store.create(group, app._key, expense(ben, 1000, title="=1+1", note="-x\ny"))
    app.store.create(group, app._key, Settlement(_me(app), ben.me, 250, 1, note="@x"))
    app.refresh()
    monkeypatch.setattr(reports.fd, "asksaveasfilename", lambda **_: str(tmp_path / "trip.csv"))
    use_dialog(app, app._open_export, lambda d: d._export_csv())

    def read(kind):
        with (tmp_path / f"trip-{kind}.csv").open(newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    ((dinner,), (split,), (payment,), (debt,)) = map(
        read, ("expenses", "splits", "payments", "debts")
    )
    assert (dinner["Description"], dinner["Note"]) == ("'=1+1", "'-x\ny")
    assert (dinner["Amount"], dinner["Date"], dinner["Paid by"]) == ("10.00", "2024-10-04", "Ben")
    assert split["Expense id"] == dinner["Id"]
    assert (payment["Note"], payment["Amount"]) == ("'@x", "2.50")
    assert (debt["From"], debt["Amount"]) == ("Ben", "2.50")


def test_pdf(app, group, ben, tmp_path, monkeypatch):
    for i in range(60):
        app.store.create(group, app._key, expense(ben, title=f"Käse {i} 🧀 " + "long " * 20))
    app.store.create(group, app._key, Settlement(_me(app), ben.me, 250, 1, note="a\nb"))
    app.refresh()
    path = tmp_path / "trip.pdf"
    monkeypatch.setattr(reports.fd, "asksaveasfilename", lambda **_: str(path))
    use_dialog(app, app._open_export, lambda d: d._export_pdf())
    assert path.read_bytes().startswith(b"%PDF")


def test_charts_and_log(app, group, ben, boxes, tmp_path, monkeypatch):
    app._open_charts()  # empty group
    app.store.create(group, app._key, expense(ben))
    app.store.create(group, app._key, Settlement(_me(app), ben.me, 250, 1))
    app.refresh()
    app._open_charts()
    app.update()
    charts = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)]
    assert all("Charts" in w.title() for w in charts)
    for window in charts:
        window.destroy()

    app._add_log("net", "before")
    app._open_log()
    app._add_log("warn", "after")
    path = tmp_path / "log.txt"
    monkeypatch.setattr(reports.fd, "asksaveasfilename", lambda **_: str(path))
    app._log_window._export_txt()
    text = path.read_text(encoding="utf-8")
    for part in ("before", "after", "Dinner"):
        assert part in text
    for i in range(gui.MAX_LOG + 10):
        app._add_log("net", str(i))
    assert len(app._log) == gui.MAX_LOG


# -- Groups ----------------------------------------------------------------


def test_group_list(app, group):
    second = app.store.create_group(app._key, "Trip", "USD")
    groups = app.store.groups()

    def show(use):
        result = []

        def open_it():
            result.append(dialogs.GroupSelectDialog(app, groups, second.hex()).result)

        use_dialog(app, open_it, use)
        return result[0]

    assert show(lambda d: d._open()) == ("open", second)
    assert show(lambda d: d._remove()) == ("delete", second)
    assert show(lambda d: d.destroy()) is None

    def new(name):
        def use(dialog):
            def fill(inner):
                inner.name.set(name)
                inner._confirm()

            use_dialog(app, dialog._new, fill)

        return use

    assert show(new(" Kreta ")) == ("new", ("Kreta", "EUR"))

    def rename(dialog):
        def fill(inner):
            inner.name.set("Rome")
            inner._confirm()

        use_dialog(app, dialog._rename, fill)

    assert show(rename) == ("rename", (second, "Rome"))

    def cancelled(dialog):
        use_dialog(app, dialog._new, lambda inner: inner.destroy())
        assert app.grab_current() is dialog  # still modal

    assert show(cancelled) is None
    labels = [gui.views.group_label(groups, g) for g in groups]
    assert len(set(labels)) == 2


def test_new_group_needs_a_name(app, boxes):
    def use(dialog):
        dialog._confirm()
        assert "1 to" in boxes.pop()
        assert dialog.result is None

    use_dialog(app, lambda: dialogs.NewGroupDialog(app), use)


def test_joining(app, group, boxes):
    invite = Invite.new(b"s" * 32, "USD", "Kreta")

    def paste(text):
        def use(dialog):
            dialog._text.insert("1.0", text)
            dialog._import_text()
            if dialog.winfo_exists():
                assert "Invalid" in dialog._status.cget("text")

        return use

    use_dialog(app, app._join_group, paste("rubbish"))
    assert app.view.info.id == group
    use_dialog(app, app._join_group, paste(invite.to_uri()))
    assert "Kreta" in boxes.pop()
    assert (app.view.info.id, app.view.currency) == (invite.keys.id, "USD")
    assert "Kreta" in app._group_badge.cget("text")
    # Joining a known group just opens it
    use_dialog(app, app._join_group, paste(app.store.info(group).invite().to_uri()))
    assert app.view.info.id == group
    assert len(app.store.groups()) == 2


def test_declined_invitation(app, group, boxes):
    boxes.answer = False

    def use(dialog):
        dialog._text.insert("1.0", Invite.new(b"s" * 32, "USD", "Kreta").to_uri())
        dialog._import_text()

    use_dialog(app, app._join_group, use)
    assert len(app.store.groups()) == 1


def test_invitation_shows_a_code(app):
    invite = app.store.info(app.view.info.id).invite()

    def use(dialog):
        assert "read all of the group's expenses" in texts(dialog)
        assert Invite.parse(dialog._payload) == invite

    use_dialog(app, lambda: dialogs.QRShowDialog(app, invite), use)


def test_other_group_closes_details_and_resets_filters(app, group, ben):
    record = app.store.create(group, app._key, expense(ben))
    app.refresh()
    app.show_details(record)
    app._filter_member.set("Ben")
    app.open_group(app.store.create_group(app._key, "Kreta", "USD"))
    assert app._details == []
    assert app._filter_member.get() == "All"
    assert app.view.entries == []


def test_rename_and_delete_group(start, monkeypatch):
    app = start(("new", ("Trip", "EUR")))
    first = app.view.info.id
    second = app.store.create_group(app._key, "Kreta", "EUR")
    answers = iter([("rename", (first, "Rome")), ("delete", first), ("open", second)])
    monkeypatch.setattr(gui, "GroupSelectDialog", lambda *_: SimpleNamespace(result=next(answers)))
    app._select_group()
    assert app.view.info.id == second
    assert [g.id for g in app.store.groups()] == [second]


# -- Start and settings ----------------------------------------------------


def test_cancelling_the_group_list_at_the_start_quits(start):
    assert not start().running


def test_restart(start):
    app = start(("new", ("Trip", "EUR")))
    group, key = app.view.info.id, app.view.own
    app.close()
    app.closed = True
    app = start(("open", group))
    assert app.view.own == key
    assert app.view.info.name == "Trip"


def test_second_instance(app, start, boxes):
    second = start()
    assert "running" in boxes.pop()
    assert not second.running


def test_old_database_is_kept(start, tmp_path, boxes):
    old = tmp_path / "data" / "splitp2p.db"
    old.parent.mkdir()
    db = sqlite3.connect(old)
    db.execute("CREATE TABLE expenses (id TEXT)")
    db.commit()
    db.close()
    before = old.read_bytes()
    app = start(("new", ("Trip", "EUR")))
    assert "stays untouched" in boxes.pop()
    assert old.read_bytes() == before
    assert (tmp_path / "data" / "splitp2p-v2.db").exists()
    assert app.files.folder == tmp_path / "data" / "files-v2"
    app.close()
    app.closed = True
    start(("open", app.view.info.id))  # no question any more
    assert not boxes.shown


def test_lost_private_key(start, tmp_path, boxes):
    app = start(("new", ("Trip", "EUR")))
    group, old = app.view.info.id, app.view.own
    app.close()
    app.closed = True
    config = tmp_path / ".config" / "SplitP2P" / "config.json"
    data = json.loads(config.read_text())
    del data["private_key_hex"]
    config.write_text(json.dumps(data))

    boxes.answer = False
    app = start()
    assert not app.running
    app.close()
    app.closed = True
    boxes.answer = True
    boxes.shown.clear()
    app = start(("open", group))
    assert "another private key" in boxes.pop()
    assert app.view.own != old
    assert set(app.view.members) == {old, app.view.own}


def test_name_is_asked_at_the_first_start(app, boxes):
    def use(dialog):
        dialog._confirm()
        boxes.pop()
        dialog.name.set(" Anna ")
        dialog._confirm()
        assert dialog.result == "Anna"

    use_dialog(app, lambda: gui.NameDialog(app), use)


def test_rename_only_in_some_groups(app, group, boxes):
    other = app.store.create_group(app._key, "Kreta", "EUR")

    def use(dialog):
        dialog.name.set("")
        dialog._save()
        boxes.pop()
        dialog.name.set("Anne")
        dialog.rename_in[other].set(False)
        dialog._save()

    use_dialog(app, app._open_settings, use)
    names = {g: app.store.state(g).members()[_me(app)][0] for g in (group, other)}
    assert names == {group: "Anne", other: "Anna"}
    assert app.own_name == "Anne"
    assert "Anne" in app._identity_label.cget("text")


def test_storage_setup(app, tmp_path, boxes):
    def use(dialog):
        dialog._db_path.set("")
        dialog._confirm()
        boxes.pop()
        dialog._db_path.set(str(tmp_path / "a" / "x.db"))
        dialog._confirm()
        assert dialog.result["db_path"] == str(tmp_path / "a" / "x.db")

    defaults = gui.default_paths()
    use_dialog(app, lambda: dialogs.StorageSetupDialog(app, defaults), use)
    assert (tmp_path / "a").is_dir()


# -- Network ---------------------------------------------------------------


class FakeNetwork:
    peer_id = "12D3KooWx"
    port = 12_345
    is_online = True

    def __init__(self, *_args, **options) -> None:
        self.options = options
        self.peers: tuple[tuple[bytes, bytes | None], ...] = ()
        self.relayed = 0
        self.sent: list = []
        self.connected: list = []

    def status(self, _group):
        return sync.GroupStatus(self.peers, 1_000 if self.peers else None, self.relayed)

    def created(self, record):
        self.sent.append(record)

    def groups_changed(self):
        self.sent.append("groups")

    def sync_now(self):
        self.sent.append("sync")

    def connect_to_peer(self, address):
        self.connected.append(address)

    def start(self):
        pass

    def stop(self):
        self.is_online = False


@pytest.fixture
def network(app, group):
    app.network = FakeNetwork()
    app._show_sync_status()
    return app.network


def test_relayed_devices_are_told_apart(app, network, ben):
    assert app.why_file_is_missing() == "waiting for another device"
    network.peers = ((b"peer", ben.me),)
    network.relayed = 1
    app._show_sync_status()
    assert app._net_label.cget("text") == "1 device via relay"
    assert app.why_file_is_missing() == "waiting for a direct connection"
    network.peers += ((b"other", None),)
    app._show_sync_status()
    assert app._net_label.cget("text") == "2 devices, 1 via relay"
    assert app.why_file_is_missing() == "waiting for another device"


def test_sync_status(app, network, group, ben):
    assert app._net_label.cget("text") == "searching"
    network.peers = ((b"peer", ben.me),)
    app._on_network_event(sync.PeersChanged(group))
    assert app._net_label.cget("text") == "1 device"
    assert "in sync at" in app._sync_label.cget("text")
    app._sync_now()
    assert app._sync_label.cget("text") == "Syncing..."
    app._on_network_event(sync.Synced(group, b"peer"))
    assert "in sync at" in app._sync_label.cget("text")
    network.is_online = False
    app._show_sync_status()
    assert app._net_label.cget("text") == "offline"


def test_own_changes_are_sent(app, network, group):
    use_dialog(app, app._add_expense, lambda d: (_fill(d), d._save()))
    assert network.sent == [_only(app)]


def test_received_changes_appear(app, network, group, ben):
    app.store.receive(group, [ben.sign(app.store, group, expense(ben)).to_envelope()])
    app._on_network_event(sync.Changed(group))
    app._poll()
    assert "Dinner" in texts(app._entry_list)


def test_other_events(app, network, group, boxes):
    app._on_network_event(net.Online("12D3KooWx"))
    app._on_network_event(sync.OwnReplaced(group, (_me(app), b"i" * 16)))
    app._on_network_event(sync.GroupFull(group))
    app._on_network_event(sync.GroupFull(group))
    assert "limit" in boxes.pop()  # only once
    app._on_network_event(sync.Changed(b"other group"))
    assert not app._refresh_wanted


def test_connect_dialog(app, network, boxes):
    def use(dialog):
        dialog.address.set("nonsense")
        dialog._connect()
        assert "Invalid address" in boxes.pop()
        dialog.address.set("192.168.1.42:12345")
        dialog._connect()
        assert len(network.connected) == 1
        app._on_network_event(net.ConnectResult("192.168.1.42", "refused"))
        assert dialog.status.cget("text") == "Failed: refused"
        app._on_network_event(net.ConnectResult("192.168.1.42", ""))
        assert dialog.status.cget("text") == "Connected."

    use_dialog(app, app._connect_device, use)
    assert app.on_connect_result is None


def test_offline(app, boxes):
    app._sync_now()
    boxes.pop()
    app._connect_device()
    boxes.pop()


def test_late_events_of_a_replaced_network_are_ignored(app, group, monkeypatch):
    monkeypatch.undo()
    created = []

    def create(store, key, network_key, on_event, **options):
        network = FakeNetwork(**options)
        created.append((network, on_event))
        return network

    monkeypatch.setattr(net, "Network", create)
    app._start_network()
    app.save_settings(app.settings()["db_path"], app.settings()["storage_dir"], True)
    (first, old_events), (second, events) = created
    assert not first.is_online
    assert app.network is second
    assert second.options["internet_discovery"]
    assert first.options["port"] == second.options["port"]  # the address stays the same
    old_events(sync.Changed(group))
    app._poll()
    seen: list[net.NetworkEvent] = []
    monkeypatch.setattr(app, "_on_network_event", seen.append)
    old_events(net.Online("x"))
    events(net.Online("y"))
    app._poll()
    assert seen == [net.Online("y")]


class FakeCamera:
    """Shows an empty picture first, then the code."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.frames = 0
        self.released = False

    def isOpened(self) -> bool:
        return True

    def read(self):
        import numpy as np
        import qrcode

        self.frames += 1
        if self.frames < 3:
            return True, np.full((480, 640, 3), 255, np.uint8)
        code: Any = qrcode.make(self.text)
        return True, np.array(code.get_image().convert("RGB"))

    def release(self) -> None:
        self.released = True


def _scan(app, monkeypatch, camera, until):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.setattr(cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(dialogs.mb, "askyesno", lambda *_a, **_k: True)
    seen: list[str] = []

    def act(dialog):
        dialog._scan_camera()
        end = time.monotonic() + 10
        while time.monotonic() < end and dialog.winfo_exists() and not until(dialog):
            dialog.update()
            time.sleep(0.01)
        if dialog.winfo_exists():
            seen.append(dialog._status.cget("text"))
            dialog.destroy()

    monkeypatch.setattr(dialogs.QRImportDialog, "wait_window", act)
    return dialogs.QRImportDialog(app), seen


def test_invitation_is_scanned_with_the_camera(app, monkeypatch):
    invite = Invite.new(b"s" * 32, "EUR", "Trip")
    camera = FakeCamera(invite.to_uri())
    dialog, _ = _scan(app, monkeypatch, camera, lambda _dialog: False)
    assert dialog.result == invite
    assert camera.released


def test_camera_stops_with_the_dialog(app, monkeypatch):
    camera = FakeCamera("")
    camera.frames = -1_000_000  # never gets to the code
    _scan(app, monkeypatch, camera, lambda dialog: dialog._picture is not None)
    end = time.monotonic() + 5
    while not camera.released and time.monotonic() < end:
        time.sleep(0.01)
    assert camera.released


def test_missing_camera_is_reported(app, monkeypatch):
    camera = FakeCamera("")
    camera.isOpened = lambda: False  # type: ignore[method-assign]
    _, seen = _scan(app, monkeypatch, camera, lambda dialog: dialog._stop_camera is None)
    assert seen == ["Camera not found."]
