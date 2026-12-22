# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from gi.repository import Adw
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app


class ConversationClamp(Adw.Bin):
    __gtype_name__ = "ConversationClamp"

    def do_root(self) -> None:
        Adw.Bin.do_root(self)
        self._set_width(app.settings.get("chat_clamp_width"))
        # GtkBuilder's construction wrapper may not survive until the widget is rooted.
        app.settings.connect_signal("chat_clamp_width", self._on_width_changed)

    def do_unroot(self) -> None:
        app.settings.disconnect_signals(self)
        Adw.Bin.do_unroot(self)

    def _on_width_changed(
        self, width: int, _setting: str, _account: str | None, _jid: JID | None
    ) -> None:
        self._set_width(width)

    def _set_width(self, width: int) -> None:
        if width <= 0:
            self.set_layout_manager(Gtk.BinLayout())
            return

        self.set_layout_manager(
            Adw.ClampLayout(
                maximum_size=width,
                tightening_threshold=width * 4 // 5,
                unit=Adw.LengthUnit.PX,
            )
        )
