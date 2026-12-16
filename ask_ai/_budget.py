"""Per-call dispatch accounting and isolated last-call diagnostics."""

import time
from contextvars import ContextVar
from typing import Optional
from weakref import WeakKeyDictionary

from .exceptions import ProviderError, ProviderTimeoutError


def count(value: int, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        requirement = "a positive integer" if minimum else "non-negative"
        raise ValueError(f"{name} must be {requirement}.")
    return value


class RetryDiagnostic:
    """Private last-call diagnostic, independent of request accounting.

    A context retains every ContextVar it ever sets. Use a single variable
    with weak keys, copying only on changes so child tasks stay isolated.
    """

    def get(self) -> int:
        counts = _diagnostics.get()
        return counts.get(self, 0) if counts else 0

    def set(self, value: int) -> None:
        if value == self.get():
            return
        counts = _diagnostics.get()
        updated = counts.copy() if counts else WeakKeyDictionary()
        if value:
            updated[self] = value
        else:
            updated.pop(self, None)
        _diagnostics.set(updated or None)


_diagnostics: ContextVar[Optional[WeakKeyDictionary[RetryDiagnostic, int]]] = ContextVar(
    "ask_ai_retry_counts", default=None
)


class RequestBudget:
    """Charge before dispatch, including the second call of a schema fallback."""

    def __init__(self, limit: int, parent: Optional["RequestBudget"] = None):
        self.remaining = count(limit, "max_attempts", 1)
        self.retry_count = 0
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
