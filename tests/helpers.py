# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""Groups with several members in one store, without any network."""

from collections.abc import Callable
from typing import Any

from splitp2p.crypto import generate_private_key, public_key
from splitp2p.records import SPLIT_AMOUNTS, Expense, Member, Record, Share, sign_record
from splitp2p.storage import Store


class Person:
    def __init__(self, name: str) -> None:
        self.name = name
        self.key = generate_private_key()
        self.me = public_key(self.key)

    def sign(self, store: Store, group: bytes, content=None, **fields) -> Record:
        """A record as it would arrive from this person's device."""
        values: dict[str, Any] = {
            "rev": 1,
            "created_at": 1_000,
            "updated_at": 1_000,
            "id": b"i" * 16,
        }
        currency = store.info(group).currency
        return sign_record(self.key, group, currency, content=content, **(values | fields))

    def join(self, store: Store, group: bytes) -> None:
        record = self.sign(store, group, Member(self.name), id=bytes(16))
        store.receive(group, [record.to_envelope()])


def new_store(owner: Person, path=":memory:") -> Store:
    store = Store(path)
    store.set_profile(owner.key, owner.name)
    return store


def expense(payer: Person, amount: int = 1000, title: str = "Dinner", shares=None, **fields):
    shares = shares or {payer.me: amount}
    values: dict[str, Any] = {
        "date": 20_000,
        "category": 1,
        "split_mode": SPLIT_AMOUNTS,
        "shares": tuple(Share(who, part) for who, part in sorted(shares.items())),
    }
    return Expense(title, amount, payer.me, **(values | fields))


def use_dialog(app, open_it: Callable[[], object], use: Callable[[Any], object]) -> None:
    """
    Opens a modal dialog and works with it. It is always closed afterwards:
    opening one blocks until then, so a failure would hang the tests.
    """
    failed: list[BaseException] = []

    def step() -> None:
        dialog = app.grab_current()
        try:
            assert dialog is not None, "no dialog has opened"
            use(dialog)
        except BaseException as e:
            failed.append(e)
        finally:
            if dialog and dialog.winfo_exists():
                dialog.destroy()

    timer = app.after(50, step)
    open_it()
    app.after_cancel(timer)
    if failed:
        raise failed[0]


def texts(widget) -> str:
    """Everything that can be read in a window."""
    found = []
    for child in widget.winfo_children():
        if child.winfo_class() in ("Label", "Button", "Checkbutton", "Radiobutton"):
            found.append(str(child.cget("text")))
        found.append(texts(child))
    return "\n".join(t for t in found if t)
