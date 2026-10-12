# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pysequoia as pys
from nbxmpp.protocol import JID
from pysequoia import packet as pyspacket

import gajim.common.storage.openpgp.models as mod
from gajim.common.const import Trust
from gajim.common.i18n import _
from gajim.common.modules.util import LogAdapter
from gajim.common.modules.util import PublicKeyData
from gajim.common.util.text import format_fingerprint


def extract_creation_date(cert_bytes: bytes) -> dt.datetime:
    pile = pyspacket.PacketPile.from_bytes(cert_bytes)
    for packet in pile:
        if packet.tag == pyspacket.Tag.SecretKey:
            if date := packet.key_created:
                return date

    return dt.datetime(1990, 1, 1, tzinfo=dt.UTC)


class BackupDecryptionError(Exception):
    def __init__(self) -> None:
        super().__init__(_("Unable to decrypt the backup with this password"))


class DecryptionFailed(Exception):
    pass


class NoSecretKeyFound(Exception):
    def __init__(self) -> None:
        super().__init__(_("No secret key found"))


class NoSecretKeyImportError(Exception):
    def __init__(self) -> None:
        super().__init__(_("Imported key is not a secret key"))


@dataclass
class OpenPGPPublicKeyData(PublicKeyData):
    cert: pys.Cert

    @classmethod
    def from_model(cls, public: mod.Public) -> OpenPGPPublicKeyData:
        cert = pys.Cert.from_bytes(public.key)
        return cls(
            cert=cert,
            active=public.active,
            address=public.remote_jid,
            label=public.label,
            last_seen=public.last_seen,
            fingerprint=public.fingerprint,
            trust=Trust(public.trust),
        )

    @classmethod
    def from_bytes(cls, data: bytes, jid: JID, trust: Trust) -> OpenPGPPublicKeyData:
        cert = pys.Cert.from_bytes(data)
        return cls(
            cert=cert,
            active=True,
            address=jid,
            label=None,
            last_seen=None,
            fingerprint=cert.fingerprint.upper(),
            trust=trust,
        )

    def to_bytes(self) -> bytes:
        return bytes(self.cert)

    @property
    def expiration_date(self) -> dt.datetime | None:
        return self.cert.expiration

    @property
    def user_ids(self) -> set[str]:
        return set(map(str, self.cert.user_ids))

    def pretty_fingerprint(self, wrap: bool = True) -> str:
        return format_fingerprint(self.fingerprint, "OpenPGP", wrap=wrap)


class SecretCert:
    def __init__(self, cert: pys.Tsk, jid: JID) -> None:
        self._secret_cert = cert
        self._own_jid = jid
        self._public_cert = self._secret_cert.extract_certificate()
        self._fingerprint = self._public_cert.fingerprint.upper()
        self._creation_date = extract_creation_date(bytes(cert))

    def get_native_cert(self) -> pys.Tsk:
        return self._secret_cert

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    @property
    def creation_date(self) -> dt.datetime:
        return self._creation_date

    def to_bytes(self) -> bytes:
        return bytes(self._secret_cert)

    def add_user_id(self, user_id: str) -> SecretCert:
        new_cert = self._public_cert.add_user_id(
            value=user_id, certifier=self._secret_cert.certifier()
        )
        secret_cert = new_cert.secrets
        if secret_cert is None:
            raise ValueError("Adding user id failed")
        return SecretCert(secret_cert, self._own_jid)

    def get_public_key(self) -> OpenPGPPublicKeyData:
        return OpenPGPPublicKeyData(
            cert=self._public_cert,
            address=self._own_jid,
            active=True,
            label=None,
            last_seen=None,
            fingerprint=self._fingerprint,
            trust=Trust.VERIFIED,
        )

    def export_armored(self) -> str:
        return str(self._secret_cert)

    def __str__(self) -> str:
        return repr(self)

    def __repr__(self) -> str:
        return f"<SecretCert {self.fingerprint}>"


class PySequoiaBackend:
    def __init__(self, jid: JID, logger: LogAdapter) -> None:
        self._own_jid = jid
        self._log = logger
        self._secret_cert: SecretCert | None = None

    def secret_certs_from_bytes(
        self, data: bytes, password: str | None = None
    ) -> list[SecretCert]:
        if password is not None:
            data = self._decrypt_with_password(data, password)

        # Workaround https://github.com/wiktor-k/pysequoia/issues/113
        certs = pys.Cert.split_bytes(data)
        for cert in certs:
            if not cert.has_secret_keys:
                raise NoSecretKeyImportError

        if not certs:
            raise NoSecretKeyImportError

        return [SecretCert(cert, self._own_jid) for cert in pys.Tsk.split_bytes(data)]

    @staticmethod
    def _decrypt_with_password(data: bytes, password: str) -> bytes:
        decrypted = pys.decrypt(data, passwords=[password])
        if not decrypted.bytes:
            raise BackupDecryptionError

        return decrypted.bytes

    def generate_cert(self, user_id: str) -> SecretCert:
        cert = pys.Tsk.generate(
            user_id, profile=pys.Profile.RFC4880, validity_seconds=None
        )
        return SecretCert(cert, self._own_jid)

    @property
    def has_secret_cert(self) -> bool:
        return self._secret_cert is not None

    def set_secret_cert(self, data: bytes) -> SecretCert:
        certs = self.secret_certs_from_bytes(data)
        if len(certs) > 1:
            raise ValueError("Multiple secret keys found")
        self._secret_cert = certs[0]
        return self._secret_cert

    def get_secret_cert(self) -> SecretCert:
        if self._secret_cert is None:
            raise NoSecretKeyFound
        return self._secret_cert

    def test_encryption(self, secret_cert: SecretCert) -> None:
        self.encrypt(b"", [], secret_cert=secret_cert)

    def encrypt(
        self,
        data: bytes,
        recipients: list[OpenPGPPublicKeyData],
        *,
        secret_cert: SecretCert | None = None,
    ) -> bytes:
        if secret_cert is None:
            secret_cert = self.get_secret_cert()

        # Always encrypt to self
        recipients.append(secret_cert.get_public_key())

        certs = [public_key.cert for public_key in recipients]
        return pys.encrypt(
            data,
            recipients=certs,
            signer=secret_cert.get_native_cert().signer(),
            armor=False,
        )

    def decrypt(
        self,
        data: bytes,
        known_public_keys: list[OpenPGPPublicKeyData],
        *,
        from_us: bool,
    ) -> tuple[str, str | None]:
        if self._secret_cert is None:
            raise ValueError("No secret key found")

        if from_us:
            known_public_keys.append(self._secret_cert.get_public_key())

        def _store(_key_id: list[str]) -> list[pys.Cert]:
            return [public.cert for public in known_public_keys]

        decryptor = self._secret_cert.get_native_cert().decryptor()

        try:
            decrypted = pys.decrypt(bytes=data, decryptor=decryptor, store=_store)
        except Exception as error:
            self._log.warning(
                "Failed to decrypt with signature verification: %s", error
            )
            try:
                decrypted = pys.decrypt(bytes=data, decryptor=decryptor)
            except Exception as error:
                self._log.warning(
                    "Failed to decrypt without signature verification: %s", error
                )
                raise DecryptionFailed

        fingerprint = None
        if decrypted.valid_sigs:
            fingerprint = decrypted.valid_sigs[0].certificate.upper()

        assert decrypted.bytes is not None
        return decrypted.bytes.decode(), fingerprint

    def decrypt_secret_certs(self, data: bytes, password: str) -> list[SecretCert]:
        return self.secret_certs_from_bytes(data, password)

    def encrypt_secret_cert(self, password: str) -> bytes:
        secret_cert = self.get_secret_cert()
        return self.encrypt_with_password(secret_cert.to_bytes(), password)

    @staticmethod
    def encrypt_with_password(data: bytes, password: str) -> bytes:
        return pys.encrypt(passwords=[password], bytes=data, armor=False)

    def export_secret_key(self) -> str:
        return self.get_secret_cert().export_armored()
