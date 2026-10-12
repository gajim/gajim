# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

# Util module

from __future__ import annotations

from typing import Any
from typing import ParamSpec
from typing import Protocol
from typing import TypeVar

import datetime as dt
import logging
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from functools import wraps

from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.structs import MessageProperties
from nbxmpp.task import Task

from gajim.common import app
from gajim.common import types
from gajim.common.const import Trust

T = TypeVar("T")
P = ParamSpec("P")


def from_xs_boolean(value: str | bool) -> bool:
    if isinstance(value, bool):
        return value

    if value in ("1", "true", "True"):
        return True

    if value in ("0", "false", "False", ""):
        return False

    raise ValueError(f"Can't convert {value} to python boolean")


def to_xs_boolean(value: bool | None) -> str:
    # Convert to xs:boolean ('true', 'false')
    # from a python boolean (True, False) or None
    if value is True:
        return "true"

    if value is False:
        return "false"

    if value is None:
        return "false"

    raise ValueError(f"Can't convert {value} to xs:boolean")


def event_node(node: str) -> Callable[[Callable[P, object]], Callable[P, None]]:
    def event_node_decorator(func: Callable[P, object]) -> Callable[P, None]:
        @wraps(func)
        def func_wrapper(
            self: Any,
            _con: types.NBXMPPClient,
            _stanza: Message,
            properties: MessageProperties,
        ) -> None:
            if not properties.is_pubsub_event:
                return

            assert properties.pubsub_event is not None
            if properties.pubsub_event.node != node:
                return
            func(self, _con, _stanza, properties)  # type: ignore

        return func_wrapper  # type: ignore

    return event_node_decorator


def store_publish(func: Callable[P, T]) -> Callable[P, T | None]:
    @wraps(func)
    def func_wrapper(self: Any, *args: P.args, **kwargs: P.kwargs) -> T | None:
        if not app.account_is_connected(self._account):
            self._stored_publish = partial(func, self, *args, **kwargs)
            return None
        return func(self, *args, **kwargs)  # type: ignore

    return func_wrapper  # type: ignore


class LogAdapter(logging.LoggerAdapter[logging.Logger]):
    def process(self, msg: str, kwargs: Any) -> tuple[str, Any]:
        assert self.extra is not None
        return f"({self.extra['account']}) {msg}", kwargs


def as_task(func: Callable[P, T]) -> Callable[P, T]:
    @wraps(func)
    def func_wrapper(
        self: Any,
        *args: Any,
        timeout: int | None = None,
        callback: Callable[..., Any] | None = None,
        user_data: Any = None,
        **kwargs: Any,
    ) -> T:
        task_ = Task(func(self, *args, **kwargs))  # type: ignore
        task_.set_timeout(timeout)
        app.register_task(self, task_)
        task_.set_finalize_func(app.remove_task, id(self))
        task_.set_user_data(user_data)
        if callback is not None:
            task_.add_done_callback(callback)
        task_.start()
        return task_  # type: ignore

    return func_wrapper


def prepare_stanza(stanza: Message, plaintext: str) -> None:
    delete_nodes(stanza, "encrypted", Namespace.OMEMO_TEMP)
    delete_nodes(stanza, "body")
    stanza.setBody(plaintext)


def delete_nodes(stanza: Message, name: str, namespace: str | None = None) -> None:

    nodes = stanza.getTags(name, namespace=namespace)
    for node in nodes:
        stanza.delChild(node)


@dataclass
class PublicKeyData:
    active: bool
    address: JID
    label: str | None
    last_seen: dt.datetime | None
    fingerprint: str
    trust: Trust

    def pretty_fingerprint(self, wrap: bool = True) -> str:
        raise NotImplementedError


class CryptoModule(Protocol):
    def get_our_public_key(self) -> PublicKeyData | None: ...

    def get_public_keys(
        self, jid: JID, *, is_groupchat: bool
    ) -> Sequence[PublicKeyData]: ...

    def set_public_key_trust(
        self, public_key_data: PublicKeyData, trust: Trust
    ) -> None: ...

    def remove_public_key(self, public_key_data: PublicKeyData) -> None: ...

    def clear_keylist(self) -> None: ...

    def compose_trust_uri(self, jid: JID) -> str: ...
