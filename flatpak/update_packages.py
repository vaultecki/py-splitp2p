# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Writes python-packages.json: every Python package in the Flatpak, with address
and checksum. Run it inside the SDK after a change of the dependencies:

    flatpak run --share=network --filesystem="$PWD" --command=python3 \\
        org.freedesktop.Sdk//26.08 flatpak/update_packages.py
"""

import json
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILT_FROM_SOURCE = "opencv"  # by its own module in the manifest
BUILD_TOOLS = ["setuptools"]
WITH_SOURCE = ["zeroconf"]  # LGPL and partly compiled


def resolve(*args: str) -> list[dict]:
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        command = [sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed"]
        subprocess.run([*command, "--quiet", "--report", str(report), *args], check=True)
        return json.loads(report.read_text())["install"]


def main() -> None:
    project = tomllib.loads((HERE.parent / "pyproject.toml").read_text())["project"]
    wanted = [d for d in project["dependencies"] if not d.startswith(BUILT_FROM_SOURCE)]
    # numpy is for OpenCV
    packages = resolve("--prefer-binary", "numpy", *wanted, *BUILD_TOOLS)
    for package in list(packages):
        name, version = package["metadata"]["name"], package["metadata"]["version"]
        if name in WITH_SOURCE:
            packages += resolve("--no-deps", "--no-binary", name, f"{name}=={version}")
    sources = [
        {
            "type": "file",
            "url": p["download_info"]["url"],
            "sha256": p["download_info"]["archive_info"]["hashes"]["sha256"],
        }
        for p in packages
    ]
    sources.sort(key=lambda source: source["url"].rsplit("/", 1)[1].lower())
    (HERE / "python-packages.json").write_text(json.dumps(sources, indent=2) + "\n")
    print(len(sources), "files")


if __name__ == "__main__":
    main()
