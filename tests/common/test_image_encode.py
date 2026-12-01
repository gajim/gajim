# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from io import BytesIO
from unittest import mock

import PIL.Image

from gajim.common.util.image import encode_image
from gajim.common.util.image import should_send_as_jpeg


def _pixels(width: int, height: int, pixel: bytes, padding: int = 0) -> bytes:
    row = pixel * width + b"\x00" * padding
    return row * height


class EncodeImageTest(unittest.TestCase):
    def test_transparent_image_is_png(self) -> None:
        data, mime_type = encode_image(
            _pixels(64, 64, b"\x10\x20\x30\x80"), 64, 64, 64 * 4
        )
        self.assertEqual(mime_type, "image/png")
        image = PIL.Image.open(BytesIO(data))
        self.assertEqual(image.size, (64, 64))
        self.assertEqual(image.mode, "RGBA")

    def test_opaque_image_stays_png_if_jpeg_is_not_smaller(self) -> None:
        # A single color compresses better as PNG
        data, mime_type = encode_image(
            _pixels(64, 64, b"\x10\x20\x30\xff"), 64, 64, 64 * 4
        )
        self.assertEqual(mime_type, "image/png")
        self.assertEqual(PIL.Image.open(BytesIO(data)).format, "PNG")

    def test_opaque_image_is_jpeg_if_much_smaller(self) -> None:
        with mock.patch(
            "gajim.common.util.image.should_send_as_jpeg", return_value=True
        ):
            data, mime_type = encode_image(
                _pixels(64, 64, b"\x10\x20\x30\xff"), 64, 64, 64 * 4
            )
        self.assertEqual(mime_type, "image/jpeg")
        image = PIL.Image.open(BytesIO(data))
        self.assertEqual(image.format, "JPEG")
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (64, 64))

    def test_rows_with_padding(self) -> None:
        # The stride can be larger than width * 4
        data, _mime_type = encode_image(
            _pixels(3, 2, b"\x10\x20\x30\x80", padding=4), 3, 2, 3 * 4 + 4
        )
        image = PIL.Image.open(BytesIO(data))
        self.assertEqual(image.size, (3, 2))
        self.assertEqual(image.getpixel((2, 1)), (0x10, 0x20, 0x30, 0x80))

    def test_should_send_as_jpeg(self) -> None:
        self.assertTrue(should_send_as_jpeg(6_000_000, 1_000_000))
        self.assertTrue(should_send_as_jpeg(2_000, 1_000))
        self.assertFalse(should_send_as_jpeg(1_999, 1_000))
        self.assertFalse(should_send_as_jpeg(22_000, 40_000))


if __name__ == "__main__":
    unittest.main()
