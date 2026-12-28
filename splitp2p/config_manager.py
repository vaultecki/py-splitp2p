# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Configuration Manager Module - Handles persistent application configuration storage.

This module provides persistent configuration storage with automatic
directory creation and error handling.
"""

import json
import logging
import os
import stat
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def data_dir() -> Path:
    """Where the database, the receipts and the log are, unless configured otherwise."""
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / "SplitP2P"
    return Path.home() / ".local" / "share" / "SplitP2P"


class ConfigManager:
    """
    Manages application configuration with JSON file storage.

    Features:
    - Automatic config directory creation
    - Platform-specific paths (Windows/Linux/macOS)
    - Safe loading with fallback to empty config
    - Type-safe get/set operations
    """

    def __init__(self, app_name: str = "ThaOTP", filename: str = "config.json"):
        """
        Initialize the configuration manager.

        Args:
            app_name: application name for the config directory
            filename: configuration filename
        """
        self.app_name = app_name
        self.config_path = self._get_config_path(app_name)
        self.config_file = self.config_path / filename
        self.data: dict[str, Any] = {}
        self._unreadable = False
        self._ensure_directory_exists()
        self.load()

    @staticmethod
    def _get_config_path(app_name: str) -> Path:
        """
        Returns platform-specific configuration directory path.

        Args:
            app_name: Application name for directory

        Returns:
            Full path to config directory

        Platform paths:
            Windows:   %LOCALAPPDATA%/{app_name}
            Linux/Mac: ~/.config/{app_name}
        """
        home_dir = Path.home()

        if os.name == "nt":  # Windows
            config_dir = home_dir / "AppData" / "Local" / app_name
        else:  # Linux, Mac, Unix
            config_dir = home_dir / ".config" / app_name

        logger.debug(f"Config path: {config_dir}")
        return config_dir

    def _ensure_directory_exists(self) -> None:
        """
        Creates config directory if it does not exist.

        Creates all intermediate directories as needed.
        """
        if not self.config_path.exists():
            try:
                self.config_path.mkdir(parents=True, exist_ok=True)
                logger.info(f"Created config directory: {self.config_path}")
            except OSError as e:
                logger.error(f"Failed to create config directory: {e}")
                raise

    def load(self) -> None:
        """
        Loads configuration from file.

        If file does not exist or is invalid, starts with empty config. An
        invalid file is kept as "<name>.corrupt-<time>", since it may hold the
        user's private key and group keys.
        Does not raise exceptions - logs warnings instead.
        """
        self._unreadable = False
        try:
            if not self.config_file.exists():
                logger.info("Config file not found, starting with empty config")
                self.data = {}
                return

            self._restrict_permissions()
            with self.config_file.open(encoding="utf-8") as f:
                self.data = json.load(f)
                logger.info(f"Loaded config with {len(self.data)} entries")

        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            backup = self.config_file.with_name(f"{self.config_file.name}.corrupt-{time.time_ns()}")
            logger.warning(f"Config file invalid: {e}. Starting with empty config.")
            self.data = {}
            try:
                self.config_file.rename(backup)
                logger.warning(f"Invalid config kept as {backup}")
            except OSError as move_error:
                logger.error(f"Could not back up invalid config: {move_error}")
                self._unreadable = True
        except OSError as e:
            logger.warning(f"Could not read config file: {e}. Starting with empty config.")
            self.data = {}
            self._unreadable = True

    def _restrict_permissions(self) -> None:
        """The config holds private keys: readable by its owner only (POSIX)."""
        if os.name != "posix":
            return
        try:
            mode = stat.S_IMODE(self.config_file.stat().st_mode)
            if mode & 0o077:
                self.config_file.chmod(0o600)
        except OSError as e:
            logger.warning(f"Could not restrict config file permissions: {e}")

    def save(self) -> None:
        """
        Saves configuration to file.

        Creates formatted JSON with 4-space indentation. Written to a temporary
        file first and then swapped in, so a crash never leaves a half-written
        config behind. Readable by the owner only.

        Raises:
            IOError: if file cannot be written
        """
        try:
            # Ensure directory still exists
            self._ensure_directory_exists()

            if self._unreadable:
                raise OSError("existing config could not be read, refusing to overwrite it")

            target = self.config_file.resolve()  # keep a symlinked config a symlink
            tmp = target.with_name(target.name + ".tmp")
            tmp.unlink(missing_ok=True)
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, indent=4, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                tmp.replace(target)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise

            logger.debug(f"Saved config with {len(self.data)} entries")

        except OSError as e:
            logger.error(f"Could not save config file: {e}")
            raise

    def get(self, key: str, default: Any = None) -> Any:
        """
        Get configuration value by key.

        Args:
            key: configuration key
            default: default value if key not found

        Returns:
            configuration value or default
        """
        value = self.data.get(key, default)
        logger.debug(f"Config get: {key} = {type(value).__name__}")
        return value

    def set(self, key: str, value: Any) -> None:
        """
        Set configuration value.

        Args:
            key: configuration key
            value: value to store (must be JSON serializable)
        """
        logger.debug(f"Config set: {key} = {type(value).__name__}")
        self.data[key] = value

    def delete(self, key: str) -> bool:
        """
        Delete a configuration key.

        Args:
            key: configuration key to delete

        Returns:
            True if deleted, False if key did not exist
        """
        if key in self.data:
            del self.data[key]
            logger.debug(f"Config deleted: {key}")
            return True
        return False

    def has_key(self, key: str) -> bool:
        """
        Check if configuration key exists.

        Args:
            key: configuration key to check

        Returns:
            True if key exists, False otherwise
        """
        return key in self.data

    def clear(self) -> None:
        """Clears all configuration data."""
        self.data.clear()
        logger.info("Config cleared")

    def get_all(self) -> dict:
        """
        Get all configuration data.

        Returns:
            Dictionary of all configuration entries
        """
        return self.data.copy()

    def __repr__(self) -> str:
        """String representation."""
        return f"ConfigManager(app='{self.app_name}', entries={len(self.data)})"


if __name__ == "__main__":
    # Test configuration manager
    logging.basicConfig(
        level=logging.DEBUG, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )

    logger.info("Testing ConfigManager")

    config = ConfigManager("TestApp", "test_config.json")
    config.set("test_key", "test_value")
    config.set("test_number", 42)
    config.save()

    logger.info(f"Config: {config}")
    logger.info(f"Test key value: {config.get('test_key')}")
