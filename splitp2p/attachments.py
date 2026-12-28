# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Files attached to expenses, stored under their SHA-256 hash.

Downloads grow in "<hash>.part" and get their final name only after size and
hash have been checked, so a file with a hash as its name is always complete.
"""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from splitp2p.crypto import hash_file, sha256
from splitp2p.records import MAX_ATTACHMENT_SIZE, Attachment, clean_file_name

MAX_PIXELS = 2_000  # longest edge of an added image
_IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}


class AttachmentError(Exception):
    """The message is meant for the user."""


def _prepare(data: bytes) -> tuple[bytes, str]:
    """
    Checks the content, whatever the file is called, and returns it with its
    type. Images are turned upright, scaled down and encoded again, which also
    removes the place where a photo was taken.
    """
    if data.startswith(b"%PDF-"):
        return data, "application/pdf"
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=list(_IMAGE_FORMATS)) as image:
            image_format = image.format or ""
            upright = ImageOps.exif_transpose(image)
            upright.thumbnail((MAX_PIXELS, MAX_PIXELS))
            if image_format == "JPEG" and upright.mode not in ("RGB", "L"):
                upright = upright.convert("RGB")
            clean = Image.new(upright.mode, upright.size)
            if upright.palette:
                clean.putpalette(upright.palette)
            clean.paste(upright)
            out = io.BytesIO()
            options = (
                {"transparency": upright.info["transparency"]}
                if ("transparency" in upright.info and image_format == "PNG")
                else {}
            )
            quality = {} if image_format == "PNG" else {"quality": 85}
            clean.save(out, image_format, **options, **quality)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise AttachmentError("Only JPEG, PNG, WebP and PDF files can be attached.") from e
    return out.getvalue(), _IMAGE_FORMATS[image_format]


class FileStore:
    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def path(self, file_hash: bytes) -> Path:
        return self.folder / file_hash.hex()

    def _part(self, file_hash: bytes) -> Path:
        return self.folder / f"{file_hash.hex()}.part"

    def has(self, file_hash: bytes) -> bool:
        return self.path(file_hash).is_file()

    def add(self, source: Path) -> Attachment:
        """Copies a file chosen by the user into the folder."""
        try:
            if source.stat().st_size > 10 * MAX_ATTACHMENT_SIZE:
                raise AttachmentError("The file is too large.")
            data, mime = _prepare(source.read_bytes())
        except OSError as e:
            raise AttachmentError(f"Cannot read the file: {e}") from e
        if len(data) > MAX_ATTACHMENT_SIZE:
            raise AttachmentError(
                f"The file is too large (at most {MAX_ATTACHMENT_SIZE // 1024**2} MB)."
            )
        file_hash = sha256(data)
        if not self.has(file_hash):
            fd, temp = tempfile.mkstemp(dir=self.folder, suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            Path(temp).replace(self.path(file_hash))
        return Attachment(file_hash, clean_file_name(source.name), mime, len(data))

    def remove(self, hashes: Iterable[bytes]) -> None:
        for file_hash in hashes:
            for path in (self.path(file_hash), self._part(file_hash)):
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Transfer
    # ------------------------------------------------------------------

    def read(self, file_hash: bytes, offset: int, length: int) -> tuple[int, bytes] | None:
        """Total size and one piece; None if there is nothing at this place."""
        try:
            with self.path(file_hash).open("rb") as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(offset)
                piece = f.read(length)
        except OSError:
            return None
        return (size, piece) if piece else None

    def received(self, file_hash: bytes) -> int:
        """Bytes of an unfinished download."""
        try:
            return self._part(file_hash).stat().st_size
        except OSError:
            return 0

    def append(self, file_hash: bytes, offset: int, piece: bytes) -> None:
        with self._part(file_hash).open("ab") as f:
            if f.tell() == offset:
                f.write(piece)

    def finish(self, file: Attachment) -> bool:
        """
        Checks a completely received file and gives it its final name. If it is
        wrong, the download starts from the beginning.
        """
        part = self._part(file.hash)
        if self.received(file.hash) == file.size and hash_file(part) == file.hash:
            part.replace(self.path(file.hash))
            return True
        part.unlink(missing_ok=True)
        return False
