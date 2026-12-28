# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from splitp2p.config_manager import ConfigManager


def test_config_manager_creates_directory_and_starts_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = ConfigManager("TestApp", "config.json")
    assert cfg.config_path.exists()
    assert cfg.data == {}


def test_config_manager_set_save_load_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = ConfigManager("TestApp", "config.json")
    cfg.set("key", "value")
    cfg.save()

    reloaded = ConfigManager("TestApp", "config.json")
    assert reloaded.get("key") == "value"


def test_config_manager_get_default_and_has_key(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = ConfigManager("TestApp", "config.json")
    assert cfg.get("missing", "fallback") == "fallback"
    assert cfg.has_key("missing") is False
    cfg.set("present", 1)
    assert cfg.has_key("present") is True


def test_config_manager_delete():
    from splitp2p.config_manager import ConfigManager as CM

    cfg = CM.__new__(CM)
    cfg.data = {"a": 1}
    assert cfg.delete("a") is True
    assert cfg.delete("a") is False


def test_config_manager_invalid_json_starts_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config_dir = tmp_path / ".config" / "TestApp"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text("{not valid json")

    cfg = ConfigManager("TestApp", "config.json")
    assert cfg.data == {}
    # The broken file may contain the only copy of the user's keys
    (backup,) = config_dir.glob("config.json.corrupt-*")
    assert backup.read_text() == "{not valid json"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_config_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = ConfigManager("TestApp")
    cfg.set("private_key_hex", "aa")
    cfg.save()
    assert cfg.config_file.stat().st_mode & 0o777 == 0o600

    cfg.config_file.chmod(0o644)  # as written by older versions
    ConfigManager("TestApp")
    assert cfg.config_file.stat().st_mode & 0o777 == 0o600


def test_failed_save_keeps_previous_config(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = ConfigManager("TestApp")
    cfg.set("key", "old")
    cfg.save()
    cfg.set("key", "new")
    with (
        patch("splitp2p.config_manager.os.fsync", side_effect=OSError("disk full")),
        pytest.raises(OSError),
    ):
        cfg.save()
    assert ConfigManager("TestApp").get("key") == "old"
    assert [p.name for p in cfg.config_path.iterdir()] == ["config.json"]


def test_unreadable_config_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = ConfigManager("TestApp")
    cfg.set("key", "old")
    cfg.save()
    with patch.object(Path, "open", side_effect=PermissionError):
        broken = ConfigManager("TestApp")
    with pytest.raises(OSError):
        broken.save()
    assert ConfigManager("TestApp").get("key") == "old"
