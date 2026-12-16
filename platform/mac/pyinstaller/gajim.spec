# -*- mode: python -*-

# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from pathlib import Path
import subprocess
import typing

if typing.TYPE_CHECKING:
    from PyInstaller.building.api import EXE, PYZ, COLLECT
    from PyInstaller.building.build_main import Analysis
    from PyInstaller.building.osx import BUNDLE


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
    "wavenc",
    "wavparse",
    "webp",
    "ximagesrc",
]


CWD = Path.cwd().resolve()

# libenchant loads its spell checking providers from <prefix>/lib/enchant-2,
# launch.py points the prefix to the app bundle. Only the AppleSpell provider
# is bundled, it uses the dictionaries of macOS.
ENCHANT_PREFIX = subprocess.check_output(
    ["brew", "--prefix", "enchant"], text=True
).strip()
enchant_providers = [
    (f"{ENCHANT_PREFIX}/lib/enchant-2/enchant_applespell.so", "lib/enchant-2"),
]


a = Analysis(
    ["launch.py"],
    binaries=enchant_providers,
    datas=[  # typos: ignore
        (f"{CWD}/src/gajim/data", "gajim/data"),
    ],
    # Exclude this pillow module, because it pulls in a harfbuzz lib build
    # without GLib support which crashes Gtk
    excludes=["PIL._imagingft"],
    hooksconfig={
        "gi": {
            "module-versions": {"Gtk": "4.0", "GtkSource": "5"},
        },
        "gstreamer": {
            "include_plugins": gst_include_plugins,
        },
    },
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [("O", None, "OPTION")],
    console=False,
    debug=False,
    exclude_binaries=True,
    name="Gajim",
    strip=False,
    upx=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,  # typos: ignore
    name="app",
    strip=False,
    upx=False,
)

app = BUNDLE(
    coll,
    name="Gajim.app",
    icon="Gajim.icns",
    info_plist={
        "CFBundleDisplayName": "Gajim",
        "NSHighResolutionCapable": True,
        "CFBundleURLTypes": [
            {"CFBundleURLName": "XMPP URI", "CFBundleURLSchemes": ["xmpp"]}
        ],
        "NSMicrophoneUsageDescription": "Gajim uses the microphone to record voice messages.",
    },
    bundle_identifier="org.gajim.gajim",
)
