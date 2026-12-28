# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
The real application with the real network and real exchange rates, syncing
with a second device in the same process. This finds what only shows when
everything runs together.

It uses the local network (mDNS) and fetches exchange rates, so it is excluded
from the default `pytest` run (see addopts in pyproject.toml):

    pytest -m smoke tests/test_smoke_app.py

The data goes to a temporary folder; ~/.config/SplitP2P is not touched.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

# Needs the real Path.home at the time it is imported
import trio  # noqa: F401

from splitp2p import gui
from splitp2p import network as net
from splitp2p.attachments import FileStore
from splitp2p.crypto import generate_private_key
from tests.helpers import Person, expense, new_store, texts, use_dialog

pytestmark = pytest.mark.smoke


def _wait(app, what, condition, seconds=20):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, f"timeout: {what}"
        app.update()
        time.sleep(0.02)


def test_two_devices(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    choice = SimpleNamespace(result=("new", ("Smoke Test Trip", "EUR")))
    monkeypatch.setattr(gui, "GroupSelectDialog", lambda *_: choice)
    monkeypatch.setattr(gui, "QRShowDialog", lambda *_: None)
    config = tmp_path / ".config" / "SplitP2P" / "config.json"
    config.parent.mkdir(parents=True)
    paths = {"db_path": str(tmp_path / "a" / "a.db"), "storage_dir": str(tmp_path / "a" / "files")}
    config.write_text(json.dumps({"display_name": "Anna"} | paths))

    app = gui.App()
    ben = Person("Ben")
    store = new_store(ben)
    other = net.Network(
        store,
        ben.key,
        generate_private_key(),
        lambda event: None,
        files=FileStore(tmp_path / "b"),
        port=net.random_port(),
        internet_discovery=False,
    )
    try:
        assert app.view
        group = app.view.info.id
        store.join(ben.key, app.store.info(group).invite())
        other.start()
        _wait(app, "found by mDNS", lambda: "Ben" in texts(app._members_frame))
        assert app._net_label.cget("text") == "1 device"

        def fill(dialog):
            dialog._title.set("Dinner")
            dialog.amount.amount.set("42.50")
            dialog._save()

        use_dialog(app, app._add_expense, fill)
        _wait(app, "expense arrived", lambda: len(store.state(group).timeline()) == 1)

        other.created(store.create(group, ben.key, expense(ben, 1000, title="Taxi")))
        _wait(app, "expense shown", lambda: "Taxi" in texts(app._entry_list))
        app._sync_now()
        _wait(app, "in sync", lambda: "in sync at" in app._sync_label.cget("text"))
        assert app.store.state(group).digest() == store.state(group).digest()

        app._open_charts()
        app._open_log()
        app.update()
        other.stop()
        _wait(app, "gone", lambda: app._net_label.cget("text") == "searching")
    finally:
        other.stop()
        app.close()
        store.close()
