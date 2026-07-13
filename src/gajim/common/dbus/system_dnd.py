# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import logging
import sys

from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject

from gajim.common import app
from gajim.common.events import DndChanged
from gajim.common.util.classes import Singleton

log = logging.getLogger("gajim.c.dbus.system_dnd")

# This is currently only a KDE extension to org.freedesktop.Notifications


class DoNotDisturbListener(metaclass=Singleton):
    def __init__(self) -> None:
        self._inhibited = False
        self._supported = False

        if sys.platform in ("win32", "darwin"):
            return

        try:
            Gio.DBusProxy.new_for_bus(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                None,
                self._on_proxy_ready,
            )
        except GLib.Error as error:
            log.info("Notifications service not found: %s", error)
            return

    @property
    def inhibited(self) -> bool:
        if not app.settings.get("auto_dnd"):
            return False
        return self._inhibited

    def is_supported(self) -> bool:
        return self._supported

    def _on_proxy_ready(self, _source: GObject.Object, result: Gio.AsyncResult) -> None:
        try:
            self._dbus_proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error as error:
            log.info("Notifications service not found: %s", error)
            return

        self._dbus_proxy.call(
            "GetCapabilities",
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            1000,  # 1 second timeout
            None,
            self._on_caps_result,
        )

    def _on_caps_result(self, _source: GObject.Object, result: Gio.AsyncResult) -> None:
        try:
            value = self._dbus_proxy.call_finish(result)
        except GLib.Error as error:
            log.warning("Failed to read capabilities: %s", error.message)
            return

        (capabilities,) = value.unpack()
        if "inhibitions" not in capabilities:
            log.info("DND not supported by notification service: %s", capabilities)
            return

        variant = self._dbus_proxy.get_cached_property("Inhibited")
        if variant is None:
            log.warning("Unable to read 'Inhibited' property")
            return

        self._supported = True

        inhibited = variant.unpack()
        log.info("Received property 'Inhibited=%s'", inhibited)
        if inhibited != self._inhibited:
            self._emit(inhibited)

        self._dbus_proxy.connect(
            "g-properties-changed", self._signal_properties_changed
        )

    def _signal_properties_changed(
        self,
        _proxy: Gio.DBusProxy,
        changed_properties: GLib.Variant,
        _invalidated_properties: list[str],
    ) -> None:

        properties: dict[str, bool] = changed_properties.unpack()
        if value := properties.get("Inhibited"):
            log.info("Inhibited changed to %s", value)
            self._emit(value)

    def _emit(self, inhibited: bool) -> None:
        self._inhibited = inhibited
        if app.settings.get("auto_dnd"):
            app.ged.raise_event(DndChanged(inhibited=inhibited))
