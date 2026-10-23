# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import os
import sys
from pathlib import Path

# PyInstaller's GStreamer runtime hook puts the whole bundle on
# GST_PLUGIN_PATH, so GStreamer dlopen()s every bundled library while
# scanning for plugins.
# The *_1_0 variables take precedence and are inherited by the
# multiprocessing workers, where the runtime hook runs again.

bundle_dir = Path(sys._MEIPASS)  # type: ignore
os.environ["GST_PLUGIN_PATH_1_0"] = str(bundle_dir / "gst_plugins")

if __name__ == "__main__":
    # Protect the entry point of the application because we use
    # the multiprocessing module with "spawn"

    # Enchant looks for providers under lib/enchant-2 relative to its prefix.
    # Currently there is no pyinstaller runtime hook which sets the prefix correctly.
    from ctypes import c_char_p
    from ctypes import CDLL

    set_prefix = CDLL(str(bundle_dir / "libenchant-2-2.dll")).enchant_set_prefix_dir
    set_prefix.argtypes = [c_char_p]
    set_prefix.restype = None
    set_prefix(bundle_dir.as_posix().encode("utf-8"))

    from gajim.main import run

    sys.exit(run())
