# How SplitP2P works

An overview for developers and the curious. The authoritative description of
data format and protocol is the [specification](https://github.com/vaultecki/rust-splitp2p/blob/main/docs/SPEC.md) of
the Rust version (in German).

## Modules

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

## Records

Expenses, payments, comments and members are *records*, each signed by its
author (Ed25519). Only the author can change or delete a record; everybody
else can comment on it. A change replaces the whole record, including its
splits, under a higher revision. If two versions have the same revision, the
one with the larger SHA-256 hash counts, so all devices agree no matter in
which order they receive them. Clocks play no role. A deletion is a new
version without content.

Received data is checked strictly (signature, encoding, limits, sums) before
it is stored or passed on.

## Amounts

All amounts are integers in the smallest unit of the currency (cents for EUR,
yen for JPY); nothing is calculated with floating point numbers. An expense in
a foreign currency stores the amount in the group's currency plus the original
amount and the rate used, so later rates never change a balance.

## Syncing

Two connected devices compare a checksum of their records per group. Only if
it differs do they exchange a summary and fetch what is missing. New records
are also pushed at once to all connected members. Attachments are fetched in
pieces and continue after an interruption.

Messages go over the libp2p protocol `/splitp2p/sync/2`: length (4 bytes,
big-endian), then the message, encrypted with a key derived from the group
secret and bound to sender, receiver and request. Whoever doesn't have the
secret gets no answer, not even that the group exists here.

## Finding other members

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
