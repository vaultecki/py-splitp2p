# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""What the GUI shows of a group: a copy that stays the same while the network
thread changes the store."""

from __future__ import annotations

import datetime
from collections import Counter
from dataclasses import dataclass, field

from splitp2p.ledger import Balances, Transfer, compute_balances, suggest_settlements
from splitp2p.records import CATEGORIES, Comment, Expense, Record, RecordKey, Settlement
from splitp2p.storage import GroupInfo, Store

_EPOCH = datetime.date(1970, 1, 1)


def today() -> int:
    """Days since 1970 in the local time zone."""
    return (datetime.date.today() - _EPOCH).days


def to_date(day: int) -> datetime.date:
    return _EPOCH + datetime.timedelta(days=day)


def iso_date(day: int) -> str:
    return to_date(day).isoformat()


def to_day(year: int, month: int, day: int) -> int:
    """ValueError if there is no such date."""
    return (datetime.date(year, month, day) - _EPOCH).days


def local_time(ms: int, pattern: str = "%Y-%m-%d %H:%M") -> str:
    """Clocks of other devices may be wrong, so any value must be bearable."""
    try:
        return datetime.datetime.fromtimestamp(ms / 1000).strftime(pattern)
    except (ValueError, OverflowError, OSError):
        return "unknown time"


def category_name(category: int) -> str:
    """Categories of newer versions are shown as the general one."""
    return CATEGORIES[category] if category < len(CATEGORIES) else CATEGORIES[0]


def group_label(groups: list[GroupInfo], info: GroupInfo) -> str:
    """The group's name, plus a piece of its id if another one has the same name."""
    if sum(g.name == info.name for g in groups) > 1:
        return f"{info.name}  #{info.id.hex()[:6]}"
    return info.name


@dataclass(frozen=True)
class GroupView:
    info: GroupInfo
    own: bytes  # public key of the person using this device
    members: dict[bytes, str]
    entries: list[Record]  # expenses and payments, newest first
    comments: dict[RecordKey, list[Record]]
    balances: Balances
    suggestions: list[Transfer]
    damaged: int = 0
    _names: Counter[str] = field(default_factory=Counter)

    @property
    def currency(self) -> str:
        return self.info.currency

    def label(self, key: bytes) -> str:
        """Names are not unique and can be anything; the key decides."""
        name = self.members.get(key)
        if name is None:
            return f"Unknown {key.hex()[:8]}"
        return f"{name} · {key.hex()[:8]}" if self._names[name] > 1 else name

    @property
    def people(self) -> list[bytes]:
        """Members, and people in entries whose member record is still missing."""
        named = {
            key
            for r in self.entries
            for key in (
                [r.content.payer, *(s.who for s in r.content.shares)]
                if isinstance(r.content, Expense)
                else [r.content.sender, r.content.receiver]
                if isinstance(r.content, Settlement)
                else []
            )
        }
        unknown = sorted(named - self.members.keys())
        return sorted(self.members, key=lambda k: (self.members[k].lower(), k)) + unknown

    def expenses(self) -> list[tuple[Record, Expense]]:
        return [(r, r.content) for r in self.entries if isinstance(r.content, Expense)]

    def settlements(self) -> list[tuple[Record, Settlement]]:
        return [(r, r.content) for r in self.entries if isinstance(r.content, Settlement)]

    def comments_on(self, key: RecordKey) -> list[tuple[Record, Comment]]:
        found = self.comments.get(key, [])
        return [(r, r.content) for r in found if isinstance(r.content, Comment)]

    def entry(self, key: RecordKey) -> Record | None:
        return next((r for r in self.entries if r.key == key), None)

    def usual_participants(self) -> set[bytes]:
        """Those of the last own expense, otherwise all members."""
        own = [(r.created_at, e) for r, e in self.expenses() if r.author == self.own]
        if own:
            return {s.who for s in max(own, key=lambda item: item[0])[1].shares}
        return set(self.members)


def load(store: Store, group_id: bytes) -> GroupView:
    info = store.info(group_id)
    profile = store.profile
    with store.lock:
        state = store.state(group_id)
        members = {key: name for key, (name, _) in state.members().items()}
        entries = state.timeline()
        comments = state.threads()
        damaged = len(state.damaged) + state.damaged_keys
    balances = compute_balances(entries)
    return GroupView(
        info,
        profile[0] if profile else b"",
        members,
        entries,
        comments,
        balances,
        suggest_settlements(balances),
        damaged,
        Counter(members.values()),
    )
