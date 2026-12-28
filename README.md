# SplitP2P

Splits shared expenses in a group without a central server and without
accounts. Every device holds all data of its groups and syncs directly with
the other members' devices. An invitation (QR code or text) is all it takes to
join.

This is the Python/Tkinter desktop version. It speaks the same protocol as the
Rust version of SplitP2P: devices of both kinds can be members of the same
group. The Rust version's `docs/SPEC.md` is the authoritative description of
data format and protocol; this file only gives an overview.

**Status:** working prototype. Syncing with the Rust version has been tried out
in both directions on one machine. Two physical devices and connections over
the internet are not tested yet, see [Known issues](#known-issues).

---

## Quick start

```bash
python -m venv venv && source venv/bin/activate
pip install -e .
python main.py
```

Use Python 3.12 or 3.13: on 3.14, libp2p's dependency `coincurve` currently
fails to install.

**tkinter** is required but not pip-installable on some distros:
```bash
sudo apt install python3-tk   # Debian/Ubuntu
sudo pacman -S tk             # Arch/CachyOS
```

Dependencies are declared in `pyproject.toml` (`[project.dependencies]`) —
there's no `requirements.txt`.

### Development setup

```bash
pip install -e ".[dev]"
pre-commit install                       # runs ruff + mypy on every commit
pre-commit install --hook-type pre-push  # runs pytest before every push
```

Ruff and mypy are configured in `pyproject.toml` (`[tool.ruff]`, `[tool.mypy]`).
pytest runs on push rather than on every commit since the suite drives real
Tkinter widgets and is slow enough to be annoying mid-edit; ruff/mypy stay on
commit since they're fast. To run everything these hooks run, manually:

```bash
ruff check . && ruff format --check .
mypy .
pytest
```

`tests/test_smoke_app.py` lets the real app sync with a second device over
the real network. It also fetches exchange rates, so it is excluded from the
default `pytest` run and the pre-push hook; run it explicitly with
`pytest -m smoke` before relying on a release.

`tests/data/test-vectors.json` comes from the Rust version and must not be
edited: it pins down keys, encodings, signatures and splits byte by byte.

The same four checks run in CI on every push/PR to `main`
(`.github/workflows/ci.yml`).

---

## Architecture

| Module | Purpose |
|--------|---------|
| `gui.py`, `dialogs.py`, `reports.py`, `widgets.py` | Tkinter: main window, dialogs, charts/export/log, building blocks |
| `views.py` | What the GUI shows of a group, independent of Tkinter |
| `ledger.py`, `currency.py` | Splits, balances, settlements; amounts and exchange rates |
| `storage.py`, `state.py` | SQLite database; which version of a record counts |
| `records.py`, `messages.py`, `invite.py`, `wire.py` | Data format: records, messages, invitations, CBOR |
| `crypto.py` | Keys, signatures, encryption |
| `sync.py` | The sync protocol as a state machine, without any sockets |
| `network.py`, `discovery.py` | libp2p node; finding devices: mDNS, DHT, UPnP |
| `attachments.py` | Receipts: checking, scaling, storing |
| `config_manager.py` | Configuration file |

One network node serves all groups of a device, also those not open at the
moment. It runs in a thread of its own.

### Records

Expenses, payments, comments and members are *records*, each signed by its
author (Ed25519). Only the author can change or delete a record; everybody
else can comment on it. A change replaces the whole record, including its
splits, under a higher revision. If two versions have the same revision, the
one with the larger SHA-256 hash counts, so all devices agree no matter in
which order they receive them. Clocks play no role. A deletion is a new
version without content.

Received data is checked strictly (signature, encoding, limits, sums) before
it is stored or passed on.

### Amounts

All amounts are integers in the smallest unit of the currency (cents for EUR,
yen for JPY); nothing is calculated with floating point numbers. An expense in
a foreign currency stores the amount in the group's currency plus the original
amount and the rate used, so later rates never change a balance.

### Syncing

Two connected devices compare a checksum of their records per group. Only if
it differs do they exchange a summary and fetch what is missing. New records
are also pushed at once to all connected members. Attachments are fetched in
pieces and continue after an interruption.

Messages go over the libp2p protocol `/splitp2p/sync/2`: length (4 bytes,
big-endian), then the message, encrypted with a key derived from the group
secret and bound to sender, receiver and request. Whoever doesn't have the
secret gets no answer, not even that the group exists here.

### Finding other members

**Local network (always on).** mDNS, compatible with rust-libp2p. It announces
only the device, not its groups. The app picks a random TCP port between
10000 and 31999 at the first start and keeps it, so addresses stay valid.

**Manually.** "Connect" takes the `IP:port` shown in the same dialog on the
other device, or a full address like
`/ip4/192.168.1.42/tcp/12345/p2p/12D3KooW...`, which the Rust version needs.
If a firewall is active, allow incoming TCP on that port.

**Internet (off by default, in the settings).** Devices meet in the public
IPFS DHT under a key derived from the group secret, which changes daily.
Outsiders can't look the group up. Note that this
- publishes the device's IP address to DHT nodes (strangers' computers),
- asks the router via UPnP to forward the port,
- needs at least one member who is reachable from the internet: through UPnP,
  a manual port forwarding of the same port, or a public IPv6 address. There
  is no relay and no hole punching, so two devices that are both behind
  carrier-grade NAT (typical for mobile networks) can't connect.

---

## Security

| Purpose | Algorithm |
|---------|-----------|
| Signing records | Ed25519 |
| Encrypting messages | XChaCha20-Poly1305 |
| Deriving group id and keys | HKDF-SHA256 from the 32-byte group secret |
| Connections | Noise (libp2p) |
| Attachments | identified and checked by SHA-256 |

- Whoever has the invitation can read everything in the group and join it.
  Members can't be removed again.
- **The database and the private key are not encrypted on the device.** On
  Linux/macOS only their owner can read them (mode 600). Whoever can read
  `~/.config/SplitP2P/config.json` can act in the user's name.
- Location and other metadata are removed from photos when they are attached.
  PDFs are attached unchanged.

---

## Known issues

- **Groups of versions before the common format can't be taken over.** The app
  leaves an old database untouched and starts a new one next to it
  (`splitp2p-v2.db`). Create the groups again and invite the members anew.
- **Not tested yet: two physical devices, and a connection over the
  internet.** See
  [`docs/manual-p2p-test-checklist.md`](docs/manual-p2p-test-checklist.md)
  for a checklist to work through with two devices.
- Differences to the Rust version: connections only over TCP, not QUIC, and
  finding members over the internet has to be switched on.
- The Rust version doesn't hand out attachments yet. They only arrive from
  Python devices.
- Don't use the same `config.json` on two devices at the same time: changes to
  the same record could overwrite each other. Take part with a second name
  instead.
- Camera QR scanning depends on `opencv-python`; without it the "Scan camera"
  button is hidden, and invitations are pasted as text.

---

## License

[Apache License 2.0](LICENSE)

Exchange rates: [Rates By Exchange Rate API](https://www.exchangerate-api.com).
Their free service requires this link wherever the rates are used.

The dependencies have licenses of their own. Two matter if the app is ever
distributed as a ready-made package: `fpdf2` is under LGPL-3.0, and
`opencv-python` contains FFmpeg and Qt 5 (LGPL).
