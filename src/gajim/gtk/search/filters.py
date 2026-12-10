# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.types import ChatContactT

from gajim.gtk.dropdown import GajimDropDown
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import get_ui_string

CSS_CLASS_FIELD_MISSING = "field-missing"


@dataclass
class SearchFilterData:
    usernames: list[str] | None
    use_all_from_filter: bool | None
    before: dt.datetime | None
    after: dt.datetime | None
    direction: ChatDirection | None


@Gtk.Template(string=get_ui_string("search_filters.ui"))
class SearchFilters(Gtk.Expander, SignalManager):
    __gtype_name__ = "SearchFilters"

    __gsignals__ = {
        "filter-changed": (GObject.SignalFlags.RUN_LAST, None, ()),
        "filter-activated": (
            GObject.SignalFlags.RUN_LAST,
            None,
            (),
        ),
    }

    _filter_from_entry: Gtk.Entry = Gtk.Template.Child("filter_from_entry")
    _filter_from_dropdown: GajimDropDown[ChatDirection | None] = Gtk.Template.Child(
        "filter_from_dropdown"
    )
    _search_all_from_checkbutton: Gtk.CheckButton = Gtk.Template.Child(
        "search_all_from_checkbutton"
    )
    _filter_date_before_calendar: Gtk.Calendar = Gtk.Template.Child(
        "filter_date_before_calendar"
    )
    _filter_date_after_calendar: Gtk.Calendar = Gtk.Template.Child(
        "filter_date_after_calendar"
    )
    _filter_date_before_reset_button: Gtk.Button = Gtk.Template.Child(
        "filter_date_before_reset_button"
    )
    _filter_date_after_reset_button: Gtk.Button = Gtk.Template.Child(
        "filter_date_after_reset_button"
    )
    _filter_before_button: Gtk.MenuButton = Gtk.Template.Child("filter_before_button")
    _filter_before_label: Gtk.Label = Gtk.Template.Child("filter_before_label")
    _filter_after_button: Gtk.MenuButton = Gtk.Template.Child("filter_after_button")
    _filter_after_label: Gtk.Label = Gtk.Template.Child("filter_after_label")
    _filter_date_before_popover: Gtk.Popover = Gtk.Template.Child(
        "filter_date_before_popover"
    )
    _filter_date_after_popover: Gtk.Popover = Gtk.Template.Child(
        "filter_date_after_popover"
    )
    _filter_from_desc_label: Gtk.Label = Gtk.Template.Child("filter_from_desc_label")

    def __init__(self) -> None:
        Gtk.Expander.__init__(self)
        SignalManager.__init__(self)

        self._direction = None
        self._use_all_from_filter = False
        self._is_bare_contact = False
        self._after: dt.datetime | None = None
        self._before: dt.datetime | None = None

        self._update_dropdown()

        self._connect(self._filter_from_entry, "changed", self._on_filter_from_changed)
        self._connect(
            self._filter_from_entry, "activate", self._on_from_entry_activated
        )
        self._connect(
            self._filter_from_dropdown,
            "notify::selected",
            self._on_filter_from_dropdown_selected,
        )
        self._connect(
            self._search_all_from_checkbutton, "toggled", self._on_from_toggled
        )
        self._connect(
            self._filter_date_before_calendar, "day-selected", self._on_date_selected
        )
        self._connect(
            self._filter_date_after_calendar, "day-selected", self._on_date_selected
        )

        self._connect(
            self._filter_date_before_reset_button,
            "clicked",
            self._on_date_reset_clicked,
        )
        self._connect(
            self._filter_date_after_reset_button,
            "clicked",
            self._on_date_reset_clicked,
        )

    def _update_dropdown(self) -> None:
        self._filter_from_dropdown.set_data(
            {
                None: _("All"),
                ChatDirection.OUTGOING: _("Myself"),
                ChatDirection.INCOMING: _("Contact")
                if self._is_bare_contact
                else _("Nick"),
            }
        )

    def _on_filter_from_changed(self, _entry: Gtk.Entry) -> None:
        self.unhighlight_from_entry()
        self._update_state()

    def _on_from_entry_activated(self, _entry: Gtk.Entry) -> None:
        self.emit("filter-activated")

    def _on_filter_from_dropdown_selected(
        self, dropdown: GajimDropDown[ChatDirection | None], _pspec: GObject.ParamSpec
    ) -> None:
        self._filter_from_entry.set_text("")
        self._direction = dropdown.get_selected_key()
        self._update_state()

    def _on_from_toggled(self, _checkbox: Gtk.CheckButton) -> None:
        self._update_state()

    def _on_date_selected(self, calendar: Gtk.Calendar) -> None:
        g_datetime = calendar.get_date()
        datetime = dt.datetime(*g_datetime.get_ymd(), tzinfo=dt.UTC)
        date_format = app.settings.get("date_format")

        if self._filter_before_button.get_active():
            self._before = datetime
            self._filter_before_label.set_text(datetime.strftime(date_format))

        elif self._filter_after_button.get_active():
            self._after = datetime
            self._filter_after_label.set_text(datetime.strftime(date_format))

        else:
            raise ValueError

        self._update_state()
        self.emit("filter-activated")

    def _on_date_reset_clicked(self, _button: Gtk.Button) -> None:
        if self._filter_before_button.get_active():
            self._before = None
            self._filter_before_label.set_text("-")
            self._filter_date_before_popover.popdown()

        elif self._filter_after_button.get_active():
            self._after = None
            self._filter_after_label.set_text("-")
            self._filter_date_after_popover.popdown()

        else:
            raise ValueError

        self._update_state()
        self.emit("filter-activated")

    def _update_state(self) -> None:
        if self._is_bare_contact:
            self._filter_from_entry.set_text("")

        show_entry = (
            self._direction is ChatDirection.INCOMING and not self._is_bare_contact
        )
        self._filter_from_entry.set_visible(show_entry)

        consider_direction = self._direction is not None
        self._search_all_from_checkbutton.set_visible(consider_direction)

        from_filter_entry = self._filter_from_entry.get_text()

        if self._direction is ChatDirection.OUTGOING:
            self._search_all_from_checkbutton.set_sensitive(True)

        self._use_all_from_filter = (
            self._search_all_from_checkbutton.get_active()
            and self._direction is not None
        )

        if any((from_filter_entry, consider_direction, self._before, self._after)):
            self.set_label(_("Search Filters (Active)"))
        else:
            self.set_label(_("Search Filters"))

        self.emit("filter-changed")

    def reset(self) -> None:
        self._use_all_from_filter = False
        self._filter_from_dropdown.select_key(None)
        self._direction = None
        self._before = None
        self._after = None

        self._filter_before_label.set_text("-")
        self._filter_after_label.set_text("-")

        self._filter_from_entry.set_text("")
        self._search_all_from_checkbutton.set_active(False)

        self.set_label(_("Search Filters"))
        self._update_state()

    def highlight_from_entry(self) -> None:
        self._filter_from_entry.add_css_class(CSS_CLASS_FIELD_MISSING)

    def unhighlight_from_entry(self) -> None:
        self._filter_from_entry.remove_css_class(CSS_CLASS_FIELD_MISSING)

    def validate(self) -> bool:
        valid = (
            self._direction is not ChatDirection.INCOMING
            or self._is_bare_contact
            or bool(self._filter_from_entry.get_text())
        )
        if not valid:
            self.highlight_from_entry()
        return valid

    def set_contact(self, contact: ChatContactT | None) -> None:
        if contact is None:
            self._is_bare_contact = False
            self._filter_from_desc_label.set_visible(False)
            self._filter_from_dropdown.set_visible(False)
            self._filter_from_entry.set_visible(False)
            self._search_all_from_checkbutton.set_visible(False)
            self.emit("filter-changed")
            return

        self._is_bare_contact = isinstance(contact, BareContact)

        self._update_dropdown()

        self._filter_from_desc_label.set_visible(True)
        self._filter_from_dropdown.set_visible(True)

        self._direction = None
        self._search_all_from_checkbutton.set_active(False)

        self._update_state()

    def get_filters(self) -> SearchFilterData:
        usernames: list[str] = []
        username = self._filter_from_entry.get_text() or None
        if username is not None:
            usernames.append(username)

        return SearchFilterData(
            usernames=usernames or None,
            use_all_from_filter=self._use_all_from_filter,
            before=self._before,
            after=self._after,
            direction=self._direction,
        )
