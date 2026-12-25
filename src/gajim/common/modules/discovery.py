# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

# XEP-0030: Service Discovery

from __future__ import annotations

from typing import Any

from collections.abc import Callable
from collections.abc import Generator

import nbxmpp
from nbxmpp.errors import is_error
from nbxmpp.errors import StanzaError
from nbxmpp.modules.muc.util import MucInfoResult
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Iq
from nbxmpp.protocol import JID
from nbxmpp.structs import DiscoIdentity
from nbxmpp.structs import DiscoInfo
from nbxmpp.structs import IqProperties
from nbxmpp.structs import StanzaHandler
from nbxmpp.task import Task

from gajim.common import app
from gajim.common import types
from gajim.common.events import MucDiscoUpdate
from gajim.common.events import ServerDiscoReceived
from gajim.common.modules.base import BaseModule
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.util import as_task
from gajim.common.util.muc import get_muc_name_from_disco


class Discovery(BaseModule):
    _nbxmpp_extends = "Discovery"
    _nbxmpp_methods = [
        "disco_info",
        "disco_items",
    ]

    def __init__(self, con: types.Client) -> None:
        BaseModule.__init__(self, con)

        self.handlers = [
            StanzaHandler(
                name="iq",
                callback=self._answer_disco_info,
                typ="get",
                ns=Namespace.DISCO_INFO,
            ),
            StanzaHandler(
                name="iq",
                callback=self._answer_disco_items,
                typ="get",
                ns=Namespace.DISCO_ITEMS,
            ),
        ]

        self._account_info: DiscoInfo | None = None
        self._server_info: DiscoInfo | None = None
        self._available_transports: dict[JID, DiscoIdentity] = {}

    @property
    def account_info(self) -> DiscoInfo | None:
        return self._account_info

    @property
    def server_info(self) -> DiscoInfo | None:
        return self._server_info

    def discover_server_items(self) -> None:
        self.disco_items(self._con.jid.domain, callback=self._server_items_received)

    def _server_items_received(self, task: Task) -> None:
        try:
            result = task.finish()
        except StanzaError as error:
            self._log.warning("Server disco failed")
            self._log.error(error)
            return

        self._log.info("Server items received")
        self._log.debug(result)
        for item in result.items:
            if item.node is not None:
                # Only disco components
                continue
            self.disco_info(item.jid, callback=self._server_items_info_received)

    def _server_items_info_received(self, task: Task) -> None:
        try:
            result = task.finish()
        except StanzaError as error:
            self._log.warning("Server item disco info failed")
            self._log.warning(error)
            return

        self._log.info("Server item info received: %s", result.jid)
        self._parse_transports(result)
        try:
            self._con.get_module("MUC").pass_disco(result)
            self._con.get_module("HTTPUpload").pass_disco(result)
            self._con.get_module("Bytestream").pass_disco(result)
        except nbxmpp.NodeProcessed:
            pass

        app.ged.raise_event(ServerDiscoReceived(account=self._account))

    def discover_account_info(self) -> None:
        self.disco_info(self._con.jid, callback=self._account_info_received)

    def _account_info_received(self, task: Task) -> None:
        try:
            result = task.finish()
        except StanzaError as error:
            self._log.warning("Account disco info failed")
            self._log.warning(error)
            return

        self._log.info("Account info received: %s", result.jid)

        self._account_info = result

        self._con.get_module("MAM").pass_disco(result)
        self._con.get_module("PEP").pass_disco(result)
        self._con.get_module("PubSub").pass_disco(result)
        self._con.get_module("Bookmarks").pass_disco(result)
        self._con.get_module("VCardAvatars").pass_disco(result)
        self._con.get_module("ChatMarkers").pass_disco(result)

        self._con.get_module("Caps").update_caps(send_presence=False)

    def discover_server_info(self, callback: Callable[[], Any] | None = None) -> None:
        self.disco_info(
            self._con.jid.domain,
            callback=self._server_info_received,
            user_data=callback,
        )

    def _server_info_received(self, task: Task) -> None:
        try:
            result = task.finish()
        except StanzaError as error:
            self._log.error("Server disco info failed")
            self._log.error(error)
            return

        self._log.info("Server info received: %s", result.jid)

        self._server_info = result

        self._con.get_module("SecLabels").pass_disco(result)
        self._con.get_module("Blocking").pass_disco(result)
        self._con.get_module("VCardTemp").pass_disco(result)
        self._con.get_module("Carbons").pass_disco(result)
        self._con.get_module("HTTPUpload").pass_disco(result)
        self._con.get_module("Register").pass_disco(result)

        callback = task.get_user_data()
        if callback is not None:
            callback()

    def _parse_transports(self, info: DiscoInfo) -> None:
        for identity in info.identities:
            if identity.category != "gateway":
                continue

            self._log.info(
                "Found transport: %s %s %s", info.jid, identity.category, identity.type
            )

            assert info.jid is not None
            for child in self._con.get_module("Contacts").get_contacts_with_domain(
                info.jid.domain
            ):
                child.update_gateway_type(identity.type)

            self._available_transports[info.jid] = identity

    def _answer_disco_items(
        self, _con: types.NBXMPPClient, stanza: Iq, _properties: IqProperties
    ) -> None:
        from_ = stanza.getFrom()
        self._log.info("Answer disco items to %s", from_)

        node = stanza.getTagAttr("query", "node")
        if node is None:
            result = stanza.buildReply("result")
            self._con.connection.send(result)
            raise nbxmpp.NodeProcessed

    def _answer_disco_info(
        self, _con: types.NBXMPPClient, stanza: Iq, _properties: IqProperties
    ) -> None:
        from_ = stanza.getFrom()
        self._log.info("Answer disco info %s", from_)
        if str(from_).startswith("echo."):
            # Service that echos all stanzas, ignore it
            raise nbxmpp.NodeProcessed

    @as_task
    def disco_muc(
        self, jid: JID | str, request_vcard: bool = False, allow_redirect: bool = False
    ) -> Generator[Any, Any]:

        _task = yield  # noqa: F841

        self._log.info("Request MUC info for %s", jid)

        result = yield self._nbxmpp("MUC").request_info(
            jid, request_vcard=request_vcard, allow_redirect=allow_redirect
        )

        if is_error(result):
            raise result

        assert isinstance(result, MucInfoResult)
        if result.redirected:
            self._log.info(
                "MUC info received after redirect: %s -> %s", jid, result.info.jid
            )
        else:
            self._log.info("MUC info received: %s", result.info.jid)

        assert result.info.jid is not None
        app.storage.cache.set_last_disco_info(result.info.jid, result.info)

        contact = self._con.get_module("Contacts").get_contact(
            result.info.jid, groupchat=True
        )
        assert isinstance(contact, GroupchatContact)

        if result.vcard is not None:
            avatar, avatar_sha = result.vcard.get_avatar()
            if avatar is not None:
                assert avatar_sha is not None
                if not app.app.avatar_storage.avatar_exists(avatar_sha):
                    app.app.avatar_storage.save_avatar(avatar)

                app.storage.archive.set_contact_value(
                    self._account, result.info.jid, "avatar_sha", avatar_sha
                )
                contact.update_avatar(avatar_sha)

        muc_name = get_muc_name_from_disco(result.info)
        app.storage.archive.set_contact_value(
            self._account, contact.jid, "remote_name", muc_name
        )

        self._con.get_module("VCardAvatars").muc_disco_info_update(result.info)
        app.ged.raise_event(MucDiscoUpdate(account=self._account, jid=result.info.jid))

        contact.notify("disco-info-update")

        yield result

    @as_task
    def disco_contact(self, contact: types.ContactT) -> Generator[Any, Any]:
        _task = yield  # noqa: F841

        result = yield self.disco_info(contact.jid)
        if is_error(result):
            raise result

        self._log.info("Disco Info received: %s", contact.jid)

        assert isinstance(result, DiscoInfo)
        assert result.jid is not None
        app.storage.cache.set_last_disco_info(result.jid, result, cache_only=True)

        contact = self._con.get_module("Contacts").get_contact(result.jid)
        contact.notify("caps-update")

    def get_transport_name_from_jid(self, jid: str | JID) -> str | None:
        if isinstance(jid, str):
            jid = JID.from_string(jid)

        host = JID.from_string(jid.domain)
        identity = self._available_transports.get(host)
        if identity is None:
            return None

        return identity.type
