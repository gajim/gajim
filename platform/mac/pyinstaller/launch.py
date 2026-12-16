#!/usr/bin/env python3

# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import os
import sys

if getattr(sys, "frozen", False):
    # PyInstaller's keeps the GStreamer registry inside the app bundle.
    # The *_1_0 variables take precedence and are inherited by the
    # multiprocessing workers, where the runtime hook runs again.
    cache_dir = os.path.expanduser("~/Library/Caches/Gajim")
    os.makedirs(cache_dir, exist_ok=True)
    os.environ["GST_REGISTRY_1_0"] = os.path.join(cache_dir, "gstreamer-registry.bin")

    # libenchant has the Homebrew path of its spell checking providers built
    # in. Point it to the providers bundled in the app (see gajim.spec).
    # This must happen before libspelling creates its provider.
    import ctypes

    bundle_dir = getattr(sys, "_MEIPASS", None)
    if isinstance(bundle_dir, str):
        try:
            enchant = ctypes.CDLL(os.path.join(bundle_dir, "libenchant-2.2.dylib"))
        except OSError:
            pass
        else:
            enchant.enchant_set_prefix_dir(bundle_dir.encode())


if __name__ == "__main__":
    # Protect the entry point of the application because we use
    # the multiprocessing module with "spawn"
    from gajim.main import run

    sys.exit(run())
