"""Resource ownership and absolute deadlines shared by routing and fallback."""

import asyncio
import logging
import math
import sys
import time
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Iterator,
)
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from inspect import CO_COROUTINE
from types import FunctionType, MethodType
from typing import Any, Optional, TypeVar

from .exceptions import ProviderTimeoutError

_T = TypeVar("_T")
_CLOCK_RESOLUTION = time.get_clock_info("monotonic").resolution
logger = logging.getLogger("ask_ai")


def deadline_from(now: float, seconds: float) -> float:
    """Keep a rounded absolute deadline within the caller's time budget."""
    deadline = now + seconds
    if deadline - now > seconds:
        return math.nextafter(deadline, now)
    return deadline


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise ProviderTimeoutError("Total request deadline exceeded.")
    return seconds


def check_deadline(deadline: Optional[float]) -> None:
    if deadline is not None:
        remaining(deadline)


async def before_redispatch() -> None:
    """Deliver queued cancellation even when the previous adapter never suspended."""
    await asyncio.sleep(0)


async def await_before(start: Callable[[], Awaitable[_T]], deadline: Optional[float]) -> _T:
    """Start only while time remains. Await cancellation and reject a late result."""
    if deadline is None:
        return await start()
    # asyncio timers can run one clock tick early (about 16 ms on some Windows
    # hosts). Pad only the cancellation timer. The result cutoff stays exact.
    seconds = remaining(deadline) + _CLOCK_RESOLUTION
    try:
        if sys.version_info >= (3, 11):
            # Keep successive reads of an async iterator in the consumer's task.
            async with asyncio.timeout(seconds):
                result = await start()
        else:
            result = await asyncio.wait_for(start(), timeout=seconds)
    except asyncio.TimeoutError as exc:
        if time.monotonic() < deadline:
            raise
        raise ProviderTimeoutError("Total request deadline exceeded.") from exc
    check_deadline(deadline)
    return result


async def close_async_resource(resource: Any) -> bool:
    """Return whether the resource supplied a callable cleanup method."""
    close = getattr(resource, "aclose", None)
    if not callable(close):
        close = getattr(resource, "close", None)
    if not callable(close):
        return False
    result = close()
    if hasattr(result, "__await__"):
        await result
    return True


def safe_close(resource: Any) -> None:
    try:
        close = getattr(resource, "close", None)
        if callable(close):
            close()
    except Exception as exc:
        _close_warning(resource, exc)


async def safe_aclose(resource: Any, *, fallback: Any = None) -> None:
    try:
        if await close_async_resource(resource):
            return
        if fallback is not None and fallback is not resource:
            resource = fallback
            await close_async_resource(resource)
    except Exception as exc:
        _close_warning(resource, exc)


def iter_before(
    stream: Iterable[_T], deadline: Optional[float], *, client: object
) -> Generator[_T, None, None]:
    iterator = iter(stream)
    try:
        while True:
            check_deadline(deadline)
            try:
                item = next(iterator)
            except StopIteration:
                check_deadline(deadline)
                return
            check_deadline(deadline)
            yield item
    finally:
        if iterator is not client:
            safe_close(iterator)


def open_async_stream(factory: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Reject native coroutine methods before they create an unowned coroutine."""
    # A marked sync factory can return a valid iterable. Do not unwrap decorators,
    # await a result, or close an invalid result that another task may own.
    func: Any = factory
    while type(func) is partial:
        func = func.func
    if type(func) is MethodType:
        func = func.__func__
    if type(func) is FunctionType and func.__code__.co_flags & CO_COROUTINE:
        raise TypeError("An async stream must return an async iterator directly. Use yield in async def.")
    return factory(*args, **kwargs)


async def aiter_before(
    stream: AsyncIterable[_T], deadline: Optional[float], *, client: object
) -> AsyncGenerator[_T, None]:
    iterator = aiter(stream)
    try:
        while True:
            try:
                item = await await_before(lambda: anext(iterator), deadline)
            except StopAsyncIteration:
                check_deadline(deadline)
                return
            yield item
    finally:
        # The caller or fallback context owns the client, even if it is its own iterator.
        if iterator is not client:
            await safe_aclose(iterator)


def _close_warning(client: Any, exc: Exception) -> None:
    # Cleanup is outside retry policy. A close failure must never replay a paid request.
    logger.warning("Could not close %s: %s", type(client).__name__, type(exc).__name__)


@contextmanager
def fallback_client(provider: Any) -> Iterator[Any]:
    """Own instances constructed from classes. Borrow caller-supplied objects."""
    if not isinstance(provider, type):
        yield provider
        return
    client = provider()
    try:
        yield client
    finally:
        safe_close(client)


@asynccontextmanager
async def async_fallback_client(provider: Any) -> AsyncIterator[Any]:
    if not isinstance(provider, type):
        yield provider
        return
    client = provider()
    try:
        yield client
    finally:
        await safe_aclose(client)
