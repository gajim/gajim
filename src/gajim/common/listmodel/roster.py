# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any

from gi.repository import GObject
from nbxmpp.protocol import JID
from nbxmpp.structs import RosterItem
from nbxmpp.util import from_xs_boolean


class RosterListItem(GObject.Object):
    __gtype_name__ = "RosterListItem"

    jid: JID = GObject.Property(type=object)  # type: ignore
    name: str | None = GObject.Property(type=str)  # type: ignore
    ask: str | None = GObject.Property(type=str)  # type: ignore
    subscription: str | None = GObject.Property(type=str)  # type: ignore
    approved: bool = GObject.Property(type=bool, default=False)  # type: ignore
    groups: set[str] = GObject.Property(type=object)  # type: ignore
    search: str = GObject.Property(type=str)  # type: ignore

    @classmethod
    def from_nbxmpp(cls, item: RosterItem) -> RosterListItem:
        try:
            approved = from_xs_boolean(item.approved or "false")
        except Exception:
            approved = False

        return cls(
            jid=item.jid,
            name=item.name,
            ask=item.ask,
            subscription=item.subscription,
            approved=approved,
            groups=item.groups,
            search=f"{item.jid}|{item.name or ''}",
        )

    @classmethod
    def from_dict(cls, dict_: dict[str, Any]) -> RosterListItem:
        try:
            approved = from_xs_boolean(dict_.get("approved") or "false")
        except Exception:
            approved = False

        return cls(
            jid=dict_["jid"],
            name=dict_.get("name"),
            ask=dict_.get("ask"),
            subscription=dict_.get("subscription"),
            approved=approved,
            groups=set(dict_.get("groups", [])),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "jid": self.jid,
            "name": self.name,
            "ask": self.ask,
            "subscription": self.subscription,
            "approved": self.approved,
            "groups": self.groups,
        }

    def new_with_group(self, group: str) -> RosterListItem:
        return RosterListItem(
            jid=self.jid,
            name=self.name,
            ask=self.ask,
            subscription=self.subscription,
            approved=self.approved,
            groups={group},
            search=self.search,
        )

    def __repr__(self) -> str:
        return f"<RosterListItem: {self.jid} {self.name}>"
