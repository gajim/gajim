from pywayland.dispatcher import Dispatcher
from pywayland.protocol.wayland import WlSeatProxy

class ExtIdleNotificationV1: ...

class ExtIdleNotificationV1Proxy:
    dispatcher: Dispatcher
    def destroy(self) -> None: ...

class ExtIdleNotifierV1: ...

class ExtIdleNotifierV1Proxy:
    dispatcher: Dispatcher
    def destroy(self) -> None: ...
    def get_idle_notification(
        self, timeout: int, seat: WlSeatProxy
    ) -> ExtIdleNotificationV1Proxy: ...
    def get_input_idle_notification(
        self, timeout: int, seat: WlSeatProxy
    ) -> ExtIdleNotificationV1Proxy: ...
