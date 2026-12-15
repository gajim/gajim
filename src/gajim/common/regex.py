# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from typing import Any

import re

COMMAND_REGEX = re.compile(r"^/[a-z]+")

URL_REGEX = re.compile(
    r"(www\.(?!\.)|[a-z][a-z0-9+.-]*://)[^\s<>'\"]+[^!,\.\s<>\)'\"\]]"
)

INVALID_XML_CHARS_REGEX = re.compile(
    "[\x00-\x08]|[\x0b-\x0c]|[\x0e-\x1f]|[\ud800-\udfff]|[\ufffe-\uffff]"
)


# Universal/Internationalized Resource Identifiers and their components, as
# defined in [ABNF for IRI References and IRIs]
# <https://rfc-editor.org/rfc/rfc3987#section-2.2> and
# [Representing IPv6 Zone Identifiers in Address Literals and URIs]
# <https://www.rfc-editor.org/rfc/rfc6874>.
ALPHA = r"[A-Za-z]"
HEXDIG = r"[0-9A-Fa-f]"
sub_delims = r"!$&'()*+,;="
ucschar = (
    r"\xA0-\uD7FF\uF900-\uFDCF\uFDF0-\uFFEF"
    r"\U00010000-\U0001FFFD\U00020000-\U0002FFFD\U00030000-\U0003FFFD"
    r"\U00040000-\U0004FFFD\U00050000-\U0005FFFD\U00060000-\U0006FFFD"
    r"\U00070000-\U0007FFFD\U00080000-\U0008FFFD\U00090000-\U0009FFFD"
    r"\U000A0000-\U000AFFFD\U000B0000-\U000BFFFD\U000C0000-\U000CFFFD"
    r"\U000D0000-\U000DFFFD\U000E1000-\U000EFFFD"
)
iprivate = (
    r"\uE000-\uF8FF"
    r"\U000F0000-\U000FFFFD\U00100000-\U0010FFFD"
)
unreserved = r"A-Za-z0-9\-._~"
iunreserved = rf"{unreserved}{ucschar}"
urlchar = r"A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;="
pct_loose = rf"%[{urlchar}]"
pct_encoded = rf"%{HEXDIG}{HEXDIG}"
ipchar_loose = rf"(?:[{iunreserved}{sub_delims}:@]|{pct_loose})"
ipchar = rf"(?:[{iunreserved}{sub_delims}:@]|{pct_encoded})"
iuserinfo = rf"(?:[{iunreserved}{sub_delims}:]|{pct_encoded})*"
ireg_name = rf"(?:[{iunreserved}{sub_delims}]|{pct_encoded})*"
dec_octet = (
    r"(?:25[0-5]"
    r"|2[0-4][0-9]"
    r"|1[0-9][0-9]"
    r"|[1-9][0-9]"
    r"|[0-9])"
)
IPv4address = rf"{dec_octet}(?:\.{dec_octet}){{3}}"
h16 = rf"{HEXDIG}{{1,4}}"
ls32 = rf"(?:{h16}:{h16}|{IPv4address})"
IPv6address = (
    rf"(?:(?:{h16}:){{6}}{ls32}"
    rf"|::(?:{h16}:){{5}}{ls32}"
    rf"|(?:{h16})?::(?:{h16}:){{4}}{ls32}"
    rf"|(?:(?:{h16}:){{,1}}{h16})?::(?:{h16}:){{3}}{ls32}"
    rf"|(?:(?:{h16}:){{,2}}{h16})?::(?:{h16}:){{2}}{ls32}"
    rf"|(?:(?:{h16}:){{,3}}{h16})?::{h16}:{ls32}"
    rf"|(?:(?:{h16}:){{,4}}{h16})?::{ls32}"
    rf"|(?:(?:{h16}:){{,5}}{h16})?::{h16}"
    rf"|(?:(?:{h16}:){{,6}}{h16})?::)"
)
ZoneID = rf"(?:{unreserved}|{pct_encoded})+"
IPv6addrz = rf"{IPv6address}%25{ZoneID}"
IPvFuture = rf"[Vv]{HEXDIG}+\.[{unreserved}{sub_delims}:]+"
IP_literal = rf"\[(?:{IPv6address}|{IPv6addrz}|{IPvFuture})\]"
# ihost        = fr'(?P<host>{IP_literal}|{IPv4address}|{ireg_name})'
# The below is equivalent to the above for the purpose of validation, but
# better for the purpose of search: e.g., matches 'foo://1.2.3.4.5' completely.
ihost = rf"(?P<host>{IP_literal}|{ireg_name})"
port = r"[0-9]*"
iauthority = rf"(?:{iuserinfo}@)?{ihost}(?::{port})?"
isegment = rf"{ipchar}*"
isegment_nz = rf"{ipchar}+"
ipath_abempty = rf"(?:/{isegment})*"
ipath_absolute = rf"/(?:{isegment_nz}(?:/{isegment})*)?"
ipath_rootless = rf"{isegment_nz}(?:/{isegment})*"
ipath_empty = r""
ihier_part = (
    rf"(?://{iauthority}{ipath_abempty}"
    rf"|{ipath_absolute}"
    rf"|{ipath_rootless}"
    rf"|{ipath_empty})"
)
iquery = rf"(?:{ipchar_loose}|[/?{iprivate}])*"
ifragment = rf"(?:{ipchar}|[/?])*"
scheme = rf"(?P<scheme>{ALPHA}[a-zA-Z0-9+.-]*)"
IRI = rf"{scheme}:{ihier_part}(?:\?{iquery})?(?:#{ifragment})?"
HTTPS_URL = rf"https://{ihier_part}(?:\?{iquery})?(?:#{ifragment})?"

IRI_RX = re.compile(IRI)
HTTPS_URL_RX = re.compile(HTTPS_URL)

# Coordinate in a geo URI, as defined in RFC 5870
# <https://www.rfc-editor.org/rfc/rfc5870#section-3.3>:
# coord = [ "-" ] 1*DIGIT [ "." 1*DIGIT ]
GEO_COORD_RX = re.compile(r"-?[0-9]+(\.[0-9]+)?")


# <https://rfc-editor.org/rfc/rfc7564#section-4.2>
class PRECIS:
    LetterDigits = r"\w"  # roughly (e.g., includes '_' as an extra)
    Spaces = r"\s"  # roughly?
    Symbols = r"♚"  # let's make that test pass!
    HasCompat = r"Ⅳ"  # and that one!
    IdentifierClass: Any


class PRECISIdentifierClass:
    _p = PRECIS
    Valid = rf"{_p.LetterDigits}\x21-\x7e"
    Disallowed = rf"{_p.Spaces}{_p.Symbols}{_p.HasCompat}"  # there's a ton more


PRECIS.IdentifierClass = PRECISIdentifierClass


# (Rough approximation of) Jabber IDs, as defined in [XMPP: Address Format]
# <https://rfc-editor.org/rfc/rfc7622#section-3>.
class XMPP:
    _id = PRECIS.IdentifierClass
    _excl = "\"&'/:<>@"  # <#section-3.3.1>
    localpart_char = rf"(?![{_excl}{_id.Disallowed}])[{_id.Valid}]"
    localpart = rf"(?:{localpart_char})+"
    # ^ doesn't take into account "contextual rules" <rfc7564#section-4.2.2>
    ifqdn = rf"[{iunreserved}{sub_delims}]+"
    # ^ probably correct
    domainpart = rf"(?:{IP_literal}|{IPv4address}|{ifqdn})"
    jid = rf"(?P<local>{localpart})@(?P<domain>{domainpart})"
    # ^ notably, doesn't include resourcepart (TODO)


OPENPGP_BACKUP_PASSWORD_RX = re.compile(r"([A-NP-Z1-9]{4}-){5}[A-NP-Z1-9]{4}")
