# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast
from typing import TYPE_CHECKING

import ctypes
import ctypes.util
import functools
import logging
import sys
import time

from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject

from gajim.common import app
from gajim.common.const import Display
from gajim.common.const import IdleState
from gajim.common.helpers import idle_add_once

if TYPE_CHECKING:
    from pywayland.client import Display as PyWaylandDisplay
    from pywayland.protocol.ext_idle_notify_v1 import ExtIdleNotificationV1Proxy
    from pywayland.protocol.ext_idle_notify_v1 import ExtIdleNotifierV1Proxy
    from pywayland.protocol.wayland import WlRegistryProxy
    from pywayland.protocol.wayland import WlSeatProxy

log = logging.getLogger("gajim.c.idle")


class IdleMonitorBackend(GObject.Object):
    def __init__(self):
        GObject.Object.__init__(self)

        self._poll_timeout_id: int | None = None

        self._available = False
        self._idle_time = 0
        self._force_away = False

    @GObject.Property(
        type=bool,
        default=False,
        flags=GObject.ParamFlags.READWRITE | GObject.ParamFlags.EXPLICIT_NOTIFY,
    )
    def available(self) -> bool:
        return self._available

    def set_available(self, value: bool) -> None:
        if self._available == value:
            return

        self._available = value
        if not self._available:
            self._idle_time = 0

        self.notify("available")

    @GObject.Property(
        type=int,
        default=0,
        flags=GObject.ParamFlags.READWRITE | GObject.ParamFlags.EXPLICIT_NOTIFY,
    )
    def idle_time(self) -> int:
        return self._idle_time

    def set_idle_time(self, value: int) -> None:
        self._idle_time = value
        self.notify("idle-time")

    def init(self) -> None:
        raise NotImplementedError

    def force_away(self, state: bool) -> None:
        self._force_away = state

    def is_force_away(self) -> bool:
        return self._force_away

    def run_destroy(self) -> None:
        if self._poll_timeout_id is not None:
            GLib.source_remove(self._poll_timeout_id)
            self._poll_timeout_id = None

        self.run_dispose()

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}"


class DBusBackend(IdleMonitorBackend):
    _dbus_name = ""
    _dbus_object_path = ""
    _dbus_interface_name = ""
    _dbus_idle_method = ""

    def __init__(self) -> None:
        IdleMonitorBackend.__init__(self)

        self._cancellable = Gio.Cancellable()

    def init(self) -> None:
        try:
            Gio.DBusProxy.new_for_bus(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.NONE,
                None,
                self._dbus_name,
                self._dbus_object_path,
                self._dbus_interface_name,
                self._cancellable,
                self._on_proxy_ready,
            )
        except GLib.Error as error:
            log.info("%r not found: %s", self, error)
            return

    def _on_proxy_ready(self, _source: Gio.DBusProxy, result: Gio.AsyncResult) -> None:
        try:
            self._dbus_proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error as error:
            log.info("%r not found: %s", self, error)
            return

        self._get_idle_time()

    def _get_idle_time(self) -> bool:
        self._poll_timeout_id = None

        self._dbus_proxy.call(
            self._dbus_idle_method,
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            1000,  # 1 second timeout
            self._cancellable,
            self._on_idle_time_result,
        )
        return GLib.SOURCE_REMOVE

    def _on_idle_time_result(
        self, source: Gio.DBusProxy, result: Gio.AsyncResult
    ) -> None:
        try:
            value = source.call_finish(result)
        except GLib.Error as error:
            log.info("%s failed: %s", self._dbus_idle_method, error)
            self.set_available(False)
            return

        (idle_time_ms,) = value.unpack()
        idle_time_s = 0 if idle_time_ms <= 0 else idle_time_ms // 1000

        self.set_available(True)
        self.set_idle_time(idle_time_s)

        self._poll_timeout_id = GLib.timeout_add_seconds(2, self._get_idle_time)

    def run_destroy(self) -> None:
        IdleMonitorBackend.run_destroy(self)

        self._cancellable.cancel()
        if hasattr(self, "_dbus_proxy"):
            del self._dbus_proxy


class GnomeMutter(DBusBackend):
    _dbus_name = "org.gnome.Mutter.IdleMonitor"
    _dbus_object_path = "/org/gnome/Mutter/IdleMonitor/Core"
    _dbus_interface_name = "org.gnome.Mutter.IdleMonitor"
    _dbus_idle_method = "GetIdletime"


class Freedesktop(DBusBackend):
    _dbus_name = "org.freedesktop.ScreenSaver"
    _dbus_object_path = "/org/freedesktop/ScreenSaver"
    _dbus_interface_name = "org.freedesktop.ScreenSaver"
    _dbus_idle_method = "GetSessionIdleTime"


class Xss(IdleMonitorBackend):
    def init(self) -> None:
        try:
            self._init()
        except Exception as error:
            log.info("Unable to init Xss backend: %s", error)

    def _init(self) -> None:
        class XScreenSaverInfo(ctypes.Structure):
            _fields_ = [
                ("window", ctypes.c_ulong),
                ("state", ctypes.c_int),
                ("kind", ctypes.c_int),
                ("til_or_since", ctypes.c_ulong),
                ("idle", ctypes.c_ulong),
                ("eventMask", ctypes.c_ulong),
            ]

        XScreenSaverInfo_p = ctypes.POINTER(XScreenSaverInfo)

        display_p = ctypes.c_void_p
        xid = ctypes.c_ulong
        c_int_p = ctypes.POINTER(ctypes.c_int)

        lib_x11_path = ctypes.util.find_library("X11")
        if lib_x11_path is None:
            raise OSError("libX11 could not be found.")

        lib_x11 = ctypes.cdll.LoadLibrary(lib_x11_path)
        lib_x11.XOpenDisplay.restype = display_p
        lib_x11.XOpenDisplay.argtypes = (ctypes.c_char_p,)
        lib_x11.XDefaultRootWindow.restype = xid
        lib_x11.XDefaultRootWindow.argtypes = (display_p,)

        lib_xss_path = ctypes.util.find_library("Xss")
        if lib_xss_path is None:
            raise OSError("libXss could not be found.")

        self._lib_xss = ctypes.cdll.LoadLibrary(lib_xss_path)
        self._lib_xss.XScreenSaverQueryExtension.argtypes = (
            display_p,
            c_int_p,
            c_int_p,
        )
        self._lib_xss.XScreenSaverAllocInfo.restype = XScreenSaverInfo_p
        self._lib_xss.XScreenSaverQueryInfo.argtypes = (
            display_p,
            xid,
            XScreenSaverInfo_p,
        )

        self._dpy_p = lib_x11.XOpenDisplay(None)
        if self._dpy_p is None:
            raise OSError("Could not open X Display.")

        _event_basep = ctypes.c_int()
        _error_basep = ctypes.c_int()
        extension = self._lib_xss.XScreenSaverQueryExtension(
            self._dpy_p, ctypes.byref(_event_basep), ctypes.byref(_error_basep)
        )
        if extension == 0:
            raise OSError("XScreenSaver Extension not available on display.")

        self._xss_info_p = self._lib_xss.XScreenSaverAllocInfo()
        if self._xss_info_p is None:
            raise OSError("XScreenSaverAllocInfo: Out of Memory.")

        self.root_window = lib_x11.XDefaultRootWindow(self._dpy_p)

        idle_add_once(self.set_available, True)
        self._poll_timeout_id = GLib.timeout_add_seconds(2, self._get_idle_time)

    def _get_idle_time(self) -> bool:
        info = self._lib_xss.XScreenSaverQueryInfo(
            self._dpy_p, self.root_window, self._xss_info_p
        )
        idle_time = 0 if info <= 0 else self._xss_info_p.contents.idle // 1000
        self.set_idle_time(idle_time)

        return GLib.SOURCE_CONTINUE


class WaylandIdleNotify(IdleMonitorBackend):
    """
    Idle time via the ext-idle-notify-v1 Wayland protocol.

    Used on compositors which do not offer the idle time via D-Bus,
    e.g. KDE Plasma (KWin), sway, Hyprland, niri, ...

    For every seat the compositor sends "idled" once the user has been
    inactive for _NOTIFY_TIMEOUT_MS and "resumed" on the next input. The user
    is idle if all seats are idle.
    """

    _NOTIFY_TIMEOUT_MS = 5000

    def __init__(self):
        IdleMonitorBackend.__init__(self)

        self._io_watch_id: int | None = None
        self._channel: GLib.IOChannel | None = None
        self._display: PyWaylandDisplay | None = None

        self._notifier: ExtIdleNotifierV1Proxy | None = None
        self._notifier_name = 0
        self._notifier_version = 0
        self._seats: dict[int, WlSeatProxy] = {}
        self._notifications: dict[int, ExtIdleNotificationV1Proxy] = {}
        self._idle_since: dict[int, float | None] = {}

    def init(self) -> None:
        try:
            self._init()
        except Exception as error:
            log.info("Unable to init wayland backend: %s", error)
            self._disconnect()

    def _init(self) -> None:
        from pywayland.client import Display as PyWaylandDisplay

        self._display = PyWaylandDisplay()
        self._display.connect()

        self._registry = self._display.get_registry()
        self._registry.dispatcher["global"] = self._on_global
        self._registry.dispatcher["global_remove"] = self._on_global_remove
        self._display.roundtrip()

        if self._notifier is None:
            raise OSError("Compositor does not support ext-idle-notify-v1")

        # Send the requests, the events are dispatched by the watch below
        self._display.flush()

        self._channel = GLib.IOChannel.unix_new(self._display.get_fd())
        self._io_watch_id = GLib.io_add_watch(
            self._channel,
            GLib.PRIORITY_DEFAULT,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
            self._on_socket_event,
        )

        idle_add_once(self.set_available, True)
        self._poll_timeout_id = GLib.timeout_add_seconds(2, self._get_idle_time)

    def _on_global(
        self, registry: WlRegistryProxy, name: int, interface: str, version: int
    ) -> None:
        from pywayland.protocol.ext_idle_notify_v1 import ExtIdleNotifierV1
        from pywayland.protocol.wayland import WlSeat

        log.debug(
            "New interface: (name=%s, interface=%s, version=%s)",
            name,
            interface,
            version,
        )

        if interface == "wl_seat":
            self._seats[name] = registry.bind(name, WlSeat, 1)
            self._add_notification(name)

        elif interface == "ext_idle_notifier_v1" and self._notifier is None:
            self._notifier_name = name
            self._notifier_version = min(version, 2)
            self._notifier = registry.bind(
                name, ExtIdleNotifierV1, self._notifier_version
            )
            log.debug("Using ext_idle_notifier_v1 version %s", self._notifier_version)
            for seat_name in self._seats:
                self._add_notification(seat_name)

    def _on_global_remove(self, _registry: WlRegistryProxy, name: int) -> None:
        log.debug("Remove interface: name=%s", name)

        if name in self._seats:
            self._remove_notification(name)
            del self._seats[name]

        elif self._notifier is not None and name == self._notifier_name:
            for seat_name in list(self._notifications):
                self._remove_notification(seat_name)
            self._notifier.destroy()
            self._notifier = None

    def _add_notification(self, seat_name: int) -> None:
        if self._notifier is None:
            return

        seat = self._seats[seat_name]
        # Version 2 ignores idle inhibitors (e.g. video players) and only
        # looks at user input, which matches the other idle monitors
        if self._notifier_version >= 2:
            notification = self._notifier.get_input_idle_notification(
                self._NOTIFY_TIMEOUT_MS, seat
            )
        else:
            notification = self._notifier.get_idle_notification(
                self._NOTIFY_TIMEOUT_MS, seat
            )
        notification.dispatcher["idled"] = functools.partial(self._on_idled, seat_name)
        notification.dispatcher["resumed"] = functools.partial(
            self._on_resumed, seat_name
        )
        self._notifications[seat_name] = notification
        self._idle_since[seat_name] = None

    def _remove_notification(self, seat_name: int) -> None:
        notification = self._notifications.pop(seat_name, None)
        if notification is not None:
            notification.destroy()
        self._idle_since.pop(seat_name, None)

    def _on_idled(
        self, seat_name: int, _notification: ExtIdleNotificationV1Proxy
    ) -> None:
        self._idle_since[seat_name] = time.monotonic() - self._NOTIFY_TIMEOUT_MS / 1000
        log.debug("Wayland compositor reports seat %s as idle", seat_name)

    def _on_resumed(
        self, seat_name: int, _notification: ExtIdleNotificationV1Proxy
    ) -> None:
        self._idle_since[seat_name] = None
        log.debug("Wayland compositor reports activity on seat %s", seat_name)

    def _on_socket_event(
        self, _channel: GLib.IOChannel, condition: GLib.IOCondition
    ) -> bool:
        log.debug("Wayland socket event: %s", condition)
        assert self._display is not None
        try:
            if condition & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
                raise RuntimeError(f"socket condition {condition}")
            self._display.dispatch(block=True)
        except RuntimeError as error:
            log.warning("Wayland connection lost, idle detection stopped: %s", error)
            self.set_available(False)
            self._io_watch_id = None
            self.run_destroy()
            return GLib.SOURCE_REMOVE

        self._display.flush()
        return GLib.SOURCE_CONTINUE

    def _get_idle_time(self) -> bool:
        idle_since = list(self._idle_since.values())
        if not idle_since or None in idle_since:
            idle_time = 0
        else:
            idle_time = int(time.monotonic() - max(cast(list[float], idle_since)))

        self.set_idle_time(idle_time)
        return GLib.SOURCE_CONTINUE

    def _disconnect(self) -> None:
        # Destroy all proxies before the display, explicitly. Otherwise they
        # are freed by the garbage collector in random order, and a proxy
        # freed after its display crashes in wl_proxy_destroy().
        if self._io_watch_id is not None:
            GLib.source_remove(self._io_watch_id)
            self._io_watch_id = None

        # Don't close the channel: the fd belongs to libwayland, which closes
        # it on disconnect
        self._channel = None

        if self._display is not None:
            self._display.disconnect()
            self._display = None

        self._notifier = None
        self._seats.clear()
        self._notifications.clear()
        self._idle_since.clear()

    def run_destroy(self) -> None:
        IdleMonitorBackend.run_destroy(self)
        self._disconnect()


class Windows(IdleMonitorBackend):
    def init(self) -> None:
        try:
            self._init()
        except Exception as error:
            log.info("Unable to init Windows backend: %s", error)

    def _init(self) -> None:
        self._OpenInputDesktop = ctypes.windll.user32.OpenInputDesktop
        self._CloseDesktop = ctypes.windll.user32.CloseDesktop
        self._SystemParametersInfo = ctypes.windll.user32.SystemParametersInfoW
        self._GetTickCount = ctypes.windll.kernel32.GetTickCount
        self._GetLastInputInfo = ctypes.windll.user32.GetLastInputInfo

        self._locked_time = None

        class LastInputInfo(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        self._lastInputInfo = LastInputInfo()
        self._lastInputInfo.cbSize = ctypes.sizeof(self._lastInputInfo)

        idle_add_once(self.set_available, True)
        self._poll_timeout_id = GLib.timeout_add_seconds(2, self._get_idle_time)

    def _get_idle_time(self) -> bool:
        self._GetLastInputInfo(ctypes.byref(self._lastInputInfo))
        idle_time = int(self._GetTickCount() - self._lastInputInfo.dwTime) // 1000
        self.set_idle_time(idle_time)
        return GLib.SOURCE_CONTINUE

    def force_away(self, state: bool) -> None:
        raise NotImplementedError

    def is_force_away(self) -> bool:
        # Check if Screen Saver is running
        # 0x72 is SPI_GETSCREENSAVERRUNNING
        saver_running = ctypes.c_int(0)
        info = self._SystemParametersInfo(0x72, 0, ctypes.byref(saver_running), 0)
        if info and saver_running.value:
            return True

        # Check if Screen is locked
        # Also a UAC prompt counts as locked
        # So just return True if we are more than 10 seconds locked
        desk = self._OpenInputDesktop(0, False, 0)
        unlocked = bool(desk)
        self._CloseDesktop(desk)

        if unlocked:
            self._locked_time = None
            return False

        if self._locked_time is None:
            self._locked_time = time.time()
            return False

        threshold = time.time() - 10
        return threshold > self._locked_time


class IdleMonitorManager(GObject.Object):
    __gsignals__ = {
        "state-changed": (
            GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.ACTION,
            None,
            (),
        )
    }

    def __init__(self, *args: object, **kwargs: object) -> None:
        GObject.Object.__init__(self)

        self._backends: list[IdleMonitorBackend] = []
        self._chosen_backend: IdleMonitorBackend | None = None

        self._state = IdleState.AWAKE
        self._idle_time = 0
        self._away_interval = 10 * 60
        self._xa_interval = 10 * 60

    def init(self) -> None:
        self._init_backends()

        app.settings.connect_signal("autoawaytime", self._on_settings_changed)
        app.settings.connect_signal("autoxatime", self._on_settings_changed)
        self._on_settings_changed()

    def _init_backends(self) -> None:
        log.info("Init backends")
        if sys.platform == "darwin":
            log.info("No backends available for macOS")
            return

        if sys.platform == "win32":
            self._backends = [Windows()]

        else:
            self._backends = [
                GnomeMutter(),
                Freedesktop(),
            ]

            if app.is_display(Display.WAYLAND):
                self._backends.append(WaylandIdleNotify())
            else:
                self._backends.append(Xss())

        for backend in self._backends:
            log.info("Init backend: %s", backend)
            backend.connect("notify::available", self._on_backend_available)
            backend.connect("notify::idle-time", self._on_backend_idle_time)
            backend.init()

    def _on_backend_available(
        self, backend: IdleMonitorBackend, _param: GObject.ParamSpec
    ) -> None:
        available = backend.get_property("available")
        log.info("Received available=%s from %s", available, backend)

        if self._chosen_backend is None:
            if available:
                self._chosen_backend = backend
                log.info("Choose backend: %s", backend)

                self._backends.remove(backend)
                for backend_ in self._backends:
                    backend_.run_destroy()
                self._backends.clear()

        if self._chosen_backend is not backend:
            log.warning(
                "Received available change from not active backend: %s", backend
            )
            return

        if not available:
            log.warning("Backend %s has become unavailable")
            self._state = IdleState.AWAKE
            self._idle_time = 0
            return

    def _on_backend_idle_time(
        self, backend: IdleMonitorBackend, _param: GObject.ParamSpec
    ) -> None:
        if self._chosen_backend is not backend:
            log.warning("Received idle time from not active backend: %s", backend)
            return

        self._idle_time = backend.get_property("idle-time")

        # log.debug("Received idle_time=%s", self._idle_time)

        assert self._chosen_backend is not None
        if self._chosen_backend.is_force_away():
            log.info("Forced Away: Screensaver or Locked Screen")
            self._set_state(IdleState.XA)
            return

        # xa is stronger than away so check for xa first
        if self._idle_time > self._xa_interval:
            self._set_state(IdleState.XA)
        elif self._idle_time > self._away_interval:
            self._set_state(IdleState.AWAY)
        else:
            self._set_state(IdleState.AWAKE)

    def _on_settings_changed(self, *args: Any) -> None:
        self._away_interval = app.settings.get("autoawaytime") * 60
        self._xa_interval = app.settings.get("autoxatime") * 60
        log.info(
            "Set idle interval: away: %s, xa: %s",
            self._away_interval,
            self._xa_interval,
        )

    def force_away(self, state: bool) -> None:
        if self._chosen_backend is None:
            return

        self._chosen_backend.force_away(state)

    def is_available(self) -> bool:
        return self._chosen_backend is not None

    @property
    def state(self) -> IdleState:
        if not self.is_available():
            return IdleState.AWAKE
        return self._state

    def _set_state(self, state: IdleState) -> None:
        if self._state == state:
            return

        self._state = state
        log.info("State changed: %s", state)
        self.emit("state-changed")

    def is_xa(self) -> bool:
        return self.state == IdleState.XA

    def is_away(self) -> bool:
        return self.state == IdleState.AWAY

    def is_awake(self) -> bool:
        return self.state == IdleState.AWAKE

    def get_idle_time(self) -> int:
        return self._idle_time


IdleMonitor = IdleMonitorManager()
