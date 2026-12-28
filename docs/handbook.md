# SplitP2P handbook

- [First start](#first-start)
- [Groups and invitations](#groups-and-invitations)
- [Expenses](#expenses)
- [Payments and debts](#payments-and-debts)
- [Details, comments and receipts](#details-comments-and-receipts)
- [Syncing](#syncing)
- [Charts, export and log](#charts-export-and-log)
- [Settings, data and backup](#settings-data-and-backup)
- [If something doesn't work](#if-something-doesnt-work)
- [Known limitations](#known-limitations)

## First start

The app asks where to store its data (the suggestion is fine) and for your
name. The members of your groups will see this name. Then you create a group
or join one with an invitation.

## Groups and invitations

**Creating a group.** Choose a name and the currency in which the group
settles up. The currency can't be changed later. Right after that, the
invitation appears.

**Inviting.** "Invite" shows the invitation as QR code and as text. Send it
only to people who should be in the group: whoever has it can read everything
and join, and nobody can be removed again.

**Joining.** "Join" takes the invitation as text, from an image file or from
the camera. The app shows the group and asks before joining. The expenses
appear as soon as your device is connected with a member's device.

**Several groups.** "Groups" lists them all. "Rename" changes the name only on
your device. "Remove" deletes the group from your device; the others keep it,
and with an invitation from them you get everything back. If nobody else has
the group, it is lost.

## Expenses

"+ Expense" opens the form:

![Dialog for an expense in a foreign currency, split by shares](images/expense.png)

- **Paid by** can be any member, so you can enter what others have paid.
- **Split** decides who bears what. Tick those who took part.
  - *Equal:* everybody the same. Leftover cents go to individual people, not
    always to the same ones.
  - *Amounts:* a fixed amount each. The app shows what is still missing.
  - *Percent:* must add up to 100.
  - *Shares:* for example 2 for a couple and 1 for a single person.
- **Foreign currency:** choose it next to the amount. The app fills in the
  exchange rate and the converted amount, and you can correct both, for example
  to what your bank has charged. Later rates don't change the expense. If there
  is no rate, enter one yourself.
- Amounts are written like `12.50` or `12,50`, without thousands separators.

Only the person who entered an expense can edit (✎) or delete (✕) it. If you
find a mistake in somebody else's, write a comment.

Above the list you can search and filter by category and person.

## Payments and debts

"MY BALANCE" shows whether you are owed money or owe some. "OPEN DEBTS"
suggests how everybody can settle up with few payments. It doesn't matter that
some pay people who never lent them anything directly: in the end everybody is
even.

When a debt has been paid, click "✓ paid" next to it and save. "+ Payment"
records any other payment between two members. The app only keeps the books, it
doesn't transfer money.

## Details, comments and receipts

"Details" shows everything about an entry: the split, who created it and when,
receipts and comments. The window follows changes by the others.

You can attach up to 5 files to an expense (JPEG, PNG, WebP or PDF, up to
10 MB each). Photos are made smaller, and metadata such as the location is
removed. PDFs stay as they are. The other devices fetch the files by
themselves as soon as they are connected *directly* with a device that has them,
not only via a relay (see [Syncing](#syncing)).

## Syncing

You don't have to do anything: devices of a group find each other in the same
Wi-Fi and sync at once. The top of the window shows the state:

| Display | Meaning |
|---------|---------|
| offline | The network isn't running |
| searching | No device of this group is connected |
| 1 device, 2 devices, … | Connected with this many devices of the group |
| … via relay | Connected through the internet, but not directly: receipts have to wait |

A green dot next to a member's name means that this person's device is
connected.

Without a connection you can still enter everything. It syncs later, also via
other members: if Anna meets Ben and then Cara, Cara also gets Ben's changes.

**Connecting by hand.** If the devices don't find each other (guest Wi-Fi, VPN,
other subnet), open "Connect" on both and enter the address shown on one device
on the other. This works within a network, not across the internet. For a connection with the Rust version, use the full address.

**Over the internet.** Switch on "Find group members over the internet" in the
settings of all devices. Finding each other usually takes one or two minutes,
sometimes longer. You don't have to set up anything on your router.

If the devices can't reach each other directly, they connect through a **relay**,
a stranger's computer in the public IPFS network. The top of the window then
says "via relay". The app keeps trying to replace this by a direct connection,
which many home routers allow and mobile networks often don't. Through a relay

- expenses, payments and comments arrive as usual, but many at once can take
  several minutes, since public relays cut a connection after a short while and
  the app continues with the next one,
- receipts are not transferred. They wait for a direct connection, for example
  until you are in the same Wi-Fi.

**Who sees what.** With this setting on, computers in the IPFS network see your
IP address. A relay also sees which two devices are connected, when, and how much
data they exchange. Nobody but the members can read the entries or see which
group you are in. With the setting off, the app only syncs in the local network
and with addresses you enter.

## Charts, export and log

- **Charts:** expenses by category, balances, and how both develop.
- **Export:** as PDF or CSV. CSV creates separate files for expenses, splits,
  payments and debts, which any spreadsheet can open.
- **Log:** who entered or changed what and when, and what the network does.

## Settings, data and backup

"Settings" changes your name, the storage location and the internet search. For
a new name you choose the groups in which it applies.

The Flatpak uses the same places, so you can switch without losing anything.
Never run both at the same time.

| What | Where (Linux) | Where (Windows) |
|------|---------------|-----------------|
| Configuration with your private key | `~/.config/SplitP2P/config.json` | `%LOCALAPPDATA%\SplitP2P\config.json` |
| Database and receipts (suggested) | `~/.local/share/SplitP2P/` | `%LOCALAPPDATA%\SplitP2P\` |

For a **backup**, quit the app and copy both places. Keep the copy safe: the
files aren't encrypted. The private key proves that entries are yours. Without
it you appear as a new person and can't change your earlier entries.

**Don't use a copy of the configuration on a second device at the same time.**
Changes to the same entry could overwrite each other. Join with the second
device under another name instead, such as "Anna (laptop)".

## If something doesn't work

**The devices don't find each other.** Check that both are in the same Wi-Fi
and have the same group. Guest networks often separate devices from each other.
A firewall must allow incoming TCP connections on the port shown in "Connect",
and UDP port 5353. Otherwise connect by hand.

**The devices don't find each other over the internet.** "Find group members over
the internet" must be on for both, and both apps must run at the same time. Wait
a few minutes. `splitp2p.log` should say "Reachable through the relay"; if not,
the network you are in probably blocks such connections (some company, school and
hotel networks do), or no relay had room. The app tries again by itself. All
devices need version 0.2.0 or newer.

**A receipt stays at "waiting for another device".** Nobody who has the file is
connected. The Rust version doesn't hand out receipts yet.

**A receipt stays at "waiting for a direct connection".** You are only connected
via a relay, which doesn't pass on receipts. It arrives by itself once the
devices are in the same Wi-Fi or a direct connection succeeds.

**"Exchange rates are not available right now".** The last known rates stay in
use. You can always enter a rate yourself.

**Two people have the same name.** The app adds a piece of their key, for
example "Anna · 1a2bd8e5".

**Anything else.** `splitp2p.log` says more. It is in `~/.local/share/SplitP2P`
(Windows: `AppData\Local\SplitP2P` in your user folder), as is the older part,
`splitp2p.log.1`. Please report problems as an
[issue](https://github.com/vaultecki/py-splitp2p/issues). The log may contain
IP addresses, so look through it before you publish it.

## Known limitations

- Two physical devices in different networks have not been tested yet, see the
  [checklist](manual-p2p-test-checklist.md).
- Members can't be removed from a group.
- Groups of versions before the common format with Rust can't be taken over. The
  app leaves the old database untouched and starts a new one next to it
  (`splitp2p-v2.db`).
- The database and the private key are not encrypted on your device.
- Connections use TCP only. Between two mobile networks there is often no direct
  connection, so receipts are not transferred there.
- Relays are run by volunteers. If none can be found, devices only connect in the
  local network, by address, or if one is reachable from the internet.
- The Rust version can't connect through relays yet.
