# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Entry point: configures logging, then starts the GUI.

Usage:
    python -m splitp2p
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from splitp2p.config_manager import data_dir

MAX_LOG_BYTES = 2_000_000  # then it becomes splitp2p.log.1, replacing the previous one

logger = logging.getLogger("splitp2p")


class PrivateLog(RotatingFileHandler):
    """The log may contain IP addresses: only its owner may read it."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(path, maxBytes=MAX_LOG_BYTES, backupCount=1, encoding="utf-8")

    def _open(self) -> Any:
        def private(path: str, flags: int) -> int:
            return os.open(path, flags, 0o600)

        # Path.open() has no opener
        return open(self.baseFilename, self.mode, encoding=self.encoding, opener=private)


def _setup_logging() -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    problem = None
    try:
        handlers.append(PrivateLog(data_dir() / "splitp2p.log"))
    except OSError as e:  # the app works without it
        problem = e
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )
    # Silence noisy third-party loggers
    for lib in ("asyncio", "urllib3", "libp2p", "trio"):
        logging.getLogger(lib).setLevel(logging.WARNING)
    # The P2P packet flow
    logging.getLogger("splitp2p.network").setLevel(logging.DEBUG)
    if problem:
        logger.warning("There is no log file: %s", problem)


def main() -> None:
    _setup_logging()
    logger.info("SplitP2P starting")

    from splitp2p.gui import run

    run()


if __name__ == "__main__":
    main()
