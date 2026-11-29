# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from gi.repository import Gtk

from gajim.common import app
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.types import ChatContactT

from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.widgets import AccountIdentifierBar


@Gtk.Template(string=get_ui_string("badged_contact_label.ui"))
class BadgedContactLabel(Gtk.Box):
    __gtype_name__ = "BadgedContactLabel"

    _account_bar: AccountIdentifierBar = Gtk.Template.Child()
    _avatar_image: Gtk.Image = Gtk.Template.Child()
    _name_label: Gtk.Label = Gtk.Template.Child()

    def set_text(self, text: str) -> None:
        self._name_label.set_text(text)
        self._account_bar.set_visible(False)
        self._account_bar.set_account(None)
        self._avatar_image.clear()
        self._avatar_image.set_visible(False)
        self.set_tooltip_text(None)

    def set_contact(self, contact: ChatContactT) -> None:
        name = contact.name
        if isinstance(contact, BareContact) and contact.is_self:
            name = _("Note to myself")

        account = contact.account
        self._name_label.set_text(name)
        self._account_bar.set_account(account)
        self._account_bar.set_visible(app.app.multi_account_mode)
        avatar = contact.get_avatar(
            self._avatar_image.get_pixel_size(), self.get_scale_factor()
        )
        self._avatar_image.set_from_paintable(avatar)
        self._avatar_image.set_visible(True)
        self.set_tooltip_text(f"{app.get_account_label(account)}\n{contact.jid}")

    def run_destroy(self) -> None:
        self.set_tooltip_text(None)
        app.check_finalize(self)
