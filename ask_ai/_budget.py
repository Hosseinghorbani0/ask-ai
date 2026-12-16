"""Per-call accounting. No state is kept on a provider or shared between requests."""

import time
from typing import Optional

from .exceptions import ProviderError, ProviderTimeoutError


def count(value: int, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        requirement = "a positive integer" if minimum else "non-negative"
        raise ValueError(f"{name} must be {requirement}.")
    return value


class RequestBudget:
    """Charge before dispatch, including the second call of a schema fallback."""

    def __init__(self, limit: int, parent: Optional["RequestBudget"] = None):
        self.remaining = count(limit, "max_attempts", 1)
        self.parent = parent
        self.deadline: Optional[float] = None

    @property
    def available(self) -> bool:
        return self.remaining > 0 and (self.parent is None or self.parent.available)

    def charge(self) -> Optional[float]:
        if not self.available:
            raise ProviderError("Request attempt budget exhausted.")
        remaining = None
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderTimeoutError("Total request deadline exceeded.")
        if self.parent is not None:
            self.parent.charge()
        self.remaining -= 1
        return remaining
