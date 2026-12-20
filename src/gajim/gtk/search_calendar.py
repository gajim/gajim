# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt

from gi.repository import Adw
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common import types

from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import check_finalize
from gajim.gtk.util.misc import convert_py_to_glib_datetime
from gajim.gtk.util.misc import get_ui_string


class SearchCalendar(Gtk.Calendar, SignalManager):
    __gtype_name__ = "SearchCalendar"

    def __init__(self) -> None:
        Gtk.Calendar.__init__(self)
        SignalManager.__init__(self)
        self.contact: types.ChatContactT | None = None
        self._first_day: dt.date | None = None
        self._last_day: dt.date | None = None
        self._selected_date: dt.date | None = None
        self._connect(self, "day-selected", self._on_day_selected)
        for signal in ("notify::month", "notify::year"):
            self._connect(self, signal, self._update_marks)

    def run_destroy(self) -> None:
        self._disconnect_all()

    def prepare(self) -> bool:
        contact = self.contact
        if contact is None:
            return False

        archive = app.storage.archive
        first = archive.get_first_message_ts(contact.account, contact.jid)
        last = archive.get_last_message_ts(contact.account, contact.jid)
        self._first_day = first.astimezone().date() if first else None
        self._last_day = last.astimezone().date() if last else None
        if self._last_day is not None:
            self._select_date(self._last_day)
        self._update_marks(self)
        return first is not None and last is not None

    def jump_to_boundary(self, *, first: bool) -> None:
        day = self._first_day if first else self._last_day
        if day is not None:
            self._select_date(day)

    def step(self, *, forward: bool) -> None:
        day = dt.date(*self.get_date().get_ymd())
        boundary = self._last_day if forward else self._first_day
        if boundary is None:
            return

        delta = dt.timedelta(days=1 if forward else -1)
        month = None
        days: set[int] = set()
        while day < boundary if forward else day > boundary:
            day += delta
            if month != (day.year, day.month):
                month = (day.year, day.month)
                days = self._get_history_days(*month)
            if day.day in days:
                self._select_date(day)
                return

    def _get_history_days(self, year: int, month: int) -> set[int]:
        contact = self.contact
        if contact is None:
            return set()
        return set(
            app.storage.archive.get_days_containing_messages(
                contact.account, contact.jid, year, month
            )
        )

    def _update_marks(
        self, _calendar: Gtk.Calendar, _param: GObject.ParamSpec | None = None
    ) -> None:
        self.clear_marks()
        year, month, day = self.get_date().get_ymd()
        if self._selected_date != dt.date(year, month, day):
            self._selected_date = None
            self.remove_css_class("date-selected")
        for history_day in self._get_history_days(year, month):
            self.mark_day(history_day)

    def _on_day_selected(self, _calendar: Gtk.Calendar) -> None:
        self._selected_date = dt.date(*self.get_date().get_ymd())
        self.add_css_class("date-selected")

    def _select_date(self, day: dt.date) -> None:
        if day == dt.date(*self.get_date().get_ymd()):
            self.emit("day-selected")
        else:
            self.select_day(convert_py_to_glib_datetime(day))


@Gtk.Template(string=get_ui_string("search_calendar_dialog.ui"))
class SearchCalendarDialog(Adw.Dialog, SignalManager):
    __gtype_name__ = "SearchCalendarDialog"

    _toolbar: Adw.ToolbarView = Gtk.Template.Child()

    def __init__(self) -> None:
        Adw.Dialog.__init__(self)
        SignalManager.__init__(self)
        self._presented = False
        self._connect(self, "closed", self._on_closed)

    def run_destroy(self) -> None:
        self.dismiss()
        self._disconnect_all()
        app.check_finalize(self)
        # The toolbar is outside the dialog's widget tree when it is closed.
        check_finalize(self._toolbar)

    def set_content(self, content: Gtk.Widget | None) -> None:
        self._toolbar.set_content(content)

    def present_for(self, anchor: Gtk.Widget) -> None:
        self.present(anchor)
        self._presented = True

    def dismiss(self) -> None:
        if self._presented and self.close():
            self._presented = False

    def _on_closed(self, _dialog: Adw.Dialog) -> None:
        self._presented = False


@Gtk.Template(string=get_ui_string("search_calendar_popover.ui"))
class SearchCalendarPopover(Gtk.Popover, SignalManager):
    __gtype_name__ = "SearchCalendarPopover"
    __gsignals__ = {
        "history-date-selected": (
            GObject.SignalFlags.RUN_LAST,
            None,
            (GObject.TYPE_PYOBJECT,),
        ),
    }

    _history_content: Gtk.Box = Gtk.Template.Child()
    _calendar: SearchCalendar = Gtk.Template.Child()
    _first_day_button: Gtk.Button = Gtk.Template.Child()
    _previous_day_button: Gtk.Button = Gtk.Template.Child()
    _next_day_button: Gtk.Button = Gtk.Template.Child()
    _last_day_button: Gtk.Button = Gtk.Template.Child()

    def __init__(self) -> None:
        Gtk.Popover.__init__(self)
        SignalManager.__init__(self)
        self._dialog = SearchCalendarDialog()
        self._narrow = False

        self._connect(self, "show", self._on_show)
        self._day_selected_handler_id = self._connect(
            self._calendar, "day-selected", self._on_day_selected
        )
        self._connect(self._first_day_button, "clicked", self._on_boundary_clicked)
        self._connect(self._last_day_button, "clicked", self._on_boundary_clicked)
        self._connect(self._previous_day_button, "clicked", self._on_step_clicked)
        self._connect(self._next_day_button, "clicked", self._on_step_clicked)

    def run_destroy(self) -> None:
        self._disconnect_all()
        self._calendar.run_destroy()
        check_finalize(self)
        self._dialog.run_destroy()

    def set_contact(self, contact: types.ChatContactT | None) -> None:
        self._dismiss()
        self._calendar.contact = contact

    def set_narrow(self, narrow: bool) -> None:
        self._dismiss()
        self._narrow = narrow
        if narrow:
            self.set_child(None)
            self._dialog.set_content(self._history_content)
        else:
            self._dialog.set_content(None)
            self.set_child(self._history_content)

    def prepare_dialog(self) -> SearchCalendarDialog | None:
        if not self._narrow or self._calendar.contact is None:
            return None

        self._prepare()
        self._dialog.set_focus(self._calendar)
        return self._dialog

    def _dismiss(self) -> None:
        self.popdown()
        self._dialog.dismiss()

    def _prepare(self) -> None:
        # Keep the conversation at its current position while setting the date.
        with self._calendar.handler_block(self._day_selected_handler_id):
            available = self._calendar.prepare()
        for button in (
            self._first_day_button,
            self._previous_day_button,
            self._next_day_button,
            self._last_day_button,
        ):
            button.set_sensitive(available)

    def _on_show(self, _popover: Gtk.Popover) -> None:
        self._prepare()

    def _on_day_selected(self, calendar: SearchCalendar) -> None:
        if calendar.contact is not None:
            self.emit("history-date-selected", dt.date(*calendar.get_date().get_ymd()))

    def _on_boundary_clicked(self, button: Gtk.Button) -> None:
        button.grab_focus()
        self._calendar.jump_to_boundary(first=button is self._first_day_button)

    def _on_step_clicked(self, button: Gtk.Button) -> None:
        button.grab_focus()
        self._calendar.step(forward=button is self._next_day_button)
