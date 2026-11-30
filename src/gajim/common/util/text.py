# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt
import math
import random
import re
import string
import textwrap
from re import Match

from gi.repository import GLib
from nbxmpp.structs import LocationData
from nbxmpp.structs import TuneData

from gajim.common import regex
from gajim.common.const import LOCATION_DATA
from gajim.common.emoji import EmojiData
from gajim.common.i18n import _
from gajim.common.types import SettingsT

# from RFC 3986, 3.3. Path (pchar without unreserved and pct-encoded):
_reserved_chars_allowed_in_path_segment = regex.sub_delims + ":@"

FINGERPRINT_FORMAT = {
    "OMEMO": (8, 36),
    "OpenPGP": (5, 24),
}


def remove_invalid_xml_chars(input_string: str) -> str:
    if input_string:
        return re.sub(regex.INVALID_XML_CHARS_REGEX, "", input_string)
    return input_string


def escape_iri_path_segment(s: str) -> str:
    return GLib.Uri.escape_string(s, _reserved_chars_allowed_in_path_segment, True)


def escape_iri_path(s: str) -> str:
    return GLib.Uri.escape_string(
        s, _reserved_chars_allowed_in_path_segment + "/", True
    )


def escape_iri_query(s: str) -> str:
    return GLib.Uri.escape_string(
        s, _reserved_chars_allowed_in_path_segment + "/?", True
    )


def jid_to_iri(jid: str) -> str:
    return "xmpp:" + escape_iri_path(jid)


def quote_text(text: str) -> str:
    return "> " + text.replace("\n", "\n> ") + "\n"


def first_user_message_line(text: str, nickname: str | None) -> str:
    if text == "":
        return text

    is_me_message = text.startswith("/me ") and nickname is not None
    if is_me_message:
        text = text.replace("/me", f"* {nickname}", 1)

    lines = text.splitlines()
    if not lines:
        # Is not expected to happen but make sure we don't fail
        return ""

    message = lines[0]
    for line in lines:
        if line.startswith("```"):
            message = _("Code snippet")
            break

        if not line.startswith(">") and line.strip():
            message = line
            break

    # Escape and wrap only the displayed line, so tags are always balanced
    text = GLib.markup_escape_text(message)
    if is_me_message:
        text = f"<i>{text}</i>"

    return text.strip()


def format_duration(ns: float, total_ns: float) -> str:
    seconds = ns / 1e9
    minutes = seconds / 60
    hours = minutes / 60

    total_minutes = total_ns / 1e9 / 60
    total_hours = total_minutes / 60

    i_seconds = int(seconds) % 60
    i_minutes = int(minutes) % 60
    i_hours = int(hours)

    if total_hours >= 1:
        width = len(str(int(total_hours)))
        return (f"%0{width}d" % i_hours) + f":{i_minutes:02d}:{i_seconds:02d}"

    if total_minutes >= 1:
        width = len(str(int(total_minutes)))
        return (f"%0{width}d" % i_minutes) + f":{i_seconds:02d}"

    return f"0:{i_seconds:02d}"


def format_eta(time_: int | float) -> str:
    times = {"minutes": 0, "seconds": 0}
    time_ = int(time_)
    times["seconds"] = time_ % 60
    if time_ >= 60:
        time_ = int(time_ / 60)
        times["minutes"] = round(time_ % 60)
        return _("%(minutes)s min %(seconds)s s") % times
    return _("%s s") % times["seconds"]


def format_last_seen(idle_datetime: dt.datetime | None, settings: SettingsT) -> str:
    if idle_datetime is None:
        return ""
    current = dt.datetime.now()
    if idle_datetime.date() == current.date():
        format_string = settings.get("time_format")
    else:
        format_string = settings.get("date_time_format")
    return _("last seen: %s") % idle_datetime.strftime(format_string)


def format_fingerprint(fingerprint: str, protocol: str, *, wrap: bool) -> str:
    wordsize, width = FINGERPRINT_FORMAT.get(protocol, (8, 36))
    fplen = len(fingerprint)
    buf = ""
    for char in range(0, fplen, wordsize):
        buf += f"{fingerprint[char : char + wordsize]} "
    if wrap:
        buf = textwrap.fill(buf, width=width)
    return buf.rstrip().upper()


def format_tune(data: TuneData) -> str:
    artist = GLib.markup_escape_text(data.artist or _("Unknown Artist"))
    title = GLib.markup_escape_text(data.title or _("Unknown Title"))
    source = GLib.markup_escape_text(data.source or _("Unknown Source"))

    return _('<b>"%(title)s"</b> by <i>%(artist)s</i>\nfrom <i>%(source)s</i>') % {
        "title": title,
        "artist": artist,
        "source": source,
    }


def format_location(location: LocationData) -> str:
    location_dict = location._asdict()
    location_string = ""
    for attr, value in location_dict.items():
        if value is None:
            continue
        text = GLib.markup_escape_text(value)
        # Translate standard location tag
        tag = LOCATION_DATA.get(attr)
        if tag is None:
            continue
        location_string += f"\n<b>{tag.capitalize()}</b>: {text}"

    return location_string.strip()


def make_href_markup(string: str | None) -> str:
    if not string:
        return ""

    string = process_non_spacing_marks(string)
    string = GLib.markup_escape_text(string)

    def _to_href(match: Match[str]) -> str:
        url = match.group()
        if "://" not in url:
            url = f"https://{url}"
        elif not url.lower().startswith(("http://", "https://")):
            # Labels using this markup are opened by GTK's default
            # activate-link handler, which bypasses the scheme allowlist
            # of open_uri(), so only link web URLs.
            return url
        return f'<a href="{url}">{match.group()}</a>'

    return regex.URL_REGEX.sub(_to_href, string)


def format_bytes_as_hex(bytes_: bytes, line_count: int = 1) -> str:
    line_length = math.ceil(len(bytes_) / line_count)

    hex_list = [f"{b:02X}" for b in bytes_]

    lines: list[str] = []
    for pos in range(0, len(bytes_), line_length):
        lines.append(":".join(hex_list[pos : pos + line_length]))
    return "\n".join(lines)


def process_non_spacing_marks(string: str) -> str:
    """
    Helper function for working around unicode non-spacing marks in
    conjunction with Pango.WrapMode.WORD_CHAR, see:
    https://gitlab.gnome.org/GNOME/pango/-/issues/798
    Unbreaks spaces around non-spacing marks.
    """
    return regex.NON_SPACING_MARKS_REGEX.sub("\u00a0", string)


def normalize_reactions(reactions: list[str]) -> tuple[set[str], set[str]]:
    valid: set[str] = set()
    invalid: set[str] = set()
    # Set arbitrary limit of max reactions to prevent
    # performance problems when loading and displaying them.
    reactions = reactions[:10]
    for reaction in reactions:
        # Remove emoji variant selectors. They are not needed because
        # reactions are required to be shown as emoji representation.
        # Furthermore it allows us to unify both versions.
        reaction = reaction.strip("\ufe0e\ufe0f")
        if not EmojiData.is_emoji(reaction):
            invalid.add(reaction)
            continue
        valid.add(reaction)

    return valid, invalid


def convert_to_codepoints(string: str) -> str:
    return "".join(f"\\u{ord(c):04x}" for c in string)


def get_country_flag_from_code(country_code: str) -> str:
    """Returns a flag emoji for a two-letter country code."""
    emoji_letters = {
        "A": "🇦",
        "B": "🇧",
        "C": "🇨",
        "D": "🇩",
        "E": "🇪",
        "F": "🇫",
        "G": "🇬",
        "H": "🇭",
        "I": "🇮",
        "J": "🇯",
        "K": "🇰",
        "L": "🇱",
        "M": "🇲",
        "N": "🇳",
        "O": "🇴",
        "P": "🇵",
        "Q": "🇶",
        "R": "🇷",
        "S": "🇸",
        "T": "🇹",
        "U": "🇺",
        "V": "🇻",
        "W": "🇼",
        "X": "🇽",
        "Y": "🇾",
        "Z": "🇿",
    }

    if len(country_code) != 2:
        return country_code.upper()

    first = emoji_letters.get(country_code[0].upper())
    second = emoji_letters.get(country_code[1].upper())
    if first is None or second is None:
        return country_code.upper()

    return f"{first}{second}"


def to_one_line(msg: str) -> str:
    return " ".join(msg.splitlines())


def from_one_line(msg: str) -> str:
    # (?<!\\) is a lookbehind assertion which asks anything but '\'
    # to match the regexp that follows it

    # So here match '\\n' but not if you have a '\' before that
    expr = re.compile(r"(?<!\\)\\n")
    msg = expr.sub("\n", msg)
    return msg.replace("\\\\", "\\")


def get_random_string(count: int = 16) -> str:
    """
    Create random string of length 'count'

    WARNING: Don't use this for security purposes
    """
    allowed = string.ascii_uppercase + string.digits
    return "".join(random.choice(allowed) for _char in range(count))
