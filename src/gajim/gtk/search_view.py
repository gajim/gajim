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
from gajim.common.ged import EventHelper
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.contacts import ResourceContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.models import Message
from gajim.common.types import ChatContactT

from gajim.gtk.alert import AlertDialog
from gajim.gtk.alert import CancelDialogResponse
from gajim.gtk.alert import DialogResponse
from gajim.gtk.badged_contact_label import BadgedContactLabel
from gajim.gtk.builder import get_builder
from gajim.gtk.conversation.message_widget import MessageWidget
from gajim.gtk.dropdown import GajimDropDown
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import check_finalize
from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.util.misc import iterate_listbox_children

log = logging.getLogger("gajim.gtk.search_view")

CSS_CLASS_FIELD_MISSING = "field-missing"


class PlaceholderMode(Enum):
    INITIAL = "initial"
    SEARCHING = "searching"
    NO_RESULTS = "no_results"


@Gtk.Template(string=get_ui_string("search_view.ui"))
class SearchView(Gtk.Box, SignalManager, EventHelper):
    __gtype_name__ = "SearchView"

    __gsignals__ = {
        "hide-search": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "pop-out": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "message-activated": (
            GObject.SignalFlags.RUN_LAST,
            None,
            (str, GObject.TYPE_PYOBJECT),
        ),
    }

    _results_listbox: Gtk.ListBox = Gtk.Template.Child("results_listbox")
    _results_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child("results_scrolled")
    _reset_button: Gtk.Button = Gtk.Template.Child("reset_button")
    _close_button: Gtk.Button = Gtk.Template.Child("close_button")
    _pop_out_button: Gtk.Button = Gtk.Template.Child("pop_out_button")
    _search_button: Gtk.Button = Gtk.Template.Child("search_button")
    _search_entry: Gtk.SearchEntry = Gtk.Template.Child("search_entry")
    _search_header: Gtk.Grid = Gtk.Template.Child("search_header")
    _query_box: Gtk.Box = Gtk.Template.Child("query_box")
    _search_actions: Gtk.Box = Gtk.Template.Child("search_actions")
    _compact_breakpoint: Adw.Breakpoint = Gtk.Template.Child("compact_breakpoint")
    _status_page: Adw.StatusPage = Gtk.Template.Child("status_page")
    _contact_label: BadgedContactLabel = Gtk.Template.Child()
    _search_filters: SearchFilters = Gtk.Template.Child()

    def __init__(self) -> None:
        Gtk.Box.__init__(self)
        SignalManager.__init__(self)
        EventHelper.__init__(self)

        self._account: str | None = None
        self._jid: JID | None = None
        self._selected_contact: tuple[str | None, JID | None] = (None, None)
        self._results_iterator: Generator[Message, None, None] | None = None

        self._search_params_changed = True
        self._last_search_string = ""

        self._contact_label.set_text(_("All Contacts"))
        self._results_listbox.set_header_func(self._header_func)
        self._results_listbox.set_adjustment(self._results_scrolled.get_vadjustment())

        self._setup_search_layout()

        self._connect(
            self._search_filters, "filter-changed", self._on_search_filters_changed
        )
        self._connect(
            self._search_filters, "filter-activated", self._on_search_filters_activated
        )

        self.register_events(
            [
                ("account-enabled", ged.GUI1, self._on_account_state),
                ("account-disabled", ged.GUI1, self._on_account_state),
            ]
        )

        self._connect(self._reset_button, "clicked", self._on_reset_clicked)
        self._connect(self._close_button, "clicked", self._on_hide_clicked)
        self._connect(self._pop_out_button, "clicked", self._on_pop_out_clicked)
        self._connect(self._search_button, "clicked", self._on_search_button_clicked)
        self._connect(self._search_entry, "changed", self._on_search_entry_changed)
        self._connect(self._search_entry, "activate", self._on_search)
        self._connect(self._results_scrolled, "edge-reached", self._on_edge_reached)
        self._connect(self._results_listbox, "row-activated", self._on_row_activated)

    def _setup_search_layout(self) -> None:
        header = self._search_header
        layout = header.get_layout_manager()
        assert isinstance(layout, Gtk.GridLayout)
        query = layout.get_layout_child(self._query_box)
        actions = layout.get_layout_child(self._search_actions)

        # GtkBuilder's <layout> properties have no object IDs for setters.
        compact = self._compact_breakpoint
        for widget, prop, value in (
            (query, "row", 1),
            (query, "column", 0),
            (query, "column-span", 2),
            (actions, "column", 1),
        ):
            compact.add_setter(widget, prop, GObject.Value(GObject.TYPE_INT, value))

    def close_search_session(self) -> None:
        results = self._results_iterator
        self._results_iterator = None
        if results is not None:
            results.close()

    def set_popped_out(self, popped_out: bool) -> None:
        self._pop_out_button.set_visible(not popped_out)
        self._close_button.set_visible(not popped_out)

    def _on_account_state(self, _event: Any) -> None:
        self._select_contact(*self._selected_contact, force=True)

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

    def _on_reset_clicked(self, _button: Gtk.Button) -> None:
        AlertDialog(
            _("Reset Search?"),
            _("This clears the search query, filters, and results."),
            responses=[
                CancelDialogResponse(is_default=False),
                DialogResponse("reset", _("_Reset"), is_default=True),
            ],
            close_response="cancel",
            emit_responses=["reset"],
            callback=self._reset_search,
            parent=self,
        )

    def _reset_search(self) -> None:
        self._select_contact(self._account, self._jid, force=True)

    def _on_hide_clicked(self, _button: Gtk.Button) -> None:
        self.emit("hide-search")

    def _on_pop_out_clicked(self, _button: Gtk.Button) -> None:
        self.emit("pop-out")

    def _clear(self) -> None:
        self._last_search_string = ""
        self._search_entry.set_text("")
        self._search_filters.reset()
        self._unhighlight_search_entry()
        self._search_filters.unhighlight_from_entry()
        self._clear_results()

    def _remove_results(self) -> None:
        self.close_search_session()
        self._results_listbox.set_header_func(None)

        for row in iterate_listbox_children(self._results_listbox):
            assert isinstance(row, ResultRow)
            row.run_destroy()
        self._results_listbox.remove_all()

    def _clear_results(self) -> None:
        self._remove_results()
        # Set placeholder again, otherwise it won't be shown
        self._results_listbox.set_placeholder(self._status_page)

        self._results_listbox.set_header_func(self._header_func)
        self._results_scrolled.get_vadjustment().set_value(0)

        self._set_placeholder_mode(PlaceholderMode.INITIAL)

    def _search_state_changed(self) -> None:
        self._search_params_changed = True
        self._search_button.set_sensitive(True)

    def _on_search_filters_changed(self, search_filters: SearchFilters) -> None:
        use_all = search_filters.get_filters().use_all_from_filter
        self._search_entry.set_sensitive(not use_all)

        if use_all:
            self._last_search_string = self._search_entry.get_text()
            self._search_entry.set_text("")
            self._search_entry.set_placeholder_text(_("Searching all…"))
            self._unhighlight_search_entry()
        else:
            self._search_entry.set_text(self._last_search_string)
            self._search_entry.set_placeholder_text(_("Search…"))
            if not self._last_search_string:
                self._highlight_search_entry()

        self._search_state_changed()

    def _on_search_filters_activated(self, _search_filters: SearchFilters) -> None:
        self._search_entry.activate()
        self._search_state_changed()

    def _on_search_entry_changed(self, entry: Gtk.Entry) -> None:
        if not self._search_filters.get_filters().use_all_from_filter:
            self._last_search_string = entry.get_text()
        self._unhighlight_search_entry()
        self._search_state_changed()

    def _on_search_button_clicked(self, _button: Gtk.Button, *args: Any) -> None:
        self._search(self._search_entry.get_text())

    def _on_search(self, entry: Gtk.Entry) -> None:
        self._search(entry.get_text())

    def _highlight_search_entry(self) -> None:
        self._search_entry.add_css_class(CSS_CLASS_FIELD_MISSING)

    def _unhighlight_search_entry(self) -> None:
        self._search_entry.remove_css_class(CSS_CLASS_FIELD_MISSING)

    def _validate_search(self) -> bool:
        # Return early if search string did not change
        # (prevents burst of db queries when holding enter).
        if not self._search_params_changed:
            return False

        valid = True
        if (
            not self._search_filters.get_filters().use_all_from_filter
            and not self._search_entry.get_text()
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
        self._search_button.set_sensitive(False)

        search_filter = self._search_filters.get_filters()
        if not text and not search_filter.use_all_from_filter:
            return

        if search_filter.use_all_from_filter:
            text = ""
        else:
            self._last_search_string = text

        account, jid = self._selected_contact
        from_users = (
            search_filter.usernames
            if search_filter.direction is ChatDirection.INCOMING
            else None
        )

        results = app.storage.archive.search_archive(
            account,
            jid,
            text,
            from_users=from_users,
            before=search_filter.before,
            after=search_filter.after,
            direction=search_filter.direction,
        )
        self._show_results(results)

    def _show_results(self, results: Generator[Message, None, None]) -> None:
        self._clear_results()
        self._set_placeholder_mode(PlaceholderMode.SEARCHING)
        self._results_iterator = results
        self._add_results()

    def _set_placeholder_mode(self, placeholder_mode: PlaceholderMode) -> None:
        if placeholder_mode == PlaceholderMode.SEARCHING:
            self._status_page.set_title(_("Searching…"))
            self._status_page.set_description(None)
            self._status_page.set_paintable(
                Adw.SpinnerPaintable(widget=self._status_page)
            )
            return

        if placeholder_mode == PlaceholderMode.NO_RESULTS:
            text = _("No Results Found")
            description = _("Try a different search")
        else:
            # PlaceholderMode.INITIAL
            text = _("Search")
            description = _("Search in chats…")

        self._status_page.set_icon_name("lucide-search-symbolic")
        self._status_page.set_title(text)
        self._status_page.set_description(description)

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
            self._results_listbox.append(result_row)
            has_results = True

        if not has_results:
            self._set_placeholder_mode(PlaceholderMode.NO_RESULTS)

    def _on_edge_reached(
        self, _scrolledwin: Gtk.ScrolledWindow, pos: Gtk.PositionType
    ) -> None:
        if pos != Gtk.PositionType.BOTTOM or self._results_iterator is None:
            return

        self._add_results()

    def _on_row_activated(self, _listbox: Gtk.ListBox, row: ResultRow) -> None:
        self.emit("message-activated", row.account, row.message)

    def set_focus(self) -> None:
        self._search_entry.grab_focus()

    def select_chat_contact(self) -> None:
        self._select_contact(self._account, self._jid)

    def _select_contact(
        self, account: str | None, jid: JID | None, *, force: bool = False
    ) -> None:
        if jid is None or account not in app.settings.get_active_accounts():
            account = None
            jid = None
        if not force and self._selected_contact == (account, jid):
            return
        self._selected_contact = account, jid

        if account is None or jid is None:
            contact = None
            self._contact_label.set_text(_("All Contacts"))
        else:
            client = app.get_client(account)
            contact = client.get_module("Contacts").get_contact(jid)
            assert not isinstance(contact, ResourceContact)
            self._contact_label.set_contact(contact)

        self._search_filters.set_contact(contact)
        self._clear()

    def set_context(self, account: str | None, jid: JID | None) -> None:
        self._account = account
        self._jid = jid


class RowHeader(Gtk.Box):
    def __init__(self, account: str, jid: JID, timestamp: dt.datetime) -> None:
        Gtk.Box.__init__(self)
        self.set_hexpand(True)

        self._ui = get_builder("search_result.ui", widgets=["header_box"])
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

        self._ui = get_builder("search_result.ui", widgets=["result_row_grid"])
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
