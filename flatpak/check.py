# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""Runs inside the finished Flatpak: is everything there, and nothing too much?"""

import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, "/app/share/splitp2p")

import cv2
import numpy as np
import qrcode

for path in Path("/app/share/splitp2p").glob("*.py"):
    if path.stem != "main":
        importlib.import_module(path.stem)
for name in ("fpdf", "libp2p", "matplotlib.backends.backend_tkagg", "nacl", "PIL.ImageTk"):
    importlib.import_module(name)

text = "splitp2p://join/test"
picture = np.array(qrcode.make(text).get_image().convert("RGB"))
assert cv2.QRCodeDetector().detectAndDecode(picture)[0] == text
for suffix in (".png", ".jpg", ".webp", ".ppm"):
    assert cv2.imdecode(cv2.imencode(suffix, picture)[1], cv2.IMREAD_COLOR) is not None

licenses = Path("/app/share/licenses") / os.environ["FLATPAK_ID"]
for wanted in ("THIRD-PARTY.txt", "splitp2p/LICENSE", "tcl", "tk", "opencv", "python-tkinter"):
    assert (licenses / wanted).exists(), wanted
assert list((licenses / "sources").glob("zeroconf-*.tar.gz"))
unwanted = ("libavcodec", "libavformat", "libQt", "libgfortran", "libipp")
found = [p for p in Path("/app/lib").rglob("*.so*") if p.name.startswith(unwanted)]
assert not found, found
print("The Flatpak is complete")
