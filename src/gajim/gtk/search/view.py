# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any

import itertools
from collections.abc import Generator
from enum import Enum

from gi.repository import Adw
from gi.repository import GObject
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app
from gajim.common import ged
from gajim.common.ged import EventHelper
from gajim.common.i18n import _
from gajim.common.modules.contacts import ResourceContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.models import Message

from gajim.gtk.alert import AlertDialog
from gajim.gtk.alert import CancelDialogResponse
from gajim.gtk.alert import DialogResponse
from gajim.gtk.badged_contact_label import BadgedContactLabel
from gajim.gtk.conversation.clamp import ConversationClamp
from gajim.gtk.search.filters import CSS_CLASS_FIELD_MISSING
from gajim.gtk.search.filters import SearchFilters
from gajim.gtk.search.rows import ResultRow
from gajim.gtk.search.rows import RowHeader
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.util.misc import iterate_listbox_children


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

    _results_clamp: ConversationClamp = Gtk.Template.Child("results_clamp")
    _results_listbox: Gtk.ListBox = Gtk.Template.Child("results_listbox")
    _results_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child("results_scrolled")
    _reset_button: Gtk.Button = Gtk.Template.Child("reset_button")
    _close_button: Gtk.Button = Gtk.Template.Child("close_button")
    _pop_out_button: Gtk.Button = Gtk.Template.Child("pop_out_button")
    _search_button: Gtk.Button = Gtk.Template.Child("search_button")
    _search_entry: Gtk.SearchEntry = Gtk.Template.Child("search_entry")
    _search_header: Gtk.Grid = Gtk.Template.Child("search_header")
    _query_clamp: Adw.Clamp = Gtk.Template.Child("query_clamp")
    _filters_clamp: Adw.Clamp = Gtk.Template.Child("filters_clamp")
    _search_actions: Gtk.Box = Gtk.Template.Child("search_actions")
    _filters_breakpoint: Adw.Breakpoint = Gtk.Template.Child("filters_breakpoint")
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
        self._show_result_chat_name = True

        self._search_params_changed = True
        self._last_search_string = ""

        self._contact_label.set_text(_("All Contacts"))
        self._results_listbox.set_header_func(self._header_func)
        self._results_listbox.set_adjustment(self._results_scrolled.get_vadjustment())

        self._setup_search_layout()
        self._connect(self, "map", self._update_filters_breakpoint)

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
        query = layout.get_layout_child(self._query_clamp)
        actions = layout.get_layout_child(self._search_actions)
        filters = layout.get_layout_child(self._filters_clamp)

        # GtkBuilder's <layout> properties have no object IDs for setters.
        compact = self._compact_breakpoint
        for widget, prop, value in (
            (query, "row", 1),
            (query, "column", 0),
            (query, "column-span", 2),
            (actions, "column", 1),
            (filters, "row", 2),
        ):
            compact.add_setter(widget, prop, value)

        maximum_size = self._filters_clamp.get_maximum_size()
        for narrow, columns in ((self._filters_breakpoint, 3), (compact, 2)):
            narrow.add_setter(filters, "column", 0)
            narrow.add_setter(filters, "column-span", columns)
            narrow.add_setter(self._filters_clamp, "tightening-threshold", maximum_size)

        self._query_spacing = (
            self._query_clamp.get_margin_start()
            + self._query_clamp.get_margin_end()
            + 2 * header.get_column_spacing()
        )
        self._update_filters_breakpoint()

    def _update_filters_breakpoint(self, _widget: Gtk.Widget | None = None) -> None:
        container = self._search_header.get_parent()
        assert container is not None
        padding = container.get_style_context().get_padding()
        horizontal = Gtk.Orientation.HORIZONTAL
        _, contact_width, _, _ = self._contact_label.measure(horizontal, -1)
        _, actions_width, _, _ = self._search_actions.measure(horizontal, -1)
        width = Adw.length_unit_to_px(Adw.LengthUnit.SP, 450, self.get_settings())
        width += contact_width + actions_width
        width += self._query_spacing + padding.left + padding.right
        self._filters_breakpoint.set_condition(
            Adw.BreakpointCondition.new_length(
                Adw.BreakpointConditionLengthType.MAX_WIDTH, width, Adw.LengthUnit.PX
            )
        )

    def close_search_session(self) -> None:
        results = self._results_iterator
        self._results_iterator = None
        if results is not None:
            results.close()

    def set_popped_out(self, popped_out: bool) -> None:
        self._pop_out_button.set_visible(not popped_out)
        self._close_button.set_visible(not popped_out)
        self._update_filters_breakpoint()

    def _on_account_state(self, _event: Any) -> None:
        self._select_contact(*self._selected_contact, force=True)

    def _header_func(self, row: ResultRow, before: ResultRow | None) -> None:
        if (
            before is None
            or before.remote_jid != row.remote_jid
            or before.local_timestamp.date() != row.local_timestamp.date()
        ):
            row.set_header(
                RowHeader(
                    row.account,
                    row.remote_jid,
                    row.timestamp,
                    show_name=self._show_result_chat_name,
                )
            )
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
        self._show_result_chat_name = jid is None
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

        self._update_filters_breakpoint()
        self._search_filters.set_contact(contact)
        self._clear()

    def set_context(self, account: str | None, jid: JID | None) -> None:
        self._account = account
        self._jid = jid

    def start_search(
        self, query: str, account: str | None = None, jid: JID | None = None
    ) -> None:
        self.set_context(account, jid)
        self._select_contact(account, jid)

        self._search_entry.set_text(query)
        self._search(query)
