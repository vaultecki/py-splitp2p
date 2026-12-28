# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest
from PIL import Image

from splitp2p.attachments import AttachmentError, FileStore
from splitp2p.crypto import sha256
from splitp2p.records import Attachment


@pytest.fixture
def files(tmp_path):
    return FileStore(tmp_path / "files")


def _photo(path: Path, **options) -> Path:
    """4000 x 1000 with the left end red, taken with a camera turned by 90°."""
    image = Image.new("RGB", (4000, 1000), "blue")
    image.paste("red", (0, 0, 1000, 1000))
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = "SecretCamera"
    image.save(path, exif=exif, **options)
    return path


def test_photos_are_turned_scaled_and_lose_their_metadata(files, tmp_path):
    file = files.add(_photo(tmp_path / "photo.txt", format="JPEG"))
    assert (file.mime, file.name) == ("image/jpeg", "photo.txt")
    data = files.path(file.hash).read_bytes()
    assert (len(data), sha256(data)) == (file.size, file.hash)
    assert b"SecretCamera" not in data
    with Image.open(files.path(file.hash)) as image:
        assert image.size == (500, 2000)
        assert not image.getexif()
        red, _, blue = image.getpixel((250, 100))  # type: ignore[misc]
        assert red > 200 > blue


@pytest.mark.parametrize("mode", ["RGBA", "P", "L", "LA"])
def test_png_modes(files, tmp_path, mode):
    path = tmp_path / "x.png"
    Image.new("RGBA", (10, 10), (255, 0, 0, 0)).convert(mode).save(path)
    file = files.add(path)
    assert file.mime == "image/png"
    with Image.open(files.path(file.hash)) as image:
        assert image.size == (10, 10)


def test_pdf_is_kept_and_everything_else_refused(files, tmp_path):
    pdf = tmp_path / "bill.pdf"
    pdf.write_bytes(b"%PDF-1.7 content")
    assert files.add(pdf).hash == sha256(b"%PDF-1.7 content")
    gif = tmp_path / "x.gif"
    Image.new("P", (5, 5)).save(gif)
    html = tmp_path / "page.pdf"
    html.write_text("<html>")
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"\x89PNG\r\n\x1a\n????")
    big = tmp_path / "big.pdf"
    big.write_bytes(b"%PDF-" + bytes(10 * 1024 * 1024))
    for path in (gif, html, broken, big, tmp_path / "missing", tmp_path):
        with pytest.raises(AttachmentError):
            files.add(path)
    assert len(list(files.folder.iterdir())) == 1


def test_pieces(files):
    data = b"0123456789"
    file = Attachment(sha256(data), "x", "application/pdf", 10)
    files.append(file.hash, 0, data[:4])
    files.append(file.hash, 9, b"?")  # not what comes next
    files.append(file.hash, 4, data[4:])
    assert files.received(file.hash) == 10
    assert files.finish(file)
    assert files.read(file.hash, 0, 4) == (10, b"0123")
    assert files.read(file.hash, 8, 4) == (10, b"89")
    assert files.read(file.hash, 10, 4) is None
    files.append(b"x" * 32, 0, b"wrong")
    assert not files.finish(Attachment(b"x" * 32, "x", "application/pdf", 5))
    assert files.received(b"x" * 32) == 0
    files.remove([file.hash])
    assert files.read(file.hash, 0, 1) is None
