# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Puts the license texts of all bundled Python packages into one folder, with an
overview. Fails if a package has none, so that nothing is passed on without:

    collect_licenses.py <site-packages> <folder with added texts> <target>
"""

import re
import sys
from importlib.metadata import Distribution, distributions
from pathlib import Path

TEXTS = re.compile(r"licen[sc]e|copying|copyright|notice|authors|/sboms/", re.IGNORECASE)
CODE = {".py", ".pyc", ".pyi", ".so"}
INTRODUCTION = """\
SplitP2P is under the Apache License 2.0. This package also contains the software
listed below, each under its own license. The texts are in the folders next to this
file. Tcl, Tk, tkinter and OpenCV have folders of their own, too.

fpdf2 (LGPL-3.0) and certifi (MPL-2.0) are included as unchanged source code. The
source code of zeroconf (LGPL-2.1 or later) is in the folder "sources". You may
change and replace these libraries in /app/lib/python3.14/site-packages.

"""


def license_of(package: Distribution) -> str:
    meta = package.metadata
    if expression := meta.get("License-Expression"):
        return expression
    names = [
        c.rsplit(" :: ", 1)[-1] for c in meta.get_all("Classifier", []) if c.startswith("License")
    ]
    return ", ".join(names) or (meta.get("License") or "see the text").splitlines()[0]


def collect(package: Distribution, added: Path, target: Path) -> int:
    count = 0
    for file in package.files or []:
        source = Path(str(package.locate_file(file)))
        if TEXTS.search(str(file)) and file.suffix not in CODE and source.is_file():
            # The path in the name, since packages contain several with the same one
            name = re.sub(r"^[^/]*\.dist-info/(licenses/)?", "", str(file)).replace("/", "_")
            target.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(source.read_bytes())
            count += 1
    extra = added / f"{package.metadata['Name']}.txt"
    if extra.exists():
        target.mkdir(parents=True, exist_ok=True)
        (target / "LICENSE").write_bytes(extra.read_bytes())
        count += 1
    return count


def main(site: Path, added: Path, target: Path) -> None:
    lines, missing = [], []
    packages = sorted(distributions(path=[str(site)]), key=lambda d: d.metadata["Name"].lower())
    for package in packages:
        name = package.metadata["Name"]
        if not collect(package, added, target / name):
            missing.append(name)
        lines.append(f"{name} {package.version}: {license_of(package)}")
        lines.append(f"    https://pypi.org/project/{name}/{package.version}/")
    if missing or not packages:
        sys.exit(f"No license text for: {', '.join(missing)}. Add <name>.txt to {added}")
    (target / "THIRD-PARTY.txt").write_text(INTRODUCTION + "\n".join(lines) + "\n")
    print(f"License texts of {len(packages)} packages collected")


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
