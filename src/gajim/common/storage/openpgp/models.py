# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any

import datetime as dt

from nbxmpp import JID
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import types
from sqlalchemy.dialects.sqlite import DATETIME
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import MappedAsDataclass
from sqlalchemy.types import TypeEngine

from gajim.common.storage.base import JIDType

DateTimeSQLite = DateTime().with_variant(DATETIME(truncate_microseconds=True), "sqlite")


class Base(DeclarativeBase):
    type_annotation_map: dict[type[Any], TypeEngine[Any]] = {
        float: types.REAL(),
        str: types.TEXT(),
        int: types.INTEGER(),
    }


class Account(MappedAsDataclass, Base, kw_only=True):
    __tablename__ = "account"
    __table_args__ = (Index("idx_account", "jid", unique=True),)

    pk: Mapped[int] = mapped_column(init=False, primary_key=True)
    jid: Mapped[JID] = mapped_column(JIDType)


class Secret(MappedAsDataclass, Base, kw_only=True):
    __tablename__ = "secret"
    __table_args__ = (Index("idx_secret", "fk_account_pk", unique=True),)

    pk: Mapped[int] = mapped_column(primary_key=True, init=False)
    fk_account_pk: Mapped[int] = mapped_column(
        ForeignKey("account.pk", ondelete="CASCADE")
    )
    key: Mapped[bytes]
    backup_password: Mapped[str | None] = mapped_column(default=None)


class Public(MappedAsDataclass, Base, kw_only=True):
    __tablename__ = "public"
    __table_args__ = (
        Index("idx_public", "fk_account_pk", "remote_jid"),
        Index(
            "idx_public_fpr", "fk_account_pk", "remote_jid", "fingerprint", unique=True
        ),
    )

    pk: Mapped[int] = mapped_column(primary_key=True, init=False)
    fk_account_pk: Mapped[int] = mapped_column(
        ForeignKey("account.pk", ondelete="CASCADE")
    )
    remote_jid: Mapped[JID] = mapped_column(JIDType)
    key: Mapped[bytes]
    fingerprint: Mapped[str]
    label: Mapped[str | None] = mapped_column(default=None)
    trust: Mapped[int]
    active: Mapped[bool] = mapped_column(default=True)
    last_seen: Mapped[dt.datetime | None] = mapped_column(DateTimeSQLite, default=None)
