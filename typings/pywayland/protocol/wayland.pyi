from typing import Any

from pywayland.dispatcher import Dispatcher

class WlSeat: ...

class WlSeatProxy:
    dispatcher: Dispatcher

class WlRegistryProxy:
    dispatcher: Dispatcher
    def bind(self, name: int, interface: type[Any], version: int) -> Any: ...
