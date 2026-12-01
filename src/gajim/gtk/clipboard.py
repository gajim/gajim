# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/\>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from gi.repository import Gdk
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject

from gajim.common import configpaths
from gajim.common.util.filesystem import write_file_async

log = logging.getLogger("gajim.gtk.clipboard")

# Seconds to wait for an image from the clipboard. GDK has no timeout for
# clipboard reads: on X11, large images are transferred in chunks (INCR), and
# if a chunk never arrives, the read never finishes.
READ_IMAGE_TIMEOUT = 10


class ClipboardContentType(Enum):
    NONE = "none"
    TEXT = "text"
    IMAGE = "image"
    FILES = "files"


class ClipboardErrorType(Enum):
    TIMEOUT = "timeout"
    FAILED = "failed"


@dataclass(frozen=True)
class ClipboardError:
    kind: ClipboardErrorType
    message: str = ""


@dataclass(frozen=True)
class ClipboardImage:
    path: Path
    mime_type: str


ClipboardResult = str | ClipboardImage | list[Gio.File]
ClipboardCallback = Callable[[ClipboardResult | None, ClipboardError | None], None]


class ClipboardRequest:
    """A pending clipboard read. The callback is called exactly once,
    unless the request is cancelled."""

    def __init__(self, callback: ClipboardCallback) -> None:
        self._callback = callback
        self._cancellable = Gio.Cancellable()
        self._timeout_id: int | None = None
        self._done = False

    @property
    def cancellable(self) -> Gio.Cancellable:
        return self._cancellable

    @property
    def is_done(self) -> bool:
        return self._done

    def cancel(self) -> None:
        if self._done:
            return

        self._done = True
        self.stop_timeout()
        self._cancellable.cancel()

    def start_timeout(self, seconds: int) -> None:
        self._timeout_id = GLib.timeout_add_seconds(seconds, self._on_timeout)

    def stop_timeout(self) -> None:
        if self._timeout_id is not None:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = None

    def finish(
        self, result: ClipboardResult | None, error: ClipboardError | None = None
    ) -> None:
        if self._done:
            return

        self._done = True
        self.stop_timeout()
        self._callback(result, error)

    def _on_timeout(self) -> bool:
        self._timeout_id = None
        log.warning("Reading from the clipboard timed out")
        self.finish(None, ClipboardError(ClipboardErrorType.TIMEOUT))
        # It is not guaranteed that a stalled read reacts to the cancellable,
        # the request is already finished either way
        self._cancellable.cancel()
        return GLib.SOURCE_REMOVE


class GajimClipboard(GObject.Object):
    _default: GajimClipboard | None = None
    _primary: GajimClipboard | None = None

    def __init__(self, clipboard: Gdk.Clipboard) -> None:
        GObject.Object.__init__(self)
        self._clipboard = clipboard

    @classmethod
    def get_default(cls) -> GajimClipboard:
        if cls._default is None:
            display = Gdk.Display.get_default()
            assert display is not None
            cls._default = cls(display.get_clipboard())
        return cls._default

    @classmethod
    def get_primary(cls) -> GajimClipboard:
        if cls._primary is None:
            display = Gdk.Display.get_default()
            assert display is not None
            cls._primary = cls(display.get_primary_clipboard())
        return cls._primary

    def has_local_content(self) -> bool:
        return self._clipboard.get_content() is not None

    def set_text(self, text: str) -> None:
        self._clipboard.set(text)

    def get_content_type(self) -> ClipboardContentType:
        formats = self._clipboard.get_formats()
        log.debug(
            "Clipboard mime-types: %s, gtypes: %s",
            formats.get_mime_types(),
            formats.get_gtypes(),
        )
        return self._get_content_type(formats)

    @staticmethod
    def _get_content_type(formats: Gdk.ContentFormats) -> ClipboardContentType:
        # Files come first: a file copied in Finder is also offered as an
        # image (its icon)
        if formats.contain_gtype(Gdk.FileList):
            return ClipboardContentType.FILES

        if formats.contain_gtype(Gdk.Texture):
            return ClipboardContentType.IMAGE

        if formats.contain_gtype(str):
            return ClipboardContentType.TEXT

        log.info("No usable clipboard content")
        return ClipboardContentType.NONE

    def request_text(self, callback: ClipboardCallback) -> ClipboardRequest:
        request = ClipboardRequest(callback)
        self._read_text(request, fallback=False)
        return request

    def request_image(self, callback: ClipboardCallback) -> ClipboardRequest:
        request = ClipboardRequest(callback)
        self._read_image(request)
        return request

    def request_files(self, callback: ClipboardCallback) -> ClipboardRequest:
        # Returns local files. Otherwise falls back to an image or the text,
        # as GTK also offers e.g. a link copied in Safari as a file list
        request = ClipboardRequest(callback)
        self._clipboard.read_value_async(
            Gdk.FileList,
            GLib.PRIORITY_DEFAULT,
            request.cancellable,
            self._on_read_files_finished,
            request,
        )
        return request

    def request_any(self, callback: ClipboardCallback) -> ClipboardRequest:
        match self._get_content_type(self._clipboard.get_formats()):
            case ClipboardContentType.IMAGE:
                return self.request_image(callback)
            case ClipboardContentType.FILES:
                return self.request_files(callback)
            case _:
                return self.request_text(callback)

    def _read_image(self, request: ClipboardRequest) -> None:
        request.start_timeout(READ_IMAGE_TIMEOUT)
        self._clipboard.read_texture_async(
            request.cancellable, self._on_read_texture_finished, request
        )

    def _read_fallback(self, request: ClipboardRequest) -> None:
        # For a file list that doesn't contain local files
        if self._clipboard.get_formats().contain_gtype(Gdk.Texture):
            self._read_image(request)
        else:
            self._read_text(request, fallback=True)

    def _read_text(self, request: ClipboardRequest, fallback: bool) -> None:
        self._clipboard.read_text_async(
            request.cancellable, self._on_read_text_finished, (request, fallback)
        )

    def _on_read_text_finished(
        self,
        clipboard: Gdk.Clipboard,
        result: Gio.AsyncResult,
        data: tuple[ClipboardRequest, bool],
    ) -> None:
        request, fallback = data
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error as e:
            if fallback:
                log.warning("Text fallback paste also failed: %s", e)
                request.finish(None)
            else:
                request.finish(None, ClipboardError(ClipboardErrorType.FAILED, str(e)))
            return

        request.finish(text)

    def _on_read_files_finished(
        self,
        clipboard: Gdk.Clipboard,
        result: Gio.AsyncResult,
        request: ClipboardRequest,
    ) -> None:
        try:
            file_list = clipboard.read_value_finish(result)
        except GLib.Error as e:
            if request.is_done:
                return
            log.info("FileList read failed, trying fallback: %s", e)
            self._read_fallback(request)
            return

        if request.is_done:
            return

        if not isinstance(file_list, Gdk.FileList):
            log.info("Unexpected type received %r, trying fallback", file_list)
            self._read_fallback(request)
            return

        files = file_list.get_files()
        if not files or not all(file.has_uri_scheme("file") for file in files):
            log.info("Clipboard URIs are not local files, trying fallback")
            self._read_fallback(request)
            return

        request.finish(files)

    def _on_read_texture_finished(
        self,
        clipboard: Gdk.Clipboard,
        result: Gio.AsyncResult,
        request: ClipboardRequest,
    ) -> None:
        try:
            texture = clipboard.read_texture_finish(result)
        except GLib.Error as e:
            if request.is_done:
                log.info("Ignoring clipboard image read that was given up")
                return
            request.finish(None, ClipboardError(ClipboardErrorType.FAILED, str(e)))
            return

        if request.is_done:
            log.info("Ignoring clipboard image read that was given up")
            return

        # The read finished in time: the timeout must not fire while the
        # image is being saved
        request.stop_timeout()

        if texture is None:
            log.info("No image pasted")
            request.finish(None)
            return

        try:
            image_bytes = texture.save_to_png_bytes().get_data()
        except GLib.Error as e:
            log.error("Error while trying to store pasted image: %s", e)
            request.finish(None)
            return

        if not image_bytes:
            log.error("Could not process pasted image")
            request.finish(None)
            return

        image_path = configpaths.get_temp_dir() / f"{uuid.uuid4()}.png"
        write_file_async(
            image_path, image_bytes, self._on_image_saved, (request, image_path)
        )

    @staticmethod
    def _on_image_saved(
        _successful: bool,
        error: GLib.Error | None,
        data: tuple[ClipboardRequest, Path],
    ) -> None:
        request, image_path = data
        if error is not None:
            log.error("Error while trying to store pasted image: %s", error.message)
            request.finish(None)
            return

        request.finish(ClipboardImage(image_path, "image/png"))
