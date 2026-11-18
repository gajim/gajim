# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import sys
from enum import Enum
from pathlib import Path

from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from gi.repository import Pango
from nbxmpp.modules.dataforms import SimpleDataForm
from nbxmpp.protocol import InvalidJid
from nbxmpp.protocol import JID
from nbxmpp.protocol import validate_resourcepart

from gajim.common import app
from gajim.common import types
from gajim.common.const import AvatarSize
from gajim.common.const import SimpleClientState
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact

from gajim.gtk.dataform import DataFormWidget
from gajim.gtk.file_transfer_selector import FileTransferSelector
from gajim.gtk.groupchat_inviter import GroupChatInviter
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import container_remove_all


class FunctionMode(Enum):
    INVITE = "invite"
    SEND_FILE = "send-file"
    CHANGE_NICKNAME = "change-nickname"
    KICK = "kick"
    BAN = "ban"
    PASSWORD_REQUEST = "password-request"  # noqa: S105
    CAPTCHA_REQUEST = "captcha-request"
    CAPTCHA_ERROR = "captcha-error"
    JOIN_FAILED = "join-failed"
    CREATION_FAILED = "creation-failed"
    CONFIG_FAILED = "config-failed"


MUC_ERROR_CONDITION_TEXT = {
    "registration-required": _(
        "This group chat is members-only, but you are not on the members list. "
        "An authorized person needs to invite you."
    )
}


class ChatFunctionPage(Gtk.Box, SignalManager):
    __gtype_name__ = "ChatFunctionPage"

    __gsignals__ = {
        "finish": (GObject.SignalFlags.RUN_LAST, None, (bool,)),
        "message": (GObject.SignalFlags.RUN_LAST, None, (str,)),
    }

    def __init__(self) -> None:
        Gtk.Box.__init__(
            self,
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        SignalManager.__init__(self)

        self.add_css_class("p-18")

        self._client: types.Client | None = None
        self._contact: types.ChatContactT | None = None
        self._mode: FunctionMode | None = None
        self._data: str | None = None
        self._ready_state = True

        self._widget: Gtk.Widget | None = None

        context_grid = Gtk.Grid(column_spacing=12)
        context_grid.add_css_class("card")
        context_grid.add_css_class("p-12")
        context_grid.add_css_class("mb-18")
        self.append(context_grid)

        self._avatar = Gtk.Image(pixel_size=AvatarSize.ROSTER)
        context_grid.attach(self._avatar, 0, 0, 1, 2)

        self._heading = Gtk.Label(
            max_width_chars=30,
            ellipsize=Pango.EllipsizeMode.END,
            halign=Gtk.Align.START,
        )
        self._heading.add_css_class("title-3")
        context_grid.attach(self._heading, 1, 0, 1, 1)

        self._subheading = Gtk.Label(
            max_width_chars=40,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD,
            halign=Gtk.Align.START,
        )
        self._subheading.add_css_class("dimmed")
        context_grid.attach(self._subheading, 1, 1, 1, 1)

        self._content_box = Gtk.Box(halign=Gtk.Align.CENTER)
        self._content_box.add_css_class("pb-12")
        self.append(self._content_box)

        cancel_button = Gtk.Button(label=_("Cancel"))
        self._connect(cancel_button, "clicked", self._on_cancel_clicked)

        self._forget_button = Gtk.Button(label=_("Forget Group Chat"))
        self._forget_button.set_visible(False)
        self._forget_button.add_css_class("destructive-action")
        self._connect(self._forget_button, "clicked", self._on_forget_clicked)

        self._confirm_button = Gtk.Button()
        self._connect(self._confirm_button, "clicked", self._on_confirm_clicked)

        button_box = Gtk.Box(spacing=18, halign=Gtk.Align.CENTER)
        button_box.append(cancel_button)
        button_box.append(self._forget_button)
        button_box.append(self._confirm_button)

        self.append(button_box)

        paste_trigger = "<Meta>v" if sys.platform == "darwin" else "<Primary>v"
        shortcut_controller = Gtk.ShortcutController()
        shortcut_controller.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string(paste_trigger),
                Gtk.CallbackAction.new(self._on_paste_shortcut),
            )
        )
        self.add_controller(shortcut_controller)

    def do_unroot(self) -> None:
        self._reset()
        self._disconnect_all()
        Gtk.Box.do_unroot(self)
        app.check_finalize(self)

    def reset(self) -> None:
        self._reset()

    @staticmethod
    def _on_paste_shortcut(widget: Gtk.Widget, _args: GLib.Variant | None) -> bool:
        # Static, so the shortcut holds no reference to the page. When the
        # page opens, the focus is on its confirm button, so the shortcut is
        # on the page rather than on the FileTransferSelector.
        assert isinstance(widget, ChatFunctionPage)
        if widget._mode != FunctionMode.SEND_FILE:
            return False

        if not isinstance(widget._widget, FileTransferSelector):
            return False

        return widget._widget.paste_clipboard()

    def process_escape(self) -> None:
        close_control = self._mode in (
            FunctionMode.CREATION_FAILED,
            FunctionMode.CONFIG_FAILED,
            FunctionMode.CAPTCHA_ERROR,
        )
        self.emit("finish", close_control)

    def _reset(self) -> None:
        if self._client is not None:
            self._client.disconnect_all_from_obj(self)

        if self._widget is not None:
            self._disconnect_object(self._widget)
        container_remove_all(self._content_box)

        self._widget = None

        self._confirm_button.remove_css_class("destructive-action")
        self._confirm_button.remove_css_class("suggested-action")
        self._confirm_button.set_sensitive(False)
        self._forget_button.set_sensitive(True)
        self._forget_button.set_visible(False)

        self._ready_state = True

    def set_mode(
        self,
        contact: types.ChatContactT,
        mode: FunctionMode,
        data: str | None = None,
        files: list[str] | None = None,
    ) -> None:
        self._reset()

        self._contact = contact
        self._client = app.get_client(contact.account)
        self._client.connect("state-changed", self._on_client_state_changed)

        self._mode = mode
        self._data = data

        self._avatar.set_from_paintable(
            contact.get_avatar(AvatarSize.ROSTER, self.get_scale_factor())
        )

        if isinstance(contact, BareContact) and contact.is_self:
            self._heading.set_text(_("Note to myself"))
        else:
            self._heading.set_text(self._contact.name)

        self._subheading.set_text(str(self._contact.jid))

        if mode == FunctionMode.INVITE:
            self._confirm_button.set_label(_("Invite"))
            self._confirm_button.add_css_class("suggested-action")
            self._widget = GroupChatInviter(str(contact.jid))
            self._widget.set_size_request(-1, 500)
            self._connect(self._widget, "listbox-changed", self._on_ready)
            self._widget.load_contacts()
            self._widget.grab_focus()

        elif mode == FunctionMode.SEND_FILE:
            self._confirm_button.set_label(_("Send Files"))
            self._confirm_button.add_css_class("suggested-action")
            self._widget = FileTransferSelector(self._contact, data)
            self._connect(self._widget, "changed", self._on_ready)
            if files is not None:
                self._widget.add_files(files)
            else:
                # Focus the page, so pasting works right away
                self._widget.grab_focus()

        elif mode == FunctionMode.CHANGE_NICKNAME:
            self._confirm_button.set_label(_("Change"))
            self._confirm_button.add_css_class("suggested-action")
            self._widget = InputWidget(self._contact, mode)
            self._connect(self._widget, "changed", self._on_ready)

        elif mode == FunctionMode.KICK:
            self._confirm_button.set_label(_("Kick"))
            self._confirm_button.set_sensitive(True)
            self._confirm_button.add_css_class("destructive-action")
            self._widget = InputWidget(self._contact, mode, data)

        elif mode == FunctionMode.BAN:
            self._confirm_button.set_label(_("Ban"))
            self._confirm_button.set_sensitive(True)
            self._confirm_button.add_css_class("destructive-action")
            self._widget = InputWidget(self._contact, mode, data)

        elif mode == FunctionMode.PASSWORD_REQUEST:
            self._confirm_button.set_label(_("Join"))
            self._confirm_button.add_css_class("suggested-action")
            self._widget = InputWidget(self._contact, mode)
            self._connect(self._widget, "changed", self._on_ready)

        elif mode == FunctionMode.CAPTCHA_REQUEST:
            self._confirm_button.set_label(_("Join"))
            self._confirm_button.add_css_class("suggested-action")
            muc_data = self._client.get_module("MUC").get_muc_data(self._contact.jid)
            assert muc_data is not None
            form = muc_data.captcha_form
            assert form is not None
            options = {"no-scrolling": True, "entry-activates-default": True}
            self._widget = DataFormWidget(form, options=options)
            self._widget.set_valign(Gtk.Align.START)
            self._connect(self._widget, "is-valid", self._on_ready)

        elif mode == FunctionMode.CAPTCHA_ERROR:
            self._confirm_button.set_label(_("Try Again"))
            self._confirm_button.set_sensitive(True)
            self._confirm_button.add_css_class("suggested-action")
            self._widget = ErrorWidget(error_text=data)

        elif mode in (
            FunctionMode.JOIN_FAILED,
            FunctionMode.CREATION_FAILED,
            FunctionMode.CONFIG_FAILED,
        ):
            self._confirm_button.set_label(_("Try Again"))
            self._confirm_button.set_sensitive(True)
            self._confirm_button.add_css_class("suggested-action")
            if mode == FunctionMode.JOIN_FAILED:
                is_bookmark = self._client.get_module("Bookmarks").is_bookmark(
                    self._contact.jid
                )
                self._forget_button.set_visible(is_bookmark)

            self._widget = ErrorWidget(
                mode=mode,
                error_text=data,
            )

        app.window.set_default_widget(self._confirm_button)

        assert self._widget is not None
        self._content_box.append(self._widget)
        if isinstance(self._widget, InputWidget):
            self._widget.focus()
        elif isinstance(self._widget, DataFormWidget):
            self._widget.focus_first_entry()
        elif mode == FunctionMode.SEND_FILE:
            self._confirm_button.grab_focus()

    def _on_client_state_changed(
        self, _client: types.Client, _signal_name: str, _state: SimpleClientState
    ) -> None:
        self._update_button_state()

    def _on_ready(self, _widget: Gtk.Widget, state: bool) -> None:
        self._ready_state = state
        self._update_button_state()

    def _update_button_state(self) -> None:
        assert self._contact is not None
        if app.account_is_connected(self._contact.account):
            self._confirm_button.set_sensitive(self._ready_state)
            self._forget_button.set_sensitive(True)
            return

        self._confirm_button.set_sensitive(False)
        self._forget_button.set_sensitive(False)

    def _on_confirm_clicked(self, _button: Gtk.Button) -> None:
        assert self._client is not None
        assert self._contact is not None

        if self._mode == FunctionMode.INVITE:
            assert isinstance(self._widget, GroupChatInviter)
            invitees = self._widget.get_invitees()
            for jid in invitees:
                self._invite(JID.from_string(jid))

        elif self._mode == FunctionMode.SEND_FILE:
            assert isinstance(self._widget, FileTransferSelector)
            if self._widget.transfer_resource_required():
                return

            self._send_files(self._widget.get_catalog())

        elif self._mode == FunctionMode.CHANGE_NICKNAME:
            assert isinstance(self._widget, InputWidget)
            nickname = self._widget.get_text()
            self._client.get_module("MUC").change_nick(self._contact.jid, nickname)

        elif self._mode == FunctionMode.KICK:
            assert isinstance(self._widget, InputWidget)
            reason = self._widget.get_text()
            self._client.get_module("MUC").set_role(
                self._contact.jid, self._data, "none", reason
            )

        elif self._mode == FunctionMode.BAN:
            assert isinstance(self._widget, InputWidget)
            reason = self._widget.get_text()
            self._client.get_module("MUC").set_affiliation(
                self._contact.jid,
                {self._data: {"affiliation": "outcast", "reason": reason}},
            )

        elif self._mode == FunctionMode.PASSWORD_REQUEST:
            assert isinstance(self._widget, InputWidget)
            password = self._widget.get_text()
            self._client.get_module("MUC").set_password(self._contact.jid, password)
            self._client.get_module("MUC").join(self._contact.jid)

        elif self._mode == FunctionMode.CAPTCHA_REQUEST:
            assert isinstance(self._widget, DataFormWidget)
            form_node = self._widget.get_submit_form()
            assert isinstance(form_node, SimpleDataForm)
            self._client.get_module("MUC").send_captcha(self._contact.jid, form_node)

        elif self._mode in (FunctionMode.JOIN_FAILED, FunctionMode.CAPTCHA_ERROR):
            self._client.get_module("MUC").join(self._contact.jid)

        self.emit("finish", False)

    def _on_cancel_clicked(self, _button: Gtk.Button) -> None:
        assert self._client is not None
        assert self._contact is not None

        connected = app.account_is_connected(self._contact.account)
        close_control = False

        if self._mode == FunctionMode.CAPTCHA_REQUEST:
            if connected:
                self._client.get_module("MUC").cancel_captcha(self._contact.jid)
            close_control = True

        elif self._mode == FunctionMode.PASSWORD_REQUEST:
            if connected:
                self._client.get_module("MUC").cancel_password_request(
                    self._contact.jid
                )
            close_control = True

        elif self._mode in (
            FunctionMode.CREATION_FAILED,
            FunctionMode.CONFIG_FAILED,
            FunctionMode.CAPTCHA_ERROR,
        ):
            close_control = True

        self.emit("finish", close_control)

    def _on_forget_clicked(self, _button: Gtk.Button) -> None:
        assert self._client is not None
        assert self._contact is not None
        self._client.get_module("Bookmarks").remove(self._contact.jid)
        self.emit("finish", True)

    def _invite(self, invited_jid: JID) -> None:
        assert self._contact is not None
        client = app.get_client(self._contact.account)
        client.get_module("MUC").invite(self._contact.jid, invited_jid)
        invited_contact = client.get_module("Contacts").get_contact(invited_jid)
        assert isinstance(invited_contact, BareContact)
        self.emit(
            "message",
            _("%s has been invited to this group chat") % invited_contact.name,
        )

    def _send_files(self, catalog: list[tuple[Path, str, JID]]) -> None:
        assert self._contact is not None
        client = app.get_client(self._contact.account)

        stack = app.window.get_chat_stack()
        if not stack.check_send_preconditons():
            return

        # catalog: list[(file Path, transfer method, recipient JID)]
        for path, method, _jid in catalog:
            if method == "httpupload":
                client.get_module("HTTPUpload").send_file(self._contact, path)
                continue

            # Send using Jingle
            # app.interface.instances["file_transfers"].send_file(
            #     self._contact.account, self._contact, jid, str(path)
            # )


class InputWidget(Gtk.Box, SignalManager):
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_LAST, None, (bool,)),
    }

    def __init__(
        self, contact: types.ChatContactT, mode: FunctionMode, data: str | None = None
    ) -> None:
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL, spacing=12)
        SignalManager.__init__(self)

        self._contact = contact
        self._mode = mode

        heading_label = Gtk.Label()
        heading_label.add_css_class("title-3")
        self.append(heading_label)

        sub_label = Gtk.Label(
            max_width_chars=30, wrap=True, wrap_mode=Pango.WrapMode.WORD
        )
        sub_label.add_css_class("dimmed")
        self.append(sub_label)

        self._entry = Gtk.Entry()
        self._entry.set_activates_default(True)
        self._entry.set_size_request(300, -1)
        self._connect(self._entry, "changed", self._on_entry_changed)
        self.append(self._entry)

        if mode == FunctionMode.CHANGE_NICKNAME:
            heading_label.set_text(_("Change Nickname"))
            sub_label.set_text(_("Enter your new nickname"))
            assert isinstance(self._contact, GroupchatContact)
            self._entry.set_text(self._contact.nickname or "")

        elif mode == FunctionMode.KICK:
            heading_label.set_text(_("Kick %s") % data)
            sub_label.set_text(
                _(
                    "This participant will be removed from the chat, but they can join again later. You can specify a reason (optional)."
                )
            )

        elif mode == FunctionMode.BAN:
            heading_label.set_text(_("Ban %s") % data)
            sub_label.set_text(
                _(
                    "This participant will be removed and will be prevented from joining the chat again. You can specify a reason (optional)."
                )
            )

        elif mode == FunctionMode.PASSWORD_REQUEST:
            heading_label.set_text(_("Password Required"))
            sub_label.set_text(_("Enter a password to join this chat"))
            self._entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            self._entry.set_visibility(False)

    def do_unroot(self) -> None:
        self._disconnect_all()
        Gtk.Box.do_unroot(self)
        app.check_finalize(self)

    def _on_entry_changed(self, entry: Gtk.Entry) -> None:
        text = entry.get_text()

        if self._mode == FunctionMode.CHANGE_NICKNAME:
            assert isinstance(self._contact, GroupchatContact)
            if not text or text == self._contact.nickname:
                self.emit("changed", False)
                return
            try:
                validate_resourcepart(text)
            except InvalidJid:
                self.emit("changed", False)
                return

        self.emit("changed", bool(text))

    def focus(self) -> None:
        self._entry.grab_focus()

    def get_text(self) -> str:
        return self._entry.get_text()


class ErrorWidget(Gtk.Box):
    def __init__(
        self,
        mode: FunctionMode | None = None,
        error_text: str | None = None,
    ) -> None:
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL, spacing=12)

        image = Gtk.Image.new_from_icon_name("lucide-circle-x-symbolic")
        image.set_pixel_size(32)
        image.add_css_class("error")
        self.append(image)

        heading_text = _("An Error Occurred")
        if mode == FunctionMode.JOIN_FAILED:
            heading_text = _("Failed to Join Group Chat")
        elif mode == FunctionMode.CREATION_FAILED:
            heading_text = _("Failed to Create Group Chat")
        elif mode == FunctionMode.CONFIG_FAILED:
            heading_text = _("Failed to Configure Group Chat")

        heading = Gtk.Label(label=heading_text)
        heading.add_css_class("title-4")
        self.append(heading)

        if error_text is not None:
            error_text = MUC_ERROR_CONDITION_TEXT.get(error_text, error_text)
            error_label = Gtk.Label(
                max_width_chars=50,
                wrap=True,
                wrap_mode=Pango.WrapMode.WORD,
                label=error_text,
            )
            self.append(error_label)
