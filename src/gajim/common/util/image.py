# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast
from typing import Literal
from typing import overload
from typing import TYPE_CHECKING

import io
import logging
import math
from enum import IntEnum
from io import BytesIO
from pathlib import Path

import gi
import PIL
import PIL.Image
import PIL.ImageFile

try:
    from pillow_heif import register_heif_opener  # type: ignore
except Exception:
    pass
else:
    register_heif_opener()

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk
from gi.repository import GdkPixbuf
from gi.repository import Gio
from gi.repository import GLib

try:
    gi.require_versions(
        {
            "Gly": "2",
            "GlyGtk4": "2",
        }
    )
    from gi.repository import Gly
    from gi.repository import GlyGtk4
except Exception:
    if TYPE_CHECKING:
        from gi.repository import Gly
        from gi.repository import GlyGtk4


log = logging.getLogger("gajim.c.util.image")

MAX_AVATAR_PIXELS = 1024 * 1024
MAX_DATAFORM_PIXELS = 1024 * 1024
MAX_IMAGE_PIXELS = 8192 * 8192
MAX_OG_PIXELS = 512 * 512
# If the number of pixels is greater than twice MAX_IMAGE_PIXELS,
# then a DecompressionBombError will be raised instead.
PIL.Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
PIL.ImageFile.LOAD_TRUNCATED_IMAGES = True


class ErrorType(IntEnum):
    RAISE = 0
    LOG = 1


class ScalingType(IntEnum):
    UP = 0
    DOWN = 1
    UP_DOWN = 2


class ImageTooLarge(Exception):
    pass


class UnknownImageFormat(Exception):
    pass


class NoLoaderFound(Exception):
    def __init__(self) -> None:
        super().__init__("No loader found for format")


@overload
def load_image(
    file: Path | bytes,
    *,
    size: int | None = None,
    scaling: ScalingType = ScalingType.UP_DOWN,
    max_image_pixels: int = MAX_IMAGE_PIXELS,
    onerror: Literal[ErrorType.LOG],
    with_loader: type[PillowLoader | PixbufLoader | GlycinLoader] | None = None,
) -> GdkPixbuf.Pixbuf | None: ...
@overload
def load_image(
    file: Path | bytes,
    *,
    size: int | None = None,
    scaling: ScalingType = ScalingType.UP_DOWN,
    max_image_pixels: int = MAX_IMAGE_PIXELS,
    onerror: Literal[ErrorType.RAISE],
    with_loader: type[PillowLoader | PixbufLoader | GlycinLoader] | None = None,
) -> GdkPixbuf.Pixbuf: ...
@overload
def load_image(
    file: Path | bytes,
    *,
    size: int | None = None,
    scaling: ScalingType = ScalingType.UP_DOWN,
    max_image_pixels: int = MAX_IMAGE_PIXELS,
    onerror: ... = ErrorType.LOG,
    with_loader: type[PillowLoader | PixbufLoader | GlycinLoader] | None = None,
) -> GdkPixbuf.Pixbuf | None: ...
def load_image(
    file: Path | bytes,
    *,
    size: int | None = None,
    scaling: ScalingType = ScalingType.UP_DOWN,
    max_image_pixels: int = MAX_IMAGE_PIXELS,
    onerror: ErrorType = ErrorType.LOG,
    with_loader: type[PillowLoader | PixbufLoader | GlycinLoader] | None = None,
) -> GdkPixbuf.Pixbuf | None:

    try:
        pixbuf = _try_loaders(
            file, max_image_pixels=max_image_pixels, with_loader=with_loader
        )
    except Exception as error:
        if onerror == ErrorType.RAISE:
            raise

        log.error(error)
        return None

    if size is None:
        return pixbuf

    return PixbufLoader.scale(pixbuf, size, scaling)


def create_thumbnail(
    file: Path | bytes,
    output: Path | None,
    size: int,
    *,
    with_loader: type[PillowLoader | PixbufLoader | GlycinLoader] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    pixbuf = _try_loaders(file, with_loader=with_loader)
    pixbuf = PixbufLoader.scale(pixbuf, size, ScalingType.DOWN)
    _error, bytes_ = pixbuf.save_to_bufferv("png", [], [])

    if output is not None:
        output.write_bytes(bytes_)
    return bytes_, {}


def _try_loaders(
    file: Path | bytes,
    max_image_pixels: int = MAX_IMAGE_PIXELS,
    with_loader: type[PillowLoader | PixbufLoader | GlycinLoader] | None = None,
) -> GdkPixbuf.Pixbuf:
    for loader in _LOADERS:
        if with_loader is not None:
            if not isinstance(loader, with_loader):
                continue

        elif not loader.is_available():
            continue

        try:
            return loader.load_pixbuf(file, max_image_pixels=max_image_pixels)
        except UnknownImageFormat:
            pass

    raise NoLoaderFound


def get_supported_mime_types() -> set[str]:
    mime_types: set[str] = set()
    for loader in _LOADERS:
        if not loader.is_available():
            continue
        mime_types.update(loader.get_mime_types())
    return mime_types


def print_image_debug_info() -> None:
    for loader in _LOADERS:
        log.debug("%s loader available: %s", loader.name, loader.is_available())

    log.debug("Supported image mime/types\n%s", "\n".join(get_supported_mime_types()))


class PixbufLoader:
    name = "pixbuf"

    @staticmethod
    def is_available() -> bool:
        return True

    @classmethod
    def get_mime_types(cls) -> set[str]:
        pixbuf_mime_types: set[str] = set()

        for fmt in GdkPixbuf.Pixbuf.get_formats():
            mime_types = fmt.get_mime_types()
            if not mime_types:
                continue
            for mime_type in mime_types:
                pixbuf_mime_types.add(mime_type.lower())

        return pixbuf_mime_types

    @staticmethod
    def load_native(
        file: Path | bytes, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> GdkPixbuf.Pixbuf:
        size_prepare_exception = None

        def _on_size_prepared(
            loader: GdkPixbuf.PixbufLoader, width: int, height: int
        ) -> None:
            # Raising an Exception in this handler will not propagate
            nonlocal size_prepare_exception

            if width * height <= max_image_pixels:
                return

            size_prepare_exception = ImageTooLarge(f"Image too large: {width}x{height}")
            # There is no way to make Pixbuf abort here, our best bet is to
            # pass a very small size and hope the loader which pixbuf uses either
            # does something sane with it.
            loader.set_size(1, 1)

        pixbufloader = GdkPixbuf.PixbufLoader()
        pixbufloader.connect("size-prepared", _on_size_prepared)

        if isinstance(file, Path):
            file = file.read_bytes()

        try:
            pixbufloader.write(file)
            pixbufloader.close()
            pixbuf = pixbufloader.get_pixbuf()
        except GLib.Error as error:
            pixbufloader.close()
            quark = GLib.quark_try_string("gdk-pixbuf-error-quark")
            if error.matches(quark, GdkPixbuf.PixbufError.UNKNOWN_TYPE):
                raise UnknownImageFormat

            log.warning("Loading image data using PixbufLoader failed", exc_info=True)
            raise

        if size_prepare_exception is not None:
            raise size_prepare_exception

        if pixbuf is None:
            raise ValueError("Unexpected error while loading image")

        pixbuf = pixbuf.apply_embedded_orientation()
        assert pixbuf is not None
        return pixbuf

    def load_pixbuf(
        self, file: Path | bytes, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> GdkPixbuf.Pixbuf:
        return self.load_native(file, max_image_pixels=max_image_pixels)

    @staticmethod
    def _scale_with_ratio(
        size: int, width: int, height: int, scaling: ScalingType
    ) -> tuple[int, int, bool]:
        if scaling == ScalingType.UP_DOWN:
            if size == width and size == height:
                return width, height, False

            if height == width:
                return size, size, True

        elif scaling == ScalingType.UP:
            if size <= width and size <= height:
                return width, height, False

        elif scaling == ScalingType.DOWN:
            if size >= width and size >= height:
                return width, height, False

        else:
            raise ValueError(f"Unknown scaling type: {scaling}")

        if height > width:
            ratio = height / float(width)
            return math.ceil(size / ratio), size, True

        ratio = width / float(height)
        return size, math.ceil(size / ratio), True

    @classmethod
    def scale(
        cls, pixbuf: GdkPixbuf.Pixbuf, size: int, scaling: ScalingType
    ) -> GdkPixbuf.Pixbuf:
        width = pixbuf.get_width()
        height = pixbuf.get_height()
        width, height, scaling_needed = cls._scale_with_ratio(
            size, width, height, scaling
        )
        pixbuf_ = pixbuf
        if scaling_needed:
            pixbuf_ = pixbuf.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)
            assert pixbuf_ is not None
        return pixbuf_


class PillowLoader:
    name = "pillow"

    @staticmethod
    def is_available() -> bool:
        return True

    @classmethod
    def get_mime_types(cls) -> set[str]:
        pil_mime_types: set[str] = set()

        PIL.Image.init()
        for mime_type in PIL.Image.MIME.values():
            pil_mime_types.add(mime_type.lower())

        return set(
            filter(lambda mime_type: mime_type.startswith("image"), pil_mime_types)
        )

    @staticmethod
    def load_native(
        file: Path | BytesIO | bytes, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> PIL.Image.Image:
        if isinstance(file, bytes):
            file = BytesIO(file)

        # The context manager makes sure that the pointer to the file is removed
        # See https://pillow.readthedocs.io/en/stable/reference/open_files.html#file-handling
        try:
            with PIL.Image.open(file) as image:
                if image.width * image.height > max_image_pixels:
                    raise ImageTooLarge(
                        f"Image too large: {image.width}x{image.height}"
                    )
                image.load()
        except PIL.UnidentifiedImageError:
            raise UnknownImageFormat

        except PIL.Image.DecompressionBombError:
            raise ImageTooLarge("Decompression Bomb")

        return cast(PIL.Image.Image, image)

    def load_pixbuf(
        self, file: Path | bytes, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> GdkPixbuf.Pixbuf:
        image = self.load_native(file, max_image_pixels=max_image_pixels)
        image = self.apply_embedded_orientation(image)
        return self.to_pixbuf(image, has_alpha=True)

    def apply_embedded_orientation(self, image: PIL.Image.Image) -> PIL.Image.Image:
        image_orientation = self._get_image_orientation(image)
        if image_orientation != 0:
            image = image.rotate(image_orientation, expand=True)
        return image

    def _get_image_orientation(self, image: PIL.Image.Image) -> int:
        exif = image.getexif()
        exif_orientation_code = 274
        orientation = exif.get(exif_orientation_code, 1)
        degrees = {1: 0, 3: 180, 6: 270, 8: 90}.get(orientation, 0)

        return degrees

    @classmethod
    def to_pixbuf(
        cls, image: PIL.Image.Image, *, has_alpha: bool, rowstride: int = 4
    ) -> GdkPixbuf.Pixbuf:
        width, height = image.size
        image = image.convert("RGBA" if has_alpha else "RGB")
        return GdkPixbuf.Pixbuf.new_from_bytes(
            GLib.Bytes.new(image.tobytes()),
            GdkPixbuf.Colorspace.RGB,
            has_alpha,
            8,
            width,
            height,
            width * rowstride,
        )

    @classmethod
    def image_size(cls, image_path: Path) -> tuple[int, int]:
        try:
            with PIL.Image.open(image_path) as image:
                return image.size
        except Exception:
            log.warning(
                "Could not determine image size for %s", image_path, exc_info=True
            )
            return 0, 0

    @classmethod
    def is_image_animated(cls, image_path: Path) -> bool:
        try:
            with PIL.Image.open(image_path) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ImageTooLarge(
                        f"Image too large: {image.width}x{image.height}"
                    )

                n_frames: int = getattr(image, "n_frames", 1)
                return getattr(image, "is_animated", False) and n_frames > 1
        except Exception:
            log.warning(
                "Could not determine if image is animated: %s",
                image_path,
                exc_info=True,
            )
            return False

    @classmethod
    def extract_frames(
        cls, path: Path, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> list[tuple[bytes, int]]:
        with PIL.Image.open(path) as image:
            n_frames: int = getattr(image, "n_frames", 1)

            frames: list[tuple[bytes, int]] = []
            for i in range(n_frames):
                image.seek(i)
                frame = image.copy()
                if frame.width * frame.height > max_image_pixels:
                    raise ImageTooLarge(
                        f"Image too large: {frame.width}x{frame.height}"
                    )

                with io.BytesIO() as byte_io:
                    frame.save(
                        byte_io,
                        format="WEBP",
                        lossless=False,
                        method=0,
                        exact=False,
                        quality=50,
                        alpha_quality=50,
                    )
                    frame_bytes = byte_io.getvalue()
                duration_ms = int(frame.info.get("duration", 100))
                frames.append((frame_bytes, duration_ms))
                del frame

        return frames


class GlycinLoader:
    name = "glycin"

    def is_available(self) -> bool:
        return "GlyGtk4" in globals()

    @classmethod
    def get_mime_types(cls) -> set[str]:
        return set(Gly.Loader.get_mime_types())

    @staticmethod
    def load_native(
        file: Path | bytes, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> Gdk.Texture:

        if isinstance(file, bytes):
            loader = Gly.Loader(bytes=GLib.Bytes(file))
        else:
            loader = Gly.Loader(file=Gio.File.new_for_path(str(file)))

        try:
            image = loader.load()
        except GLib.Error as error:
            if error.matches(
                Gly.loader_error_quark(), Gly.LoaderError.UNKNOWN_IMAGE_FORMAT
            ):
                raise UnknownImageFormat
            raise

        width = image.get_width()
        height = image.get_height()
        if width * height > max_image_pixels:
            raise ImageTooLarge(f"Image too large: {width}x{height}")

        frame = image.next_frame()
        return GlyGtk4.frame_get_texture(frame)

    def load_pixbuf(
        self, file: Path | bytes, *, max_image_pixels: int = MAX_IMAGE_PIXELS
    ) -> GdkPixbuf.Pixbuf:
        texture = self.load_native(file, max_image_pixels=max_image_pixels)
        pixbuf = Gdk.pixbuf_get_from_texture(texture)
        assert pixbuf is not None
        pixbuf = pixbuf.apply_embedded_orientation()
        assert pixbuf is not None
        return pixbuf


_LOADERS = [
    PillowLoader(),
    GlycinLoader(),
    PixbufLoader(),
]


def should_send_as_jpeg(png_size: int, jpeg_size: int) -> bool:
    # Photos are much smaller as JPEG. Screenshots and graphics are often
    # smaller as PNG, and would get JPEG artifacts.
    return jpeg_size * 2 <= png_size


def encode_image(
    data: bytes, width: int, height: int, stride: int
) -> tuple[bytes, str]:
    """Encodes 8-bit RGBA pixels (not premultiplied) for sending.

    Images with transparency are encoded as PNG. Opaque images are encoded
    as JPEG if that at least halves the size, otherwise as PNG.

    Runs in a worker thread, so it must not use GTK.
    """
    image = PIL.Image.frombuffer(
        "RGBA", (width, height), data, "raw", "RGBA", stride, 1
    )

    png = BytesIO()
    image.save(png, format="PNG")
    if image.getchannel("A").getextrema() != (255, 255):
        return png.getvalue(), "image/png"

    jpeg = BytesIO()
    image.convert("RGB").save(jpeg, format="JPEG", quality=90)
    if should_send_as_jpeg(png.tell(), jpeg.tell()):
        return jpeg.getvalue(), "image/jpeg"

    return png.getvalue(), "image/png"
