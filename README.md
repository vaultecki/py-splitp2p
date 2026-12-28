<div align="center">

<img src="docs/images/logo.svg" width="120" alt="Three connected people around a division sign">

# SplitP2P

**Split shared expenses. No server, no account, no cloud.**

[![CI](https://github.com/vaultecki/py-splitp2p/actions/workflows/ci.yml/badge.svg)](https://github.com/vaultecki/py-splitp2p/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%20%E2%80%93%203.14-blue)

[Handbook](docs/handbook.md) · [How it works](docs/architecture.md) · [Development](docs/development.md)

</div>

![The main window: members and open debts on the left, expenses and payments on the right](docs/images/main.png)

Who paid for dinner, who owes whom? SplitP2P keeps track of it for a trip, a
shared flat or a group of friends. Everybody's device holds all data of the
group, and the devices sync with each other, without a server that stores
anything. A QR code is all it takes to join.

## Features

- **Flexible splits:** equally, by amounts, by percent or by shares
- **Settling up:** suggests who pays whom with few payments
- **Foreign currencies:** current exchange rates, or the rate your bank used
- **Receipts and comments:** attach photos and PDFs, discuss an expense
- **Works offline:** changes sync as soon as devices meet again
- **At home and on the road:** devices in the same Wi-Fi find each other by
  themselves; optionally also over the internet, through a relay if there is no
  direct way
- **Private:** encrypted between the members; relays can't read anything
- **Charts and export:** CSV and PDF

| Entering an expense | Inviting others |
|---|---|
| ![Dialog for an expense in a foreign currency, split by shares](docs/images/expense.png) | ![Invitation as QR code and text](docs/images/invite.png) |

## Installation

**Flatpak (Linux, x86_64).** From version 0.3.0 on, the
[releases](https://github.com/vaultecki/py-splitp2p/releases) contain a `.flatpak`
file:

```bash
flatpak install --user SplitP2P-*.flatpak
flatpak run io.github.vaultecki.SplitP2P
```

**From the source code.**

Needs Python 3.12 or newer (tested with 3.12 and 3.14).

```bash
sudo apt install python3-tk   # Debian/Ubuntu; Arch/CachyOS: sudo pacman -S tk
git clone https://github.com/vaultecki/py-splitp2p.git
cd py-splitp2p
python -m venv venv && source venv/bin/activate
pip install -e .
python main.py
```

On Windows, tkinter comes with Python, and the environment is activated with
`venv\Scripts\activate`. The app is developed and tested on Linux.

Then create a group, show the others the invitation, and enter the first
expense. The [handbook](docs/handbook.md) explains the rest.

## Status

A working prototype. Connections over the internet work through real public
relays and simulated routers, but two physical devices in different networks
are not tested yet. So don't rely on it as your only record. More in the
[known limitations](docs/handbook.md#known-limitations).

There is also a [Rust version](https://github.com/vaultecki/rust-splitp2p) in
development. Both use the same data format and protocol, so their devices can
be members of the same group. It has no relays yet, so the two only sync in the
local network or by address.

## License

[Apache License 2.0](LICENSE)

Exchange rates: [Rates By Exchange Rate API](https://www.exchangerate-api.com).
Their free service requires this link wherever the rates are used.

The dependencies have licenses of their own. The Flatpak contains their texts in
`/app/share/licenses/io.github.vaultecki.SplitP2P`, `THIRD-PARTY.txt` there lists
them. Among them are `fpdf2` (LGPL-3.0), `zeroconf` (LGPL-2.1 or later) and
`certifi` (MPL-2.0), all with their source code. OpenCV is built without FFmpeg.
Whoever makes other packages should know that `opencv-python-headless` from PyPI
does contain FFmpeg (LGPL).
