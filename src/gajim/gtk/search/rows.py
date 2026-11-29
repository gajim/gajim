# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt

from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app
from gajim.common.client import Client
from gajim.common.const import AvatarSize
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.contacts import ResourceContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.models import Message

from gajim.gtk.conversation.message_widget import MessageWidget
from gajim.gtk.conversation.rows.widgets import DateTimeLabel
from gajim.gtk.util.misc import check_finalize
from gajim.gtk.util.misc import get_ui_string


@Gtk.Template(string=get_ui_string("search_result_header.ui"))
class RowHeader(Gtk.Box):
    __gtype_name__ = "SearchResultHeader"

    _name_label: Gtk.Label = Gtk.Template.Child()
    _date_label: Gtk.Label = Gtk.Template.Child()

    def __init__(
        self, account: str, jid: JID, timestamp: dt.datetime, *, show_name: bool
    ) -> None:
        Gtk.Box.__init__(self)

        local_timestamp = timestamp.astimezone()
        format_string = app.settings.get("time_format")
        if local_timestamp.date() <= dt.datetime.today().date():
            format_string = "%a " + app.settings.get("date_format")
        if show_name:
            client = app.get_client(account)
            contact = client.get_module("Contacts").get_contact(jid)
            assert isinstance(
                contact, BareContact | GroupchatContact | GroupchatParticipant
            )
            self._name_label.set_text(contact.name or "")
        self._name_label.set_visible(show_name)
        self._date_label.set_text(local_timestamp.strftime(format_string))


@Gtk.Template(string=get_ui_string("search_result_row.ui"))
class ResultRow(Gtk.ListBoxRow):
    __gtype_name__ = "SearchResultRow"

    _grid: Gtk.Grid = Gtk.Template.Child()
    _avatar: Gtk.Image = Gtk.Template.Child()
    _time_label: DateTimeLabel = Gtk.Template.Child()
    _name_label: Gtk.Label = Gtk.Template.Child()

    def __init__(self, message: Message) -> None:
        Gtk.ListBoxRow.__init__(self)

        self._client = self._get_client(str(message.account.jid))
        self.account = self._client.account

        self.message = message
        self.remote_jid = message.remote.jid
        self.direction = ChatDirection(message.direction)

        self.pk = message.pk
        self.timestamp = message.timestamp
        self.local_timestamp = message.timestamp.astimezone()

        self.type = MessageType(message.type)

        jid = message.remote.jid
        if message.direction == ChatDirection.OUTGOING:
            jid = self._client.jid

        self.contact = self._client.get_module("Contacts").get_contact(
            jid, groupchat=self.type == MessageType.GROUPCHAT
        )
        assert isinstance(
            self.contact, BareContact | GroupchatContact | GroupchatParticipant
        )

        contact_name = self.contact.name
        if self.type == MessageType.GROUPCHAT:
            contact_name = message.resource or self.remote_jid.localpart
            assert contact_name is not None

        self._name_label.set_text(contact_name)

        avatar = self._get_avatar(self.direction, contact_name)
        self._avatar.set_pixel_size(AvatarSize.ROSTER)
        self._avatar.set_from_paintable(avatar)

        self._time_label.set_timestamp(self.local_timestamp)

        text = message.text
        assert text is not None

        message_widget = MessageWidget(self.account, selectable=False)
        message_widget.add_with_styling(text, nickname=contact_name)
        self._grid.attach(message_widget, 1, 1, 2, 1)

        GLib.timeout_add(100, self.remove_css_class, "opacity-0")

    def run_destroy(self) -> None:
        check_finalize(self)

    def _get_client(self, account_jid: str) -> Client:
        for client in app.get_clients():
            if client.is_own_jid(account_jid):
                return client

        raise ValueError("Unable to find account: %s" % account_jid)

    def _get_avatar(self, direction: ChatDirection, name: str) -> Gdk.Texture | None:
        scale = self.get_scale_factor()
        if isinstance(self.contact, GroupchatContact):
            contact = self.contact.get_resource(name)
            return contact.get_avatar(AvatarSize.ROSTER, scale, add_show=False)

        if direction == ChatDirection.OUTGOING:
            contact = self._client.get_own_contact()
        else:
            contact = self.contact

        assert not isinstance(contact, GroupchatContact | ResourceContact)
        return contact.get_avatar(AvatarSize.ROSTER, scale, add_show=False)
