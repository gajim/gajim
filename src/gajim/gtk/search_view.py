# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any

import datetime as dt
import itertools
import logging
from collections.abc import Generator
from dataclasses import dataclass
from enum import Enum

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app
from gajim.common import ged
from gajim.common.client import Client
from gajim.common.const import AvatarSize
from gajim.common.const import Direction
from gajim.common.ged import EventHelper
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.contacts import ResourceContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.models import Message

from gajim.gtk.builder import get_builder
from gajim.gtk.conversation.message_widget import MessageWidget
from gajim.gtk.dropdown import GajimDropDown
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import check_finalize
from gajim.gtk.util.misc import convert_py_to_glib_datetime
from gajim.gtk.util.misc import iterate_listbox_children

log = logging.getLogger("gajim.gtk.search_view")

CSS_CLASS_FIELD_MISSING = "field-missing"


class PlaceholderMode(Enum):
    INITIAL = "initial"
    SEARCHING = "searching"
    NO_RESULTS = "no_results"


class SearchView(Gtk.Box, SignalManager, EventHelper):
    __gtype_name__ = "SearchView"

    __gsignals__ = {
        "hide-search": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "message-activated": (
            GObject.SignalFlags.RUN_LAST,
            None,
            (str, GObject.TYPE_PYOBJECT),
        ),
        "pop-out": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self) -> None:
        Gtk.Box.__init__(self, width_request=300)
        SignalManager.__init__(self)
        EventHelper.__init__(self)

        self._account: str | None = None
        self._jid: JID | None = None
        self._results_iterator: Generator[Message, None, None] | None = None

        self._search_params_changed = True
        self._last_search_string = ""
        self._first_date: dt.datetime | None = None
        self._last_date: dt.datetime | None = None

        self._ui = get_builder("search_view.ui", ["search_box"])
        self._ui.results_listbox.set_header_func(self._header_func)
        self.append(self._ui.search_box)

        self._search_filters = SearchFilters()
        self._connect(
            self._search_filters, "filter-changed", self._on_search_filters_changed
        )
        self._connect(
            self._search_filters, "filter-activated", self._on_search_filters_activated
        )
        self._ui.search_filters_box.append(self._search_filters)

        self.register_events(
            [
                ("account-enabled", ged.GUI1, self._on_account_state),
                ("account-disabled", ged.GUI1, self._on_account_state),
            ]
        )

        self._connect(self._ui.calendar, "day-selected", self._on_date_selected)
        self._connect(self._ui.calendar, "notify::month", self._on_month_changed)
        self._connect(self._ui.calendar, "notify::year", self._on_month_changed)

        self._connect(
            self._ui.calendar_button, "notify::active", self._on_calender_button_clicked
        )
        self._connect(
            self._ui.first_day_button, "clicked", self._on_first_date_selected
        )
        self._connect(
            self._ui.previous_day_button, "clicked", self._on_previous_date_selected
        )
        self._connect(self._ui.next_day_button, "clicked", self._on_next_date_selected)
        self._connect(self._ui.last_day_button, "clicked", self._on_last_date_selected)
        self._connect(self._ui.close_button, "clicked", self._on_hide_clicked)
        self._connect(self._ui.pop_out_button, "clicked", self._on_pop_out_clicked)
        self._connect(self._ui.search_button, "clicked", self._on_search_button_clicked)
        self._connect(self._ui.search_entry, "changed", self._on_search_entry_changed)
        self._connect(self._ui.search_entry, "activate", self._on_search)
        self._connect(
            self._ui.search_checkbutton, "toggled", self._on_search_all_toggled
        )
        self._connect(self._ui.results_scrolled, "edge-reached", self._on_edge_reached)
        self._connect(self._ui.results_listbox, "row-activated", self._on_row_activated)

    def close_search_session(self) -> None:
        results = self._results_iterator
        self._results_iterator = None
        if results is not None:
            results.close()

    def set_popped_out(self, popped_out: bool) -> None:
        self._ui.pop_out_button.set_visible(not popped_out)
        self._ui.close_button.set_visible(not popped_out)

    def _on_account_state(self, _event: Any) -> None:
        self._clear()

    @staticmethod
    def _header_func(row: ResultRow, before: ResultRow | None) -> None:
        if before is None:
            row.set_header(RowHeader(row.account, row.remote_jid, row.timestamp))
        else:
            if before.remote_jid != row.remote_jid:
                row.set_header(RowHeader(row.account, row.remote_jid, row.timestamp))
            elif before.local_timestamp.date() != row.local_timestamp.date():
                row.set_header(RowHeader(row.account, row.remote_jid, row.timestamp))
            else:
                row.set_header(None)

    def _on_hide_clicked(self, _button: Gtk.Button) -> None:
        self.emit("hide-search")
        self._clear()

    def _on_pop_out_clicked(self, _button: Gtk.Button) -> None:
        self.emit("pop-out")

    def _clear(self) -> None:
        self._last_search_string = ""
        self._ui.search_entry.set_text("")
        self._search_filters.reset()
        self._unhighlight_search_entry()
        self._search_filters.unhighlight_from_entry()
        self._clear_results()

    def _remove_results(self) -> None:
        self.close_search_session()
        self._ui.results_listbox.set_header_func(None)

        for row in iterate_listbox_children(self._ui.results_listbox):
            assert isinstance(row, ResultRow)
            row.run_destroy()
        self._ui.results_listbox.remove_all()

    def _clear_results(self) -> None:
        self._remove_results()
        # Set placeholder again, otherwise it won't be shown
        self._ui.results_listbox.set_placeholder(self._ui.status_page)

        self._ui.results_listbox.set_header_func(self._header_func)
        self._ui.results_scrolled.get_vadjustment().set_value(0)

        self._set_placeholder_mode(PlaceholderMode.INITIAL)

    def _search_state_changed(self) -> None:
        self._search_params_changed = True
        self._ui.search_button.set_sensitive(True)

    def _on_search_all_toggled(self, _checkbutton: Gtk.CheckButton) -> None:
        self._search_state_changed()

    def _on_search_filters_changed(self, search_filters: SearchFilters) -> None:
        use_all = search_filters.get_filters().use_all_from_filter
        self._ui.search_entry.set_sensitive(not use_all)

        if use_all:
            self._last_search_string = self._ui.search_entry.get_text()
            self._ui.search_entry.set_text("")
            self._ui.search_entry.set_placeholder_text(_("Searching all…"))
            self._unhighlight_search_entry()
        else:
            self._ui.search_entry.set_text(self._last_search_string)
            self._ui.search_entry.set_placeholder_text(_("Search…"))
            if not self._last_search_string:
                self._highlight_search_entry()

        self._search_state_changed()

    def _on_search_filters_activated(self, _search_filters: SearchFilters) -> None:
        self._ui.search_entry.activate()
        self._search_state_changed()

    def _on_search_entry_changed(self, entry: Gtk.Entry) -> None:
        if not self._search_filters.get_filters().use_all_from_filter:
            self._last_search_string = entry.get_text()
        self._unhighlight_search_entry()
        self._search_state_changed()

    def _on_search_button_clicked(self, _button: Gtk.Button, *args: Any) -> None:
        self._search(self._ui.search_entry.get_text())

    def _on_search(self, entry: Gtk.Entry) -> None:
        self._search(entry.get_text())

    def _highlight_search_entry(self) -> None:
        self._ui.search_entry.add_css_class(CSS_CLASS_FIELD_MISSING)

    def _unhighlight_search_entry(self) -> None:
        self._ui.search_entry.remove_css_class(CSS_CLASS_FIELD_MISSING)

    def _validate_search(self) -> bool:
        # Return early if search string did not change
        # (prevents burst of db queries when holding enter).
        if not self._search_params_changed:
            return False

        valid = True
        if (
            not self._search_filters.get_filters().use_all_from_filter
            and not self._ui.search_entry.get_text()
        ):
            self._highlight_search_entry()
            valid = False

        if not self._search_filters.validate():
            valid = False

        return valid

    def _search(self, text: str) -> None:
        if not self._validate_search():
            return

        self._search_params_changed = False
        self._ui.search_button.set_sensitive(False)

        search_filter = self._search_filters.get_filters()
        if not text and not search_filter.use_all_from_filter:
            return

        if search_filter.use_all_from_filter:
            text = ""
        else:
            self._last_search_string = text

        self._clear_results()

        everywhere = self._ui.search_checkbutton.get_active()
        context = self._account is not None and self._jid is not None
        if not context:
            self._ui.search_checkbutton.set_active(True)

        account = None
        jid = None
        if context and (not everywhere or search_filter.from_contact):
            assert self._account is not None
            assert self._jid is not None
            jid = self._jid
            if not everywhere:
                account = self._account

        from_users = (
            search_filter.usernames
            if search_filter.direction is ChatDirection.INCOMING
            else None
        )

        self._set_placeholder_mode(PlaceholderMode.SEARCHING)
        self._results_iterator = app.storage.archive.search_archive(
            account,
            jid,
            text,
            from_users=from_users,
            before=search_filter.before,
            after=search_filter.after,
            direction=search_filter.direction,
        )
        self._add_results()

    def _set_placeholder_mode(self, placeholder_mode: PlaceholderMode) -> None:
        if placeholder_mode == PlaceholderMode.SEARCHING:
            self._ui.status_page.set_title(_("Searching…"))
            self._ui.status_page.set_description(None)
            self._ui.status_page.set_paintable(
                Adw.SpinnerPaintable(widget=self._ui.status_page)
            )
            return

        if placeholder_mode == PlaceholderMode.NO_RESULTS:
            text = _("No Results Found")
            description = _("Try a different search")
        else:
            # PlaceholderMode.INITIAL
            text = _("Search")
            description = _("Search in chats…")

        self._ui.status_page.set_icon_name("lucide-search-symbolic")
        self._ui.status_page.set_title(text)
        self._ui.status_page.set_description(description)

    def _add_results(self) -> None:
        assert self._results_iterator is not None
        has_results = False
        for message in itertools.islice(self._results_iterator, 25):
            # With the current database design for corrections, we found
            # no way of only searching within the last correction of a
            # message so the search can return the original message, the
            # last correction or any in between correction.

            if message.get_last_correction() is not None:
                # This is only true for original messages which have
                # corrections, dont show them because they are obsolete
                continue

            if message.correction_id:
                # This is only true for the correction of a message.
                # We need to find out if this correction is obsolete by
                # checking if this correction is the last correction

                original_message = app.storage.archive.get_corrected_message(message)
                if original_message is None:
                    continue

                last_correction = original_message.get_last_correction()
                assert last_correction is not None
                if message.pk != last_correction.pk:
                    # This was a search hit on a correction which is not
                    # the last correction available, so ignore it
                    continue

            result_row = ResultRow(message)
            self._ui.results_listbox.append(result_row)
            has_results = True

        if not has_results:
            self._set_placeholder_mode(PlaceholderMode.NO_RESULTS)

    def _on_edge_reached(
        self, _scrolledwin: Gtk.ScrolledWindow, pos: Gtk.PositionType
    ) -> None:
        if pos != Gtk.PositionType.BOTTOM or self._results_iterator is None:
            return

        self._add_results()

    def _on_calender_button_clicked(
        self, menu_button: Gtk.MenuButton, *args: Any
    ) -> None:
        if menu_button.get_active():
            self._update_calendar()

    def _update_calendar(self) -> None:
        assert self._jid is not None
        assert self._account is not None

        first_log = app.storage.archive.get_first_message_ts(self._account, self._jid)
        if first_log is None:
            return
        self._first_date = first_log.astimezone()
        last_log = app.storage.archive.get_last_message_ts(self._account, self._jid)
        if last_log is None:
            return
        self._last_date = last_log.astimezone()

        self._ui.calendar.select_day(convert_py_to_glib_datetime(self._last_date))
        self._update_marks()

    def _on_month_changed(self, _calendar: Gtk.Calendar, *args: Any) -> None:
        self._update_marks()

    def _on_year_changed(self, _calendar: Gtk.Calendar, *args: Any) -> None:
        self._update_marks()

    def _update_marks(self) -> None:
        # Mark days with history in calendar
        date_time = self._ui.calendar.get_date()
        if date_time.get_year() < 1900:
            new_date_time = GLib.DateTime.new_from_iso8601("1900-01-01T00:00:00Z")
            assert new_date_time
            self._ui.calendar.select_day(new_date_time)
            return

        self._ui.calendar.clear_marks()

        assert self._jid is not None
        assert self._account is not None

        history_days = app.storage.archive.get_days_containing_messages(
            self._account, self._jid, date_time.get_year(), date_time.get_month()
        )
        for day in history_days:
            self._ui.calendar.mark_day(day)

    def _on_date_selected(self, calendar: Gtk.Calendar) -> None:
        date_time = calendar.get_date()
        date = dt.datetime(*date_time.get_ymd())
        app.window.get_control().scroll_to_date(date)

    def _on_first_date_selected(self, _button: Gtk.Button) -> None:
        assert self._first_date is not None
        self._ui.calendar.select_day(convert_py_to_glib_datetime(self._first_date))

    def _on_last_date_selected(self, _button: Gtk.Button) -> None:
        assert self._last_date is not None
        self._ui.calendar.select_day(convert_py_to_glib_datetime(self._last_date))

    def _on_previous_date_selected(self, _button: Gtk.Button) -> None:
        delta = dt.timedelta(days=-1)
        assert self._first_date is not None
        self._select_date(delta, self._first_date.date(), Direction.NEXT)

    def _on_next_date_selected(self, _button: Gtk.Button) -> None:
        delta = dt.timedelta(days=1)
        assert self._last_date is not None
        self._select_date(delta, self._last_date.date(), Direction.PREV)

    def _select_date(
        self, delta: dt.timedelta, end_date: dt.date, direction: Direction
    ) -> None:
        # Iterate through days until history entry found or
        # supplied end_date (first_date/last_date) reached

        g_datetime = self._ui.calendar.get_date()
        date = dt.date(*g_datetime.get_ymd())

        assert self._jid is not None
        assert self._account is not None

        day_has_messages = False
        while not day_has_messages:
            if direction == Direction.PREV:
                if end_date <= date:
                    return
            else:
                if end_date >= date:
                    return

            date = date + delta
            if date == end_date:
                break
            day_has_messages = self._ui.calendar.get_day_is_marked(date.day)

        self._ui.calendar.select_day(convert_py_to_glib_datetime(date))

    def _on_row_activated(self, _listbox: Gtk.ListBox, row: ResultRow) -> None:
        search_all = self._ui.search_checkbutton.get_active()
        self.emit("message-activated", row.account, row.message)
        self._ui.search_checkbutton.set_active(search_all)

    def set_focus(self) -> None:
        self._ui.search_entry.grab_focus()

    def select_chat_contact(self) -> None:
        self._ui.search_checkbutton.set_active(self._account is None)
        self._clear()

    def set_context(self, account: str | None, jid: JID | None) -> None:
        self._account = account
        self._jid = jid

        self._search_filters.set_context(account, jid)
        self._ui.calendar_button.set_sensitive(
            account is not None and jid is not None
        )


class RowHeader(Gtk.Box):
    def __init__(self, account: str, jid: JID, timestamp: dt.datetime) -> None:
        Gtk.Box.__init__(self)
        self.set_hexpand(True)

        self._ui = get_builder("search_view.ui", ["header_box"])
        self.append(self._ui.header_box)

        client = app.get_client(account)
        contact = client.get_module("Contacts").get_contact(jid)
        assert isinstance(
            contact, BareContact | GroupchatContact | GroupchatParticipant
        )
        self._ui.header_name_label.set_text(contact.name or "")

        local_timestamp = timestamp.astimezone()

        format_string = app.settings.get("time_format")
        if local_timestamp.date() <= dt.datetime.today().date():
            format_string = app.settings.get("date_format")
        self._ui.header_date_label.set_text(local_timestamp.strftime(format_string))


class ResultRow(Gtk.ListBoxRow):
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

        self.add_css_class("search-view-row")
        self.add_css_class("opacity-0")

        self._ui = get_builder("search_view.ui", ["result_row_grid"])
        self.set_child(self._ui.result_row_grid)

        contact_name = self.contact.name
        if self.type == MessageType.GROUPCHAT:
            contact_name = message.resource or self.remote_jid.localpart
            assert contact_name is not None

        self._ui.row_name_label.set_text(contact_name)

        avatar = self._get_avatar(self.direction, contact_name)
        self._ui.row_avatar.set_pixel_size(AvatarSize.ROSTER)
        self._ui.row_avatar.set_from_paintable(avatar)

        format_string = app.settings.get("time_format")
        self._ui.row_time_label.set_text(self.local_timestamp.strftime(format_string))

        text = message.text
        assert text is not None

        message_widget = MessageWidget(self.account, selectable=False)
        message_widget.add_with_styling(text, nickname=contact_name)
        self._ui.result_row_grid.attach(message_widget, 1, 1, 2, 1)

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


@dataclass
class SearchFilterData:
    usernames: list[str] | None
    from_contact: bool
    use_all_from_filter: bool | None
    before: dt.datetime | None
    after: dt.datetime | None
    direction: ChatDirection | None


class SearchFilters(Gtk.Expander, SignalManager):
    __gsignals__ = {
        "filter-changed": (GObject.SignalFlags.RUN_LAST, None, ()),
        "filter-activated": (
            GObject.SignalFlags.RUN_LAST,
            None,
            (),
        ),
    }

    def __init__(self) -> None:
        Gtk.Expander.__init__(self, label=_("Search Filters"))
        SignalManager.__init__(self)

        self._direction = None
        self._use_all_from_filter = False
        self._is_bare_contact = False
        self._after: dt.datetime | None = None
        self._before: dt.datetime | None = None

        self._ui = get_builder(
            "search_view.ui", ["filter_date_selector_popover", "search_filters_grid"]
        )
        self.set_child(self._ui.search_filters_grid)

        self._update_dropdown()

        self._connect(
            self._ui.filter_from_entry, "changed", self._on_filter_from_changed
        )
        self._connect(
            self._ui.filter_from_entry, "activate", self._on_from_entry_activated
        )
        self._connect(
            self._ui.filter_from_dropdown,
            "notify::selected",
            self._on_filter_from_dropdown_selected,
        )
        self._connect(
            self._ui.search_all_from_checkbutton, "toggled", self._on_from_toggled
        )
        self._connect(
            self._ui.filter_date_before_calendar, "day-selected", self._on_date_selected
        )
        self._connect(
            self._ui.filter_date_after_calendar, "day-selected", self._on_date_selected
        )

        self._connect(
            self._ui.filter_date_before_reset_button,
            "clicked",
            self._on_date_reset_clicked,
        )
        self._connect(
            self._ui.filter_date_after_reset_button,
            "clicked",
            self._on_date_reset_clicked,
        )

    def _update_dropdown(self) -> None:
        self._ui.filter_from_dropdown.set_data(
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
        self._ui.filter_from_entry.set_text("")
        self._direction = dropdown.get_selected_key()
        self._update_state()

    def _on_from_toggled(self, _checkbox: Gtk.CheckButton) -> None:
        self._update_state()

    def _on_date_selected(self, calendar: Gtk.Calendar) -> None:
        g_datetime = calendar.get_date()
        datetime = dt.datetime(*g_datetime.get_ymd(), tzinfo=dt.UTC)
        date_format = app.settings.get("date_format")

        if self._ui.filter_before_button.get_active():
            self._before = datetime
            self._ui.filter_before_label.set_text(datetime.strftime(date_format))

        elif self._ui.filter_after_button.get_active():
            self._after = datetime
            self._ui.filter_after_label.set_text(datetime.strftime(date_format))

        else:
            raise ValueError

        self._update_state()
        self.emit("filter-activated")

    def _on_date_reset_clicked(self, _button: Gtk.Button) -> None:
        if self._ui.filter_before_button.get_active():
            self._before = None
            self._ui.filter_before_label.set_text("-")
            self._ui.filter_date_before_popover.popdown()

        elif self._ui.filter_after_button.get_active():
            self._after = None
            self._ui.filter_after_label.set_text("-")
            self._ui.filter_date_after_popover.popdown()

        else:
            raise ValueError

        self._update_state()
        self.emit("filter-activated")

    def _update_state(self) -> None:
        if self._is_bare_contact:
            self._ui.filter_from_entry.set_text("")

        show_entry = (
            self._direction is ChatDirection.INCOMING and not self._is_bare_contact
        )
        self._ui.filter_from_entry.set_visible(show_entry)

        consider_direction = self._direction is not None
        self._ui.search_all_from_checkbutton.set_visible(consider_direction)

        from_filter_entry = self._ui.filter_from_entry.get_text()

        if self._direction is ChatDirection.OUTGOING:
            self._ui.search_all_from_checkbutton.set_sensitive(True)

        self._use_all_from_filter = (
            self._ui.search_all_from_checkbutton.get_active()
            and self._direction is not None
        )

        if any((from_filter_entry, consider_direction, self._before, self._after)):
            self.set_label(_("Search Filters (Active)"))
        else:
            self.set_label(_("Search Filters"))

        self.emit("filter-changed")

    def reset(self) -> None:
        self._use_all_from_filter = False
        self._ui.filter_from_dropdown.select_key(None)
        self._direction = None
        self._before = None
        self._after = None

        self._ui.filter_before_label.set_text("-")
        self._ui.filter_after_label.set_text("-")

        self._ui.filter_from_entry.set_text("")
        self._ui.search_all_from_checkbutton.set_active(False)

        self.set_label(_("Search Filters"))
        self._update_state()

    def highlight_from_entry(self) -> None:
        self._ui.filter_from_entry.add_css_class(CSS_CLASS_FIELD_MISSING)

    def unhighlight_from_entry(self) -> None:
        self._ui.filter_from_entry.remove_css_class(CSS_CLASS_FIELD_MISSING)

    def validate(self) -> bool:
        valid = (
            self._direction is not ChatDirection.INCOMING
            or self._is_bare_contact
            or bool(self._ui.filter_from_entry.get_text())
        )
        if not valid:
            self.highlight_from_entry()
        return valid

    def set_context(self, account: str | None, jid: JID | None) -> None:
        if account is None or jid is None:
            self._is_bare_contact = False
            self._ui.filter_from_desc_label.set_visible(False)
            self._ui.filter_from_dropdown.set_visible(False)
            self._ui.filter_from_entry.set_visible(False)
            self._ui.search_all_from_checkbutton.set_visible(False)
            self.emit("filter-changed")
            return

        client = app.get_client(account)
        contact = client.get_module("Contacts").get_contact(jid)
        self._is_bare_contact = isinstance(contact, BareContact)

        self._update_dropdown()

        self._ui.filter_from_desc_label.set_visible(True)
        self._ui.filter_from_dropdown.set_visible(True)

        self._direction = None
        self._ui.search_all_from_checkbutton.set_active(False)

        self._update_state()

    def get_filters(self) -> SearchFilterData:
        usernames: list[str] = []
        username = self._ui.filter_from_entry.get_text() or None
        if username is not None:
            usernames.append(username)

        return SearchFilterData(
            usernames=usernames or None,
            from_contact=(
                self._is_bare_contact and self._direction is ChatDirection.INCOMING
            ),
            use_all_from_filter=self._use_all_from_filter,
            before=self._before,
            after=self._after,
            direction=self._direction,
        )
