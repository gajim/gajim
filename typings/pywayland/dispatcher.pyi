from collections.abc import Callable
from typing import Any

class Dispatcher:
    def __setitem__(
        self, opcode_or_name: str | int, function: Callable[..., Any]
    ) -> None: ...
