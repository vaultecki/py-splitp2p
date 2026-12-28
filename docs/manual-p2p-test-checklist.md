# Manual two-device P2P test checklist

Sync between nodes on one machine is covered by automated tests and scripts, also
through a local relay. Public relays and hole punching between two simulated
routers were tried on one machine.
Two physical devices, real WLANs, firewalls and routers are not. That is what
this list is for.

Needs two machines (or two separate `~/.config/SplitP2P` profiles / VMs if
only one machine is available — see "Single-machine variant" at the bottom).

## Setup

- [ ] Both devices: `pip install -e ".[dev]"` on the same commit
      (`git rev-parse HEAD` matches on both).
- [ ] Device A: start the app fresh (rename/backup any existing
      `~/.config/SplitP2P` first if you don't want to touch real data),
      create identity, create a new group.
- [ ] Device A: "Invite" shows the QR code and the text (`splitp2p://join/...`).
- [ ] Device B: start fresh, enter a name, "Join a group with an invitation"
      with the code from A. It asks before joining.
- [ ] Both devices: the status changes from "offline" to "searching" or
      "1 device" within a few seconds. If it stays offline, check
      `~/.local/share/SplitP2P/splitp2p.log` before going further.
- [ ] Both devices: the other person's name is in the member list, with a
      green dot while connected.
- [ ] With data of an older version: the app says that it starts a new
      database, and the old file is still there.

## Connecting

- [ ] Same WLAN: within about 10 seconds both show "1 device". If not, check the
      firewall (incoming TCP on the port shown in "Connect", UDP 5353) and whether the WLAN isolates
      clients (guest networks often do).
- [ ] Same with a VPN active on one device.
- [ ] "Connect": enter the `IP:port` shown in that dialog on the other
      device. It says "Connected." An address where nothing runs gives
      "Failed: ...".
- [ ] Turn WLAN off and on again on one device. It reconnects within a minute.
- [ ] Quit the app on one device. The other one shows "searching" within a
      few seconds. (After a crash or lost WLAN it can take a minute.)
- [ ] Settings: change the display name. The other device shows the new name
      within a few seconds, without a restart. Groups that were unticked keep
      the old name.
- [ ] Create a second group with the same name as an existing one. Both are
      listed, told apart by a piece of their id, and open with their own data.
- [ ] Device B: "Remove" the group, then join again with A's QR code. All
      expenses, payments and members come back.
- [ ] Internet: put one device on another network (e.g. phone hotspot), enable
      "Find group members over the internet" on both. Within a few minutes
      they connect, perhaps "via relay" at first. `splitp2p.log` shows how:
      "Reachable through the relay", "Connected to ... through a relay",
      "is now connected directly".
- [ ] Internet, connected via relay: an expense arrives, its receipt stays at
      "waiting for a direct connection". Back in the same WLAN it arrives.
- [ ] Internet: note whether the connection becomes direct (home network with
      hotspot, two home networks, two hotspots) and how long finding took.
- [ ] Internet, connected via relay: let a new device join a group with a few
      hundred entries. All of them arrive, if necessary in several steps.
- [ ] Internet: switch the hotspot off and on again. The devices find each other
      again without a restart.
- [ ] Flatpak: join by scanning a QR code with the camera, attach and open a
      receipt, export a PDF. After a restart everything is still there.

## Core sync

- [ ] Device A: add an expense (any amount/description/category).
      Device B: confirm it appears within a few seconds, with correct
      amount, description, category, and payer name.
- [ ] Device B: add a settlement/payment. Choosing the same person as "from" and "to" must give an error and
      keep the dialog open. Device A: confirm the payment appears
      with correct amounts and names.
- [ ] Device A: add an expense with a file attachment (receipt image/PDF).
      Device B: the file arrives by itself. "Details" shows it, and it opens.
- [ ] Device B: write a comment on A's expense. It appears on A, also in a
      details window that is already open.
- [ ] Either device: delete an expense. Confirm it disappears on both
      sides (not just locally).
- [ ] Either device: delete a settlement. Confirm it disappears on both
      sides.

## Late join / offline resilience

- [ ] Device B: quit the app entirely.
- [ ] Device A: add 2-3 more expenses/settlements while B is offline.
- [ ] Device B: restart the app, rejoin. All of A's changes made
      while B was offline appear.
- [ ] Turn off networking (wifi off / airplane mode) on one device
      mid-session, add an expense locally, turn networking back on.
      Confirm it syncs once reconnected instead of getting stuck/lost.

## Edits

- [ ] Only the creator can edit or delete an expense or payment. The
      other device shows no buttons for it and says who can change it.
- [ ] Device B: quit the app. Device A: edit an expense's amount and split.
      Device B: restart. Confirm both show the new amount, each participant
      listed once, and the same balances.

## Multi-device charts/export sanity

- [ ] After a few rounds of the above, open Charts and Export (CSV + PDF)
      on both devices with the now-synced multi-person, multi-currency-ish
      data. The numbers match between devices.

## With the Rust version

- [ ] Join the same group with a Rust device, in both directions (invitation
      from Python, invitation from Rust). They find each other in the WLAN.
- [ ] Expenses, payments, comments, edits and deletions arrive in both
      directions, and both show the same balances.
- [ ] In different networks they don't connect, the Rust version has no relays yet
      (known).
- [ ] Attachments from Rust stay at "waiting for another device" (known).

## What to capture if something's wrong

- The exact steps that triggered it.
- `splitp2p.log` from **both** devices (P2P errors are logged, not always
  shown in the UI).
- Whether it's a one-off (retry once before reporting) or reproducible.

## Single-machine variant

If a second physical device isn't available, run two instances on one
machine with separate config homes:

```bash
HOME=/tmp/splitp2p-a python -m splitp2p
HOME=/tmp/splitp2p-b python -m splitp2p   # in a second terminal
```

Both find each other via mDNS; each has a random port of its own. This is weaker
than two real devices (same machine, same network stack).
