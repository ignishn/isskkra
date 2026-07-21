from typing import Awaitable, Callable

from app.core.model.event import StreamEvent

Action = Callable[[StreamEvent], Awaitable[StreamEvent | None]]
