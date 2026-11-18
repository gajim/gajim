# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw
from gi.repository import Gtk

from gajim.common.i18n import _

from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.window import GajimAppWindow


@Gtk.Template(string=get_ui_string("search_window.ui"))
class SearchWindow(GajimAppWindow):
    __gtype_name__ = "SearchWindow"

    _toolbar_view: Adw.ToolbarView = Gtk.Template.Child()
    _pop_in_button: Gtk.Button = Gtk.Template.Child()

    def __init__(self, content: Gtk.Widget, on_dock: Callable[[bool], None]) -> None:
        GajimAppWindow.__init__(
            self,
            name="SearchWindow",
            title=_("Search"),
            default_width=420,
            default_height=600,
        )

        self._on_dock: Callable[[bool], None] | None = on_dock
        self._show_on_dock = False

        self._connect(self._pop_in_button, "clicked", self._on_pop_in_clicked)

        self._toolbar_view.set_content(content)

    def _on_pop_in_clicked(self, _button: Gtk.Button) -> None:
        self._show_on_dock = True
        self.close()

    def _cleanup(self) -> None:
        on_dock = self._on_dock
        if on_dock is None:
            return

        self._on_dock = None
        self._toolbar_view.set_content(None)
        on_dock(self._show_on_dock)
