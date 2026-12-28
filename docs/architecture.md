# How SplitP2P works

An overview for developers and the curious. The authoritative description of
data format and protocol is the [specification](https://github.com/vaultecki/rust-splitp2p/blob/main/docs/SPEC.md) of
the Rust version (in German).

## Modules

All in the package `splitp2p/`.

| Module | Purpose |
|--------|---------|
| `gui.py`, `dialogs.py`, `reports.py`, `widgets.py` | Tkinter: main window, dialogs, charts/export/log, building blocks |
| `views.py` | What the GUI shows of a group, independent of Tkinter |
| `ledger.py`, `currency.py` | Splits, balances, settlements; amounts and exchange rates |
| `storage.py`, `state.py` | SQLite database; which version of a record counts |
| `records.py`, `messages.py`, `invite.py`, `wire.py` | Data format: records, messages, invitations, CBOR |
| `crypto.py` | Keys, signatures, encryption |
| `sync.py` | The sync protocol as a state machine, without any sockets |
| `network.py`, `discovery.py`, `relay.py` | libp2p node; finding devices: mDNS, DHT, UPnP; connections through relays |
| `attachments.py` | Receipts: checking, scaling, storing |
| `config_manager.py`, `__main__.py` | Configuration file; start and log file |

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
pieces and continue after an interruption, but only over direct connections.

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
- keeps a connection to two nodes of that network as relays.

**Relays.** Most devices can't be reached from outside. So each one reserves a
place at two DHT nodes that offer Circuit Relay v2 (at most 8 attempts per
round) and leaves these addresses in the DHT, too. Members connect through them
if there is no direct way. The connection is encrypted between the two devices;
the relay sees IP addresses, peer ids, times and amounts of data.

Public relays usually cut a connection after 128 KiB or 2 minutes. Therefore
messages with records are limited to 32 KiB there, files are not transferred at
all, and a device connects to the same member through a relay at most every 2
minutes. What has arrived stays, and the next connection continues from there.

**Hole punching.** As soon as two members are connected through a relay, both try
to open a direct connection at the same moment (DCUtR). If it works, the relayed
connection is closed and files are fetched. It fails with routers that use a
different port for every destination, which is common in mobile networks; then
the relay remains.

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
- With the internet search on, DHT nodes and relays see the device's IP address
  and peer id, a relay also which devices are connected, when, and how much they
  exchange. They can't read messages or tell which group they belong to.
- Hole punching tells the other side the device's addresses, so it is only done
  with members of a common group.
- Location and other metadata are removed from photos when they are attached.
  PDFs are attached unchanged.
