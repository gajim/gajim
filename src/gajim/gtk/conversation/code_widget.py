# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import logging

from gi.repository import Gtk
from gi.repository import GtkSource

from gajim.common import app
from gajim.common import ged
from gajim.common.helpers import idle_add_once
from gajim.common.i18n import _
from gajim.common.styling import PreBlock

from gajim.gtk.clipboard import GajimClipboard
from gajim.gtk.util.styling import get_source_view_style_scheme

log = logging.getLogger("gajim.gtk.conversation.code_widget")

LANG_MAP: dict[str | None, str | None] = {"python": "python3"}


class CodeWidget(Gtk.Box):
    def __init__(self, account: str) -> None:
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL, vexpand=True)

        self.add_css_class("code-widget")

        self._account = account

        header = Gtk.Box()
        header.set_spacing(6)
        header.add_css_class("code-widget-header")
        self._lang_label = Gtk.Label()
        header.append(self._lang_label)

        self._textview = CodeTextview()
        copy_button = Gtk.Button.new_from_icon_name("lucide-copy-symbolic")
        copy_button.set_tooltip_text(_("Copy code snippet"))
        copy_button.set_halign(Gtk.Align.END)
        copy_button.set_hexpand(True)
        copy_button.connect("clicked", self._on_copy, self._textview.get_buffer())
        header.append(copy_button)
        self.append(header)

        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self._scrolled.set_hexpand(True)
        self._scrolled.set_vexpand(True)
        self._scrolled.set_propagate_natural_width(True)
        self._scrolled.set_propagate_natural_height(True)
        self._scrolled.set_max_content_height(400)
        self._scrolled.set_child(self._textview)

        self.append(self._scrolled)

    @staticmethod
    def _on_copy(_button: Gtk.Button, buffer_: Gtk.TextBuffer) -> None:
        start, end = buffer_.get_bounds()
        GajimClipboard.get_default().set_text(buffer_.get_text(start, end, False))

    def add_content(self, block: PreBlock):
        code, lang = self._prepare_code(block.text)
        if lang is None:
            self._lang_label.set_text(_("Code snippet"))
        else:
            lang_name = self._textview.set_language(lang)
            self._lang_label.set_text(lang_name)

        self._textview.print_code(code)

    @staticmethod
    def _prepare_code(text: str) -> tuple[str, str | None]:
        text = text.strip()
        code_start = text.partition("\n")[0]
        lang = None
        if len(code_start) > 3:
            lang = code_start[3:]

        code = text.partition("\n")[2][:-4]
        return code, LANG_MAP.get(lang, lang)


class CodeTextview(GtkSource.View):
    def __init__(self) -> None:
        GtkSource.View.__init__(self)
        self.set_editable(False)
        self.set_cursor_visible(False)
        self.set_top_margin(2)
        self.set_bottom_margin(2)
        self.set_monospace(True)
        self.get_buffer().set_highlight_matching_brackets(False)

        self._source_manager = GtkSource.LanguageManager.get_default()

        buffer_ = self.get_buffer()
        buffer_ref = buffer_.weak_ref()

        def on_style_changed(*_args: object) -> None:
            buffer = buffer_ref()
            if not isinstance(buffer, GtkSource.Buffer):
                return

            style_scheme = get_source_view_style_scheme()
            if style_scheme is not None:
                buffer.set_style_scheme(style_scheme)

        dispatcher = app.ged
        dispatcher.register_event_handler("style-changed", ged.GUI1, on_style_changed)
        buffer_.weak_ref(
            dispatcher.remove_event_handler, "style-changed", ged.GUI1, on_style_changed
        )
        on_style_changed()

    def set_language(self, language_string: str) -> str:
        lang = self._source_manager.get_language(language_string)
        if lang is None:
            return _("Unknown language")

        log.debug("Code snippet lang: %s", lang.get_name())
        self.get_buffer().set_language(lang)
        return lang.get_name()

    def print_code(self, code: str) -> None:
        buffer_ = self.get_buffer()
        buffer_.insert(buffer_.get_start_iter(), code)

        if buffer_.get_line_count() == 1:
            # Add some space at the bottom so that scrollbar
            # does not overlap content, which makes text hard to select
            self.set_pixels_below_lines(10)

            # GTK can discard the resize requested during initial text layout.
            idle_add_once(self.queue_resize)
