<div align="center">

<img src="docs/images/logo.svg" width="120" alt="Three connected people around a division sign">

# SplitP2P

**Split shared expenses. No server, no account, no cloud.**

[![CI](https://github.com/vaultecki/py-splitp2p/actions/workflows/ci.yml/badge.svg)](https://github.com/vaultecki/py-splitp2p/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)

[Handbook](docs/handbook.md) · [How it works](docs/architecture.md) · [Development](docs/development.md)

</div>

![The main window: members and open debts on the left, expenses and payments on the right](docs/images/main.png)

Who paid for dinner, who owes whom? SplitP2P keeps track of it for a trip, a
shared flat or a group of friends. Everybody's device holds all data of the
group, and the devices sync directly with each other. A QR code is all it
takes to join.

## Features

- **Flexible splits:** equally, by amounts, by percent or by shares
- **Settling up:** suggests who pays whom with few payments
- **Foreign currencies:** current exchange rates, or the rate your bank used
- **Receipts and comments:** attach photos and PDFs, discuss an expense
- **Works offline:** changes sync as soon as devices meet again
- **Private:** encrypted between the members, no company in between
- **Charts and export:** CSV and PDF

| Entering an expense | Inviting others |
|---|---|
| ![Dialog for an expense in a foreign currency, split by shares](docs/images/expense.png) | ![Invitation as QR code and text](docs/images/invite.png) |

## Installation

Needs Python 3.12 or 3.13. (On 3.14, libp2p's dependency `coincurve`
currently fails to install.)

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

A working prototype. Two physical devices and connections over the internet
are not tested yet, so don't rely on it as your only record. More in the
[known limitations](docs/handbook.md#known-limitations).

There is also a [Rust version](https://github.com/vaultecki/rust-splitp2p) in
development. Both use the same data format and protocol, so their devices can
be members of the same group.

## License

[Apache License 2.0](LICENSE)

Exchange rates: [Rates By Exchange Rate API](https://www.exchangerate-api.com).
Their free service requires this link wherever the rates are used.

The dependencies have licenses of their own. Two matter if the app is ever
distributed as a ready-made package: `fpdf2` is under LGPL-3.0, and
`opencv-python` contains FFmpeg and Qt 5 (LGPL).
