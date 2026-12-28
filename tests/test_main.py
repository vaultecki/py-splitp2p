# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import logging
import os

from splitp2p import __main__ as main


def test_the_log_is_private_and_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MAX_LOG_BYTES", 200)
    path = tmp_path / "SplitP2P" / "splitp2p.log"
    handler = main.PrivateLog(path)
    for number in range(50):
        handler.emit(logging.LogRecord("x", logging.INFO, "", 0, f"Line {number}", (), None))
    handler.close()
    files = sorted(path.parent.iterdir())
    assert [f.name for f in files] == ["splitp2p.log", "splitp2p.log.1"]
    assert path.read_text(encoding="utf-8").endswith("Line 49\n")
    assert all(f.stat().st_size <= 200 for f in files)
    if os.name == "posix":
        assert all(f.stat().st_mode & 0o777 == 0o600 for f in files)


def _set_up(monkeypatch, data_dir):
    """Without the handlers of pytest, which would keep ours from being added."""
    monkeypatch.setattr(main, "data_dir", lambda: data_dir)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    level = logging.getLogger().level
    main._setup_logging()
    logging.getLogger().setLevel(level)
    for handler in logging.getLogger().handlers:
        handler.close()
    return logging.getLogger().handlers


def test_the_log_is_not_in_the_start_folder(tmp_path, monkeypatch):
    start = tmp_path / "start"
    start.mkdir()
    monkeypatch.chdir(start)
    assert len(_set_up(monkeypatch, tmp_path / "data")) == 2
    assert (tmp_path / "data" / "splitp2p.log").exists()
    assert not list(start.iterdir())


def test_the_app_starts_without_a_log_file(tmp_path, monkeypatch):
    (tmp_path / "file").touch()
    assert len(_set_up(monkeypatch, tmp_path / "file")) == 1
