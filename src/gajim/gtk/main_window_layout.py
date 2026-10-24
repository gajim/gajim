# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

import logging
import sys
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from enum import IntEnum

from gi.repository import Adw
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app
from gajim.common.i18n import _

from gajim.gtk.search_window import SearchWindow
from gajim.gtk.util.classes import SignalManager

if TYPE_CHECKING:
    from gajim.common.setting_values import IntSettings
    from gajim.common.storage.archive.models import Message

    from gajim.gtk.main import MainWindow
    from gajim.gtk.main_stack import MainStack
    from gajim.gtk.search.view import SearchView

log = logging.getLogger("gajim.gtk.main_window_layout")


@dataclass(frozen=True, eq=False)
class WidthSpec:
    minimum: int
    maximum: int

    def clamp(self, px: int) -> int:
        return min(max(px, self.minimum), self.maximum)


CHAT_LIST = WidthSpec(250, 400)
ROSTER = WidthSpec(250, 400)

HANDLE = 1
SIDEBAR = 50
CHAT_MIN = 360
CHAT_WITH_LIST_MIN = CHAT_MIN + HANDLE + CHAT_LIST.minimum
CHAT_WITH_ROSTER_MIN = CHAT_MIN + HANDLE + ROSTER.minimum
THREE_COLUMN_MIN = CHAT_WITH_LIST_MIN + HANDLE + ROSTER.minimum
FIT_WIDTHS = (CHAT_WITH_LIST_MIN, CHAT_WITH_ROSTER_MIN, THREE_COLUMN_MIN)

# At or below this width the chat list and the chat stack share one column.
DOUBLE_MIN = 800
SIDEBAR_COLLAPSE = 560


@dataclass(frozen=True)
class LayoutConstraints:
    narrow: bool = False
    sidebar_collapsed: bool = False
    fits_chat_with_list: bool = True
    fits_chat_with_roster: bool = True
    fits_three_columns: bool = True

    @classmethod
    def for_width(cls, width: int) -> LayoutConstraints:
        sidebar_collapsed = width <= SIDEBAR_COLLAPSE
        content_width = width if sidebar_collapsed else width - SIDEBAR
        return cls(
            narrow=width <= DOUBLE_MIN,
            sidebar_collapsed=sidebar_collapsed,
            fits_chat_with_list=content_width >= CHAT_WITH_LIST_MIN,
            fits_chat_with_roster=content_width >= CHAT_WITH_ROSTER_MIN,
            fits_three_columns=content_width >= THREE_COLUMN_MIN,
        )


class RosterMode(IntEnum):
    HIDDEN = 0
    BESIDE = 1
    COVER = 2


@dataclass(frozen=True)
class Intent:
    chat_list: bool = True
    roster_requested: bool = True
    docked_search: bool = False
    show_chat_list_in_narrow: bool = False
    allow_roster_cover: bool = False
    focus: bool = False


@dataclass(frozen=True)
class ChatStackContext:
    has_content: bool = False
    roster_available: bool = False


@dataclass(frozen=True)
class ResolvedLayout:
    chat_list: bool
    chat_stack: bool
    docked_search: bool
    roster_mode: RosterMode
    narrow: bool
    chat_banner: bool

    @property
    def chat_list_beside_stack(self) -> bool:
        return self.chat_list and self.chat_stack


def resolve_layout(
    intent: Intent, context: ChatStackContext, constraints: LayoutConstraints
) -> ResolvedLayout:
    narrow = constraints.narrow
    wants_chat_list = intent.chat_list and not intent.focus
    chat_stack = not narrow or intent.focus or not intent.show_chat_list_in_narrow
    chat_list = (
        not chat_stack
        if narrow
        else wants_chat_list and constraints.fits_chat_with_list
    )
    show_roster = (
        intent.roster_requested
        and context.roster_available
        and not intent.docked_search
    )
    roster_mode = RosterMode.HIDDEN

    if show_roster and chat_stack and not (narrow and wants_chat_list):
        roster_fits = (
            constraints.fits_three_columns
            if wants_chat_list
            else constraints.fits_chat_with_roster
        )
        if roster_fits:
            roster_mode = RosterMode.BESIDE
        elif narrow and intent.allow_roster_cover:
            roster_mode = RosterMode.COVER

    return ResolvedLayout(
        chat_list=chat_list,
        chat_stack=chat_stack,
        docked_search=intent.docked_search,
        roster_mode=roster_mode,
        narrow=narrow,
        chat_banner=not intent.focus,
    )


@dataclass
class Pane:
    widget: Gtk.Paned
    spec: WidthSpec
    side: Gtk.PackType
    setting: IntSettings
    observed: int = 0
    pending: bool = False
    _saved_width: int = field(init=False)

    def __post_init__(self) -> None:
        self._saved_width = self.spec.clamp(app.settings.get(self.setting))

    def size(self) -> int:
        position = self.widget.get_position()
        if self.side == Gtk.PackType.START:
            return position
        return self.widget.get_width() - position - HANDLE

    def save_width(self) -> None:
        if not self.pending and self.widget.get_width() > HANDLE:
            self._saved_width = self.spec.clamp(self.size())
        app.settings.set(self.setting, self._saved_width)

    def resize(self, size: int, other_min: int) -> None:
        available = self.widget.get_width() - HANDLE
        upper = min(self.spec.maximum, available - other_min)
        if upper < self.spec.minimum:
            return
        size = min(max(size, self.spec.minimum), upper)
        pos = size if self.side == Gtk.PackType.START else available - size
        if self.widget.get_position() != pos:
            self.widget.set_position(pos)

    def clamp(self, other_min: int) -> None:
        self.resize(self.size(), other_min)

    def restore_on_allocate(self, pspec: GObject.ParamSpec, other_min: int) -> bool:
        if not self.pending or pspec.name != "max-position":
            return False
        self.pending = False
        self.observed = self._saved_width
        self.resize(self._saved_width, other_min)
        return True


class MainWindowLayout(SignalManager):
    def __init__(
        self,
        window: MainWindow,
        split_view: Adw.OverlaySplitView,
        main_stack: MainStack,
        header_bar: Adw.HeaderBar,
        sidebar_button: Gtk.Button,
    ) -> None:
        SignalManager.__init__(self)
        self._window = window
        self._split_view = split_view
        self._main_stack = main_stack
        self._header_bar = header_bar
        self._sidebar_button = sidebar_button
        self._chat_page = main_stack.get_chat_page()
        self._chat_stack = self._chat_page.get_chat_stack()
        self._search_window: SearchWindow | None = None

        self._intent = Intent(
            roster_requested=not app.settings.get("hide_groupchat_occupants_list")
        )
        self._constraints = LayoutConstraints()
        self._chat_list_pane = Pane(
            self._chat_page,
            CHAT_LIST,
            Gtk.PackType.START,
            "chat_handle_position",
        )
        self._roster_pane = Pane(
            self._chat_stack.get_chat_control().roster_paned,
            ROSTER,
            Gtk.PackType.END,
            "groupchat_roster_width",
        )

        self._chat_list_action = Gio.SimpleAction.new_stateful(
            "chat-list-visible", None, GLib.Variant("b", True)
        )
        self._connect(
            self._chat_list_action, "change-state", self._on_chat_list_visible
        )
        window.add_action(self._chat_list_action)

        self._focus_action = Gio.SimpleAction.new_stateful(
            "focus-mode", None, GLib.Variant("b", False)
        )
        self._connect(self._focus_action, "notify::state", self._on_focus_mode_changed)
        window.add_action(self._focus_action)

        toggle_roster = Gio.SimpleAction.new("toggle-roster", None)
        self._connect(toggle_roster, "activate", self.toggle_roster)
        window.add_action(toggle_roster)

        if sys.platform not in ("win32", "darwin"):
            header_action = app.settings.create_action("show_header_bar")
            self._connect(header_action, "notify::state", self._update_header_bar)
            window.add_action(header_action)

        self._connect(main_stack, "notify::visible-child-name", self._update_navigation)
        self._connect(sidebar_button, "clicked", self._toggle_sidebar)

        self._connect(self._chat_page, "chat-selected", self.show_chat_stack)
        self._connect(self._chat_stack, "activity-page-shown", self.show_chat_stack)
        self._connect(self._chat_stack, "content-changed", self.commit)
        search_view = self._chat_stack.search_view
        self._connect(search_view, "hide-search", self.hide_search)
        self._connect(search_view, "pop-out", self._on_pop_out_search)
        self._connect(search_view, "message-activated", self._on_message_activated)

        for signal in ("notify::position", "notify::max-position"):
            self._connect(self._chat_page, signal, self._on_chat_list_paned)
            self._connect(self._roster_pane.widget, signal, self._on_roster_paned)

        self._resolved = resolve_layout(
            self._intent, self._chat_stack.get_layout_context(), self._constraints
        )
        self._apply()
        self._sync_actions()
        self._update_navigation()
        self._update_sidebar_button()
        self._connect(split_view, "notify::show-sidebar", self._update_sidebar_button)

        # Libadwaita picks the last matching breakpoint. The first one covers
        # startup and resizes at widths above all the narrower breakpoints.
        self._add_breakpoint("min-width: 0px", LayoutConstraints())
        fit_widths = {
            width - 1 for width in FIT_WIDTHS if width <= SIDEBAR_COLLAPSE
        } | {
            SIDEBAR + width - 1
            for width in FIT_WIDTHS
            if SIDEBAR + width > SIDEBAR_COLLAPSE
        }
        widths = {DOUBLE_MIN, SIDEBAR_COLLAPSE, *fit_widths}
        for px in sorted(widths, reverse=True):
            self._add_breakpoint(f"max-width: {px}px", LayoutConstraints.for_width(px))

    def _add_breakpoint(self, condition: str, constraints: LayoutConstraints) -> None:
        parsed = Adw.BreakpointCondition.parse(condition)
        assert parsed is not None
        adw_breakpoint = Adw.Breakpoint.new(parsed)
        self._connect(adw_breakpoint, "apply", self._on_breakpoint, constraints)
        self._window.add_breakpoint(adw_breakpoint)

    def show_page_list(self) -> None:
        self._focus_action.change_state(GLib.Variant("b", False))
        self._set_chat_list_visible(True)

    def _set_chat_list_visible(self, visible: bool) -> None:
        if self._resolved.narrow:
            self._set(show_chat_list_in_narrow=visible)
        else:
            self._set(chat_list=visible)

    def show_chat_stack(self, *_args: object) -> None:
        self._set(
            docked_search=False,
            show_chat_list_in_narrow=False,
            allow_roster_cover=False,
        )

    def toggle_roster(self, *_args: object) -> None:
        if self._resolved.roster_mode != RosterMode.HIDDEN:
            self._set(roster_requested=False, allow_roster_cover=False)
        else:
            beside_chat_list = (
                not self._constraints.narrow and self._constraints.fits_three_columns
            )
            self._set(
                roster_requested=True,
                chat_list=self._intent.chat_list
                and (beside_chat_list or self._intent.focus),
                docked_search=False,
                show_chat_list_in_narrow=False,
                allow_roster_cover=self._resolved.narrow,
            )
        app.settings.set(
            "hide_groupchat_occupants_list", not self._intent.roster_requested
        )

    def show_search(self) -> None:
        search_view = self._chat_stack.search_view
        if self._search_window is not None:
            self._search_window.present()
            search_view.set_focus()
            return
        contact = self._chat_stack.get_chat_control().get_contact()
        context = (None, None) if contact is None else (contact.account, contact.jid)
        search_view.set_context(*context)

        if not self._resolved.docked_search:
            search_view.select_chat_contact()
        self._show_docked_search()

    def search_history(self, query: str, account: str | None, jid: JID | None) -> None:
        search_view = self._chat_stack.search_view
        search_view.start_search(query, account, jid)

    def _show_docked_search(self) -> None:
        self._main_stack.show_chat_page()
        self._set(
            docked_search=True,
            show_chat_list_in_narrow=False,
            allow_roster_cover=False,
        )
        self._chat_stack.search_view.set_focus()

    def hide_search(self, *_args: object) -> bool:
        if not self._intent.docked_search:
            return False
        self._set(docked_search=False)
        return True

    def close_sidebar_or_search(self) -> bool:
        if self._split_view.get_collapsed() and self._split_view.get_show_sidebar():
            self._split_view.set_show_sidebar(False)
            return True
        return self.hide_search()

    def _on_focus_mode_changed(
        self, action: Gio.SimpleAction, _pspec: GObject.ParamSpec
    ) -> None:
        state = action.get_state()
        assert state is not None
        self._set(focus=state.get_boolean())

    def _update_navigation(self, *_args: object) -> None:
        collapsed = self._split_view.get_collapsed()
        page = self._main_stack.get_visible_child_name()
        show_sidebar = not self._intent.focus and (
            not collapsed or page not in ("chats", "account")
        )
        self._split_view.set_show_sidebar(show_sidebar)
        self._sidebar_button.set_visible(collapsed and not self._intent.focus)
        self._update_header_bar()

    def _update_header_bar(self, *_args: object) -> None:
        if sys.platform not in ("win32", "darwin"):
            self._header_bar.set_visible(
                self._split_view.get_collapsed() or app.settings.get("show_header_bar")
            )

    def _update_sidebar_button(self, *_args: object) -> None:
        if self._split_view.get_show_sidebar():
            icon_name = "lucide-panel-left-close-symbolic"
            tooltip = _("Hide Sidebar")
        else:
            icon_name = "lucide-panel-left-open-symbolic"
            tooltip = _("Show Sidebar")
        self._sidebar_button.set_icon_name(icon_name)
        self._sidebar_button.set_tooltip_text(tooltip)

    def _toggle_sidebar(self, _button: Gtk.Button) -> None:
        self._split_view.set_show_sidebar(not self._split_view.get_show_sidebar())

    def _on_chat_list_visible(
        self, _action: Gio.SimpleAction, value: GLib.Variant
    ) -> None:
        self._set_chat_list_visible(value.get_boolean())

    def _on_breakpoint(
        self, _breakpoint: Adw.Breakpoint, constraints: LayoutConstraints
    ) -> None:
        if constraints.narrow and not self._constraints.narrow:
            context = self._chat_stack.get_layout_context()
            self._intent = replace(
                self._intent,
                show_chat_list_in_narrow=not (
                    context.has_content or self._intent.docked_search
                ),
                allow_roster_cover=False,
            )
        self._constraints = constraints
        self._split_view.set_collapsed(constraints.sidebar_collapsed)
        self.commit()

    def _on_message_activated(
        self, _search_view: SearchView, account: str, message: Message
    ) -> None:
        if self._search_window is not None:
            self._window.present()
        self._window.scroll_to_message(account, message)

    def _on_pop_out_search(self, *_args: object) -> None:
        if self._search_window is None:
            search_view = self._chat_stack.undock_search()
            self._search_window = SearchWindow(search_view, self._on_search_docked)
            self.show_chat_stack()
        self.show_search()

    def _on_search_docked(self, show_docked_search: bool) -> None:
        self._search_window = None
        self._chat_stack.dock_search()
        if show_docked_search:
            self._window.present()
            self._show_docked_search()

    def _set(self, **changes: object) -> None:
        self._intent = replace(self._intent, **changes)
        self.commit()

    def commit(self, *_args: object) -> None:
        resolved = resolve_layout(
            self._intent, self._chat_stack.get_layout_context(), self._constraints
        )
        if resolved != self._resolved:
            self.save_widths()
            previous = self._resolved
            self._resolved = resolved
            self._apply(previous)
        self._sync_actions()
        self._update_navigation()

    def _apply(self, previous: ResolvedLayout | None = None) -> None:
        resolved = self._resolved
        if (
            previous is None
            or previous.chat_list_beside_stack != resolved.chat_list_beside_stack
        ):
            self._chat_list_pane.pending = resolved.chat_list_beside_stack
        if previous is None or previous.roster_mode != resolved.roster_mode:
            self._roster_pane.pending = resolved.roster_mode == RosterMode.BESIDE
        self._chat_stack.apply_layout(resolved)
        self._chat_page.set_columns(resolved.chat_list, resolved.chat_stack)
        log.debug("Layout: %s", resolved)

    def _sync_actions(self) -> None:
        self._chat_list_action.set_state(GLib.Variant("b", self._resolved.chat_list))

    def _chat_list_end_min(self) -> int:
        if self._resolved.roster_mode == RosterMode.BESIDE:
            return CHAT_WITH_ROSTER_MIN
        return CHAT_MIN

    def save_widths(self) -> None:
        if self._resolved.chat_list_beside_stack:
            self._chat_list_pane.save_width()
        if self._resolved.roster_mode == RosterMode.BESIDE:
            self._roster_pane.save_width()

    def _on_chat_list_paned(self, _paned: Gtk.Paned, pspec: GObject.ParamSpec) -> None:
        if not self._resolved.chat_list_beside_stack:
            return
        pane = self._chat_list_pane
        end_min = self._chat_list_end_min()
        if not pane.restore_on_allocate(pspec, end_min):
            pane.clamp(end_min)

    def _on_roster_paned(self, paned: Gtk.Paned, pspec: GObject.ParamSpec) -> None:
        if (
            paned.get_width() <= HANDLE
            or self._resolved.roster_mode != RosterMode.BESIDE
        ):
            return

        pane = self._roster_pane
        if pane.restore_on_allocate(pspec, CHAT_MIN):
            return
        size = pane.spec.clamp(pane.size())
        grow = size - pane.observed
        pane.observed = size
        chat = paned.get_width() - HANDLE - size
        chat_list_size = self._chat_list_pane.size()
        steal = min(grow, CHAT_MIN - chat, chat_list_size - CHAT_LIST.minimum)

        if self._resolved.chat_list_beside_stack and steal > 0:
            self._chat_list_pane.resize(
                chat_list_size - steal, self._chat_list_end_min()
            )
            return

        pane.clamp(CHAT_MIN)
