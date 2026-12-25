# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any

import logging
import time

from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from nbxmpp.client import Client as NBXMPPClient
from nbxmpp.const import ConnectionType
from nbxmpp.const import StreamError
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID

from gajim.common import app
from gajim.common import ged
from gajim.common import modules
from gajim.common import passwords
from gajim.common.client_modules import ClientModules
from gajim.common.const import ClientState
from gajim.common.const import SimpleClientState
from gajim.common.const import StartupState
from gajim.common.dbus.system_dnd import DoNotDisturbListener
from gajim.common.events import AccountConnected
from gajim.common.events import AccountDisconnected
from gajim.common.events import DndChanged
from gajim.common.events import MessageNotSent
from gajim.common.events import Notification
from gajim.common.events import PasswordRequired
from gajim.common.events import PlainConnection
from gajim.common.events import SignedIn
from gajim.common.events import StanzaReceived
from gajim.common.events import StanzaSent
from gajim.common.file_transfer_manager import FileTransfer
from gajim.common.helpers import determine_proxy
from gajim.common.helpers import get_account_proxy
from gajim.common.helpers import get_custom_host
from gajim.common.helpers import get_resource
from gajim.common.helpers import Observable
from gajim.common.helpers import warn_about_plain_connection
from gajim.common.i18n import _
from gajim.common.idle import IdleMonitor
from gajim.common.idle import IdleMonitorManager
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.message import build_message_stanza
from gajim.common.modules.util import LogAdapter
from gajim.common.multiprocess.http import CancelledError
from gajim.common.structs import OutgoingMessage
from gajim.common.util.standards import get_rfc5646_lang
from gajim.common.util.status import get_idle_status_message
from gajim.common.util.text import to_one_line

from gajim.gtk.util.window import open_window

log = logging.getLogger("gajim.c.client")


IgnoredTlsErrorsT = set[Gio.TlsCertificateFlags] | None


class Client(Observable, ClientModules):
    def __init__(self, account: str) -> None:
        self._log = LogAdapter(log, {"account": account})
        Observable.__init__(self, self._log)
        ClientModules.__init__(self, account)

        self._account = account
        self.name = account

        address = app.settings.get_account_setting(self._account, "address")
        self._address = JID.from_string(address)

        self._startup_state = StartupState.START
        self._connect_machine_calls = 0
        self.addressing_supported = False

        self.roster_supported = True

        self._state = ClientState.DISCONNECTED
        self._status_sync_on_resume = False
        self._automatic_status_enabled = True

        self._status = "online"
        self._status_message = ""

        self._auto_status = "online"
        self._auto_status_message = ""
        self._idle_time_active = False

        self._host_meta_request: FileTransfer | None = None

        self._reconnect = True
        self._reconnect_timer_source = None
        self._destroy_client = False
        self._remove_account = False
        self._connectivity = Gio.NetworkConnectivity.FULL

        self._destroyed = False

        modules.register_modules(self)

        self._create_client(init=True)

        self._idle_handler_id = IdleMonitor.connect(
            "state-changed", self._idle_state_changed
        )
        self._screensaver_handler_id = app.app.connect(
            "notify::screensaver-active", self._screensaver_state_changed
        )

        monitor = Gio.NetworkMonitor.get_default()
        self._network_monitor_id = monitor.connect(
            "notify::connectivity", self._network_status_changed
        )

        app.ged.register_event_handler("dnd-changed", ged.CORE, self._on_dnd_changed)
        app.settings.connect_signal("auto_dnd", self._on_auto_dnd_changed)

    def _set_state(self, state: ClientState) -> None:
        self._log.info("State: %s", repr(state))
        self._state = state

    @property
    def state(self) -> ClientState:
        return self._state

    @property
    def account(self) -> str:
        return self._account

    @property
    def jid(self) -> JID:
        return self._address

    @property
    def status(self) -> str:
        status, _, _ = self.get_presence_state()
        return status

    @property
    def status_message(self) -> str:
        _, status_message, _ = self.get_presence_state()
        return status_message

    @property
    def user_status_message(self) -> str:
        return self._status_message

    @property
    def certificate(self):
        return self._client.peer_certificate[0]

    @property
    def features(self):
        return self._client.features

    @property
    def local_address(self) -> str | None:
        address = self._client.local_address
        if address is not None:
            return address.to_string().split(":")[0]
        return None

    def is_available(self) -> bool:
        return self._state.is_available

    def has_connectivity_problems(self) -> bool:
        return self._state.is_disconnected or self._state.is_reconnect_scheduled

    def is_destroyed(self) -> bool:
        return self._destroyed

    def set_remove_account(self, value: bool) -> None:
        # Used by the RemoveAccount Assistant to make the Client
        # not react to any stream errors that happen while the
        # account is removed by the server and the connection is killed
        self._remove_account = value

    def _create_client(self, init: bool = False) -> None:
        self._log.info("Create new nbxmpp client")

        if not init:
            self._client.destroy()
            self._destroy_client = False

        client = NBXMPPClient(log_context=self._account)
        client.set_lang(get_rfc5646_lang())
        client.set_domain(self._address.domain)
        client.set_username(self._address.localpart)
        client.set_resource(get_resource(self._account))
        client.set_supported_fallback_ns([Namespace.REPLY])
        client.set_user_agent(
            app.settings.get_account_setting(self._account, "user_agent_id"),
            "Gajim",
            app.settings.get_account_setting(self._account, "user_agent_device"),
        )

        client.subscribe("resume-failed", self._on_resume_failed)
        client.subscribe("resume-successful", self._on_resume_successful)
        client.subscribe("disconnected", self._on_disconnected)
        client.subscribe("connection-failed", self._on_connection_failed)
        client.subscribe("connected", self._on_connected)

        client.subscribe("stanza-sent", self._on_stanza_sent)
        client.subscribe("stanza-received", self._on_stanza_received)

        for handler in modules.get_handlers(self):
            client.register_handler(handler)

        self._client = client
        # legacy alias
        self.connection = client

    def _on_resume_failed(self, _client: NBXMPPClient, _signal_name: str) -> None:
        self._log.info("Resume failed")
        self.notify("resume-failed")

    def _on_resume_successful(self, _client: NBXMPPClient, _signal_name: str) -> None:
        self._set_state(ClientState.CONNECTED)
        self._set_client_available()

        if self._status_sync_on_resume:
            self._status_sync_on_resume = False
            self.update_presence()

        self.notify("state-changed", SimpleClientState.CONNECTED)
        self.notify("resume-successful")

    def _set_client_available(self) -> None:
        self._set_state(ClientState.AVAILABLE)
        app.ged.raise_event(AccountConnected(account=self._account))

        if not app.settings.get_account_setting(self._account, "autojoin_sync"):
            self.join_mucs()

    def _network_status_changed(
        self, monitor: Gio.NetworkMonitor, _network_available: bool
    ) -> None:

        connectivity = monitor.get_connectivity()
        if connectivity == Gio.NetworkConnectivity.FULL:
            return

        self._log.info("Network status changed, %r", connectivity)

        if self._state.is_connected or self._state.is_available:
            self._client.check_if_connected()

    def start_disconnect(
        self, gracefully: bool, reconnect: bool, destroy_client: bool = False
    ) -> None:

        self._reconnect = reconnect
        self._destroy_client = destroy_client

        if self._state.is_reconnect_scheduled:
            self._abort_reconnect()
            if reconnect:
                self.start_connect()
            return

        if self._state.is_disconnected:
            if destroy_client:
                self._create_client()
            if reconnect:
                self.start_connect()
            return

        if self._state.is_host_meta_request:
            if destroy_client:
                self._create_client()
            assert self._host_meta_request is not None
            self._host_meta_request.cancel()
            self._set_state(ClientState.DISCONNECTED)
            self.notify("state-changed", SimpleClientState.DISCONNECTED)
            app.ged.raise_event(AccountDisconnected(account=self._account))
            return

        if self._state.is_disconnecting:
            self._log.warning("Disconnect already in progress")
            return

        self._set_state(ClientState.DISCONNECTING)

        self._log.info("Starting to disconnect")

        # The nbxmpp client disconnect() call closes the output channel
        # Disconnect all handlers so we dont receive stanzas anymore which we cannot
        # ackknowledge. Also these stanzas could trigger sending out more stanzas.
        for handler in modules.get_handlers(self):
            self._client.unregister_handler(handler)

        self._client.cancel_tasks()

        modules.cancel_tasks(self)

        self._client.disconnect(immediate=not gracefully)

    def disconnect_immediate(self) -> None:
        self.start_disconnect(gracefully=False, reconnect=False, destroy_client=True)

    def _on_disconnected(self, _client: NBXMPPClient, _signal_name: str) -> None:
        self._log.info("Disconnect")
        self._set_state(ClientState.DISCONNECTED)

        domain, error, text = self._client.get_error()

        if self._remove_account:
            # Account was removed via RemoveAccount Assistant.
            self._reconnect = False

        elif domain == StreamError.BAD_CERTIFICATE:
            self._reconnect = False
            self._destroy_client = True

            cert, errors = self._client.peer_certificate
            assert errors is not None

            open_window(
                "SSLErrorDialog",
                account=self._account,
                client=self,
                cert=cert,
                ignored_errors=set(self._client.ignored_tls_errors),
                error=errors.pop(),
            )

        elif domain in (StreamError.STREAM, StreamError.BIND):
            if error == "conflict":
                # Reset resource
                app.settings.set_account_setting(
                    self._account, "resource", "gajim.$rand"
                )
            if error == "system-shutdown":
                account_label = app.settings.get_account_setting(
                    self._account, "account_label"
                )
                account_text = _("Account: %s") % account_label
                shutdown_text = text or _("The server was shut down.")

                app.ged.raise_event(
                    Notification(
                        context_id="",
                        account=self._account,
                        type="server-shutdown",
                        title=_("Server Shutdown"),
                        text=f"{shutdown_text}\n{account_text}",
                    )
                )

        elif domain == StreamError.SASL:
            self._reconnect = False
            self._destroy_client = True

            if error in ("not-authorized", "no-password"):

                def _on_password() -> None:
                    self.start_connect()

                app.ged.raise_event(
                    PasswordRequired(client=self, on_password=_on_password)
                )

            app.ged.raise_event(
                Notification(
                    context_id="",
                    account=self._account,
                    type="connection-failed",
                    title=_("Authentication failed"),
                    text=text or error or _("Unknown Error"),
                )
            )

        if self._reconnect:
            # Save resumeable information because in
            # _after_disconnect() we destroy the client object
            stream_is_resumeable = self._client.resumeable
            self._after_disconnect()
            self._schedule_reconnect()
            if not stream_is_resumeable:
                self.notify("state-changed", SimpleClientState.DISCONNECTED)
            self.notify("state-changed", SimpleClientState.RESUME_IN_PROGRESS)

        else:
            self._after_disconnect()
            self.notify("state-changed", SimpleClientState.DISCONNECTED)

        app.ged.raise_event(AccountDisconnected(account=self._account))

    def _after_disconnect(self) -> None:
        self._disable_reconnect_timer()

        self.get_module("Bytestream").remove_all_transfers()

        if self._destroy_client:
            self._create_client()

    def _on_connection_failed(self, _client: NBXMPPClient, _signal_name: str) -> None:
        self._log.info("Connection failed")
        if self._reconnect:
            self._schedule_reconnect()
        else:
            self._set_state(ClientState.DISCONNECTED)
            self.notify("state-changed", SimpleClientState.DISCONNECTED)
            app.ged.raise_event(AccountDisconnected(account=self._account))

    def _on_connected(self, _client: NBXMPPClient, _signal_name: str) -> None:
        self._set_state(ClientState.CONNECTED)
        self._update_startup_state()

    def _update_startup_state(self) -> None:
        if self._startup_state == StartupState.FINISHED:
            self._startup_state = StartupState.START

        self._log.info("Startup state: %r", self._startup_state)

        if self._startup_state == StartupState.START:
            self._startup_state = StartupState.SERVER_DISCO
            self.get_module("Discovery").discover_server_info(
                callback=self._update_startup_state
            )
            self.get_module("Discovery").discover_account_info()
            self.get_module("Discovery").discover_server_items()

        elif self._startup_state == StartupState.SERVER_DISCO:
            self._startup_state = StartupState.ROSTER
            self.get_module("Roster").request_roster(
                callback=self._update_startup_state
            )

        elif self._startup_state == StartupState.ROSTER:
            self._startup_state = StartupState.FINISHED

            self._status_sync_on_resume = False
            self._set_client_available()

            # We did not resume the stream, so we are not joined any MUCs
            self.update_presence(include_muc=False)

            self.get_module("Bookmarks").request_bookmarks()
            self.get_module("SoftwareVersion").set_enabled(True)
            self.get_module("LastActivity").set_enabled(True)
            self.get_module("EntityTime").set_enabled(True)
            self.get_module("Annotations").request_annotations()
            self.get_module("Blocking").get_blocking_list()
            self.get_module("VCard4").subscribe_to_node()

            if app.settings.get_account_setting(self._account, "publish_tune"):
                self.get_module("UserTune").set_enabled(True)

            self.notify("state-changed", SimpleClientState.CONNECTED)

            app.ged.raise_event(SignedIn(account=self._account, conn=self))
            modules.send_stored_publish(self._account)

            self._log.info("Startup finished")

    def _on_stanza_sent(
        self, _client: NBXMPPClient, _signal_name: str, stanza: Any
    ) -> None:

        app.ged.raise_event(StanzaSent(account=self._account, stanza=stanza))

    def _on_stanza_received(
        self, _client: NBXMPPClient, _signal_name: str, stanza: Any
    ) -> None:

        app.ged.raise_event(StanzaReceived(account=self._account, stanza=stanza))

    def is_own_jid(self, jid: JID | str) -> bool:
        return self._address.bare_match(jid)

    def get_own_contact(self) -> BareContact:
        contact = self.get_module("Contacts").get_contact(self._address)
        assert isinstance(contact, BareContact)
        return contact

    def get_bound_jid(self) -> JID:
        assert self._client is not None
        jid = self._client.get_bound_jid()
        assert jid is not None
        return jid

    def change_status_message(self, message: str) -> None:
        self._log.info("Change status message: %r", message)

        self._status_message = message
        app.settings.set_account_setting(self._account, "last_status_msg", message)

        if not self._state.is_available:
            self._log.warning(
                "Unable to change status message because client is not available"
            )
            return

        self.update_presence()

    def change_status(self, show: str, message: str | None = None) -> None:
        self._log.info("Change status: (%s, %r)", show, message)

        if show not in ("online", "offline", "away", "xa", "dnd"):
            raise ValueError(f"Invalid show value {show}")

        if message is None:
            # if no message is passed, use the current message
            message = self._status_message

        self._automatic_status_enabled = show == "online"
        self._status_message = message

        if show != "offline":
            self._status = show

            app.settings.set_account_setting(self._account, "last_status", show)
            app.settings.set_account_setting(
                self._account, "last_status_msg", to_one_line(message)
            )

        if self._state.is_disconnecting:
            self._log.warning("Can't change status while disconnect is in progress")
            return

        if self._state.is_disconnected:
            if show == "offline":
                return

            self.start_connect()
            return

        if self._state.is_connecting:
            if show == "offline":
                self.disconnect_immediate()
            return

        if self._state.is_reconnect_scheduled:
            if show == "offline":
                self._destroy_client = True
                self._abort_reconnect()
            else:
                self.start_connect()
            return

        # We are connected
        if show == "offline":
            self.get_module("UserTune").set_tune(None)
            self.get_module("UserLocation").set_location(None)
            presence = self.get_module("Presence").get_presence(
                typ="unavailable", status=message, caps=False
            )

            self.send_stanza(presence)
            self.start_disconnect(gracefully=True, reconnect=False, destroy_client=True)
            return

        self.update_presence()

    def update_presence(self, include_muc: bool = True) -> None:
        status, message, idle = self.get_presence_state()
        self.get_module("Presence").send_presence(
            show=status, status=message, idle_time=idle
        )

        if include_muc:
            self.get_module("MUC").update_presence()

    def send_stanza(self, stanza: Any) -> str:
        """
        Send a stanza untouched
        """
        return self._client.send_stanza(stanza)

    def send_message(self, message: OutgoingMessage) -> None:
        if not self._state.is_available:
            self._log.warning("Trying to send message while offline")
            return

        stanza = build_message_stanza(message, self._address)
        message.set_stanza(stanza)

        method = message.contact.settings.get("encryption")
        if not method:
            self._send_message(message)
            return

        if method in ("OMEMO", "OpenPGP"):
            try:
                self.get_module(method).encrypt_message(message)
            except Exception:
                self._log.exception("Error")
                text = message.get_text(with_fallback=False)
                if text is None:
                    return

                app.ged.raise_event(
                    MessageNotSent(
                        client=self,
                        jid=str(message.contact.jid),
                        message=text,
                        error=_("Encryption error"),
                        time=time.time(),
                    )
                )
                return

            self._send_message(message)
            return

        # TODO: Make extension point return encrypted message
        extension = "encrypt"
        if message.is_groupchat:
            extension = "gc_encrypt"
        app.plugin_manager.extension_point(
            extension + method, self, message, self._send_message
        )

    def _send_message(self, message: OutgoingMessage) -> None:
        self.send_stanza(message.get_stanza())
        self.get_module("Message").store_message(message)

    def start_connect(self, ignored_tls_errors: IgnoredTlsErrorsT = None) -> None:
        self._log.info("Connect")

        if self._state not in (
            ClientState.DISCONNECTED,
            ClientState.RECONNECT_SCHEDULED,
        ):
            # Do not try to reco while we are already trying
            return

        assert self._client is not None
        custom_host = get_custom_host(self._account)
        if custom_host is not None:
            self._client.set_custom_host(*custom_host)

        gssapi = app.settings.get_account_setting(self._account, "enable_gssapi")
        if gssapi:
            self._client.set_mechs({"GSSAPI"})

        anonymous = app.settings.get_account_setting(self._account, "anonymous_auth")
        if anonymous:
            self._client.set_mechs({"ANONYMOUS"})

        if app.settings.get_account_setting(self._account, "use_plain_connection"):
            self._client.set_connection_types([ConnectionType.PLAIN])

        proxy = get_account_proxy(self._account)
        if proxy is not None:
            self._client.set_proxy(proxy)

        password = passwords.get_password(self._account)
        self._client.set_password(password)

        self._client.set_accepted_certificates(app.cert_store.get_certificates())
        self._client.set_ignored_tls_errors(ignored_tls_errors)

        self._reconnect = True
        self._disable_reconnect_timer()

        if warn_about_plain_connection(self._account, self._client.connection_types):
            app.ged.raise_event(
                PlainConnection(
                    account=self._account,
                    connect=self._make_host_meta_request,
                    abort=self._abort_reconnect,
                )
            )
            return

        self._make_host_meta_request()

    def _make_host_meta_request(self) -> None:
        if self._host_meta_request is not None:
            self._host_meta_request.cancel()

        self._set_state(ClientState.HOST_META_REQUEST)
        self.notify("state-changed", SimpleClientState.CONNECTING)

        self._host_meta_request = app.ftm.http_request(
            "GET",
            f"https://{self._address.domain}/.well-known/host-meta",
            proxy=determine_proxy(self._account),
            timeout=3,
            callback=self._on_host_meta_response,
        )

    def _on_host_meta_response(self, obj: FileTransfer) -> None:
        self._host_meta_request = None
        if self._state != ClientState.HOST_META_REQUEST:
            self._log.warning("Invalid client state, host meta response not processed")
            return

        try:
            result = obj.get_result()
        except CancelledError:
            self._log.info("Host meta request was cancelled")
            return

        except Exception as error:
            self._log.warning("Error while requesting host-meta data: %s", error)

        else:
            self._log.info(
                "Received host meta data with length: %s", len(result.content)
            )
            self._client.set_host_meta_data(result.content)

        self._set_state(ClientState.CONNECTING)
        self._client.connect()

    def _schedule_reconnect(self) -> None:
        self._set_state(ClientState.RECONNECT_SCHEDULED)
        self._log.info("Reconnect in 3s")
        self._reconnect_timer_source = GLib.timeout_add_seconds(3, self.start_connect)

    def _abort_reconnect(self) -> None:
        self._set_state(ClientState.DISCONNECTED)
        self._disable_reconnect_timer()

        if self._destroy_client:
            self._create_client()

        self.notify("state-changed", SimpleClientState.DISCONNECTED)
        app.ged.raise_event(AccountDisconnected(account=self._account))

    def _disable_reconnect_timer(self) -> None:
        if self._reconnect_timer_source is not None:
            GLib.source_remove(self._reconnect_timer_source)
            self._reconnect_timer_source = None

    def _get_dnd_state(self) -> tuple[str, str] | None:
        if not DoNotDisturbListener().inhibited:
            return None

        return "dnd", ""

    def _get_idle_state(self) -> tuple[str, str] | None:
        idle_enabled = app.settings.get("autoaway") or app.settings.get("autoxa")
        if not idle_enabled:
            return None

        state = IdleMonitor.state.value
        if state not in ("away", "xa"):
            return None

        idle_status_message = get_idle_status_message(state, self._status_message)
        return state, idle_status_message

    def _determine_automatic_status(self) -> tuple[str, str, bool]:
        # Returns idle_status, idle_status_message, idle_time_active
        if dnd_state := self._get_dnd_state():
            return *dnd_state, False

        elif idle_state := self._get_idle_state():
            return *idle_state, True

        else:
            return "online", "", False

    def _on_dnd_changed(self, event: DndChanged) -> None:
        self._update_status()

    def _on_auto_dnd_changed(
        self,
        _value: bool,
        _setting: str,
        _account: str | None,
        _jid: JID | None,
    ) -> None:
        self._update_status()

    def _idle_state_changed(self, monitor: IdleMonitorManager) -> None:
        self._update_status()

    def _update_status(self) -> None:
        self._auto_status, self._auto_status_message, self._idle_time_active = (
            self._determine_automatic_status()
        )
        self._log.info(
            "Automatic status changed: (%s, %r, %s)",
            self._auto_status,
            self._auto_status_message,
            self._idle_time_active,
        )

        if not self._automatic_status_enabled:
            self._log.info("Automatic status disabled because of user override")
            return

        if self._state.is_available:
            self.update_presence()
        else:
            self._status_sync_on_resume = True

    def get_presence_state(self) -> tuple[str, str, bool]:
        if self._auto_status != "online" and self._automatic_status_enabled:
            return self._auto_status, self._auto_status_message, self._idle_time_active
        return self._status, self._status_message, False

    @staticmethod
    def _screensaver_state_changed(
        application: Gtk.Application, _param: GObject.ParamSpec
    ) -> None:
        active = application.get_property("screensaver-active")
        IdleMonitor.force_away(active)

    def join_mucs(self) -> None:
        """Only used when autojoin_sync is False"""
        self._log.info("Joining all MUCs in all workspaces")
        for workspace_id in app.settings.get_workspaces():
            for chat in app.settings.get_workspace_setting(workspace_id, "chats"):
                if chat["account"] != self._account:
                    continue
                if chat["type"] == "groupchat":
                    self.get_module("MUC").join(chat["jid"], auto_rejoin=True)

    def cleanup(self) -> None:
        self.disconnect_signals()
        self._destroyed = True

        IdleMonitor.disconnect(self._idle_handler_id)
        app.app.disconnect(self._screensaver_handler_id)

        monitor = Gio.NetworkMonitor.get_default()
        monitor.disconnect(self._network_monitor_id)

        app.ged.remove_event_handler("dnd-changed", ged.CORE, self._on_dnd_changed)
        app.settings.disconnect_signals(self)

        self._client.destroy()
        modules.unregister_modules(self)

    def quit(self, kill_core: bool) -> None:
        if kill_core and self._state in (
            ClientState.CONNECTING,
            ClientState.CONNECTED,
            ClientState.AVAILABLE,
        ):
            self.start_disconnect(gracefully=True, reconnect=False)
