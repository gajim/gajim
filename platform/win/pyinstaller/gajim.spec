# -*- mode: python ; coding: utf-8 -*-

# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import typing

import subprocess
from pathlib import Path

if typing.TYPE_CHECKING:
    from PyInstaller.building.api import COLLECT
    from PyInstaller.building.api import EXE
    from PyInstaller.building.api import PYZ
    from PyInstaller.building.build_main import Analysis


gst_include_plugins = [
    "app",
    "applemedia",
    "audioconvert",
    "audiofx",
    "audioparsers",
    "audioresample",
    "audiotestsrc",
    "autodetect",
    "base",
    "coreelements",
    "faad",
    "flac",
    "gtk4",
    "id3demux",
    "isomp4",
    "level",
    "matroska",
    "mpg123",
    "ogg",
    "opengl",
    "opus",
    "osxaudio",
    "playback",
    "png",
    "typefindfunctions",
    "videoconvertscale",
    "videofilter",
    "videoparsersbad",
    "videotestsrc",
    "volume",
    "vpx",
    "wasapi",
    "wavenc",
    "wavparse",
    "webp",
    "ximagesrc",
]


CWD = Path.cwd().resolve()
UCRT64_DIR = subprocess.check_output(
    ["cygpath", "-w", os.environ["MSYSTEM_PREFIX"]], text=True
).strip()  # type: ignore


a = Analysis(
    ["launch.py"],
    datas=[  # typos: ignore
        (f"{CWD}/src/gajim/data", "gajim/data"),
        (f"{UCRT64_DIR}/lib/enchant-2/enchant_hunspell.dll", "lib/enchant-2"),
        (f"{UCRT64_DIR}/share/enchant-2", "share/enchant-2"),
        (f"{UCRT64_DIR}/share/hunspell", "share/hunspell"),
    ],
    hooksconfig={
        "gi": {
            "module-versions": {"Gtk": "4.0", "GtkSource": "5"},
        },
        "gstreamer": {
            "include_plugins": gst_include_plugins,
        },
    },
    noarchive=False,  # Pack gajim package into .exe
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [("O", None, "OPTION")],
    console=False,
    debug=False,
    disable_windowed_traceback=False,
    exclude_binaries=True,
    icon="gajim.ico",
    name="Gajim",
    strip=False,
    upx=False,
    version="version.txt",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,  # typos: ignore
    name="dist",
    strip=False,
    upx=False,
)
