import asyncio
import threading
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import aclosing, asynccontextmanager, closing, contextmanager
from typing import Any, NamedTuple, Optional

from ._dispatch import await_before, check_deadline, open_async_stream, remaining
from .base import DEFAULT_RETRY_COUNT, Response
from .config import AdvancedConfig
from .exceptions import ProviderTimeoutError


class _Turn(NamedTuple):
    generation: int
    started_at: float
    config: AdvancedConfig
    deadline: Optional[float]


class ConversationSession:
    """In-memory conversation state backed by an existing provider."""

    def __init__(
        self,
        provider: Any,
        max_messages: Optional[int] = None,
        strict_options: bool = False,
        defaults: Optional[AdvancedConfig] = None,
    ):
        self.provider = provider
        self.defaults = defaults
        self.max_messages = max_messages
        self.strict_options = strict_options
        self.messages: list[dict[str, str]] = []
        self._sync_lock = threading.RLock()
        self._async_lock = asyncio.Lock()
        # Never hold the history lock across provider I/O or a yield.
        self._history_lock = threading.Lock()
        self._generation = 0

    def _trim(self) -> None:
        if self.max_messages is None or self.max_messages <= 0:
            return
        max_pair_messages = self.max_messages - (self.max_messages % 2)
        while len(self.messages) > max_pair_messages:
            del self.messages[:2]

    def clear(self) -> None:
        """Forget history and prevent in-flight turns from restoring it.

        Already started calls can still deliver their results to their callers.
        """
        with self._history_lock:
            self._generation += 1
            self.messages.clear()

    def _begin_turn(self, kwargs: dict[str, Any], *, streaming: bool = False) -> _Turn:
        # Snapshot history generation and start the deadline before queuing.
        with self._history_lock:
            generation = self._generation
        started_at = time.perf_counter()
        self._validate_options(kwargs, streaming=streaming)
        config = self.provider._build_final_config(kwargs, defaults=self.defaults, streaming=streaming)
        return _Turn(generation, started_at, config, self.provider._create_deadline(config))

    @contextmanager
    def _sync_turn(self, deadline: Optional[float]) -> Generator[None, None, None]:
        if deadline is None:
            self._sync_lock.acquire()
        elif not self._sync_lock.acquire(timeout=min(remaining(deadline), threading.TIMEOUT_MAX)):
            raise ProviderTimeoutError("Total request deadline exceeded while waiting for the session.")
        try:
            check_deadline(deadline)
            yield
        finally:
            self._sync_lock.release()

    @asynccontextmanager
    async def _async_turn(self, deadline: Optional[float]) -> AsyncGenerator[None, None]:
        acquired = False

        async def acquire() -> None:
            nonlocal acquired
            acquired = await self._async_lock.acquire()

        try:
            await await_before(acquire, deadline)
            yield
        finally:
            # A late acquisition may have passed the lock to us just as time ran out.
            if acquired:
                self._async_lock.release()

    def _remember(self, generation: int, query: str, answer: str) -> None:
        with self._history_lock:
            if generation != self._generation:
                return
            self.messages.extend(
                [{"role": "user", "content": query}, {"role": "assistant", "content": answer}]
            )
            self._trim()

    def _validate_options(self, kwargs: dict[str, Any], streaming: bool = False) -> None:
        if "providers" in kwargs or "fallback" in kwargs:
            raise ValueError("Sessions are bound to one provider.")
        if streaming and kwargs.get("response_model") is not None:
            raise NotImplementedError(
                "Structured response validation is not supported for streaming sessions."
            )
        kwargs.setdefault("strict_options", self.strict_options)

    def _messages_for_request(
        self, generation: int, query: str, config: AdvancedConfig
    ) -> list[dict[str, str]]:
        request_messages = self.provider._prepare_messages(query, config)
        with self._history_lock:
            history = self.messages if generation == self._generation else []
            if request_messages and request_messages[0]["role"] == "system":
                return [request_messages[0], *history, request_messages[-1]]
            return [*history, *request_messages]

    def ask(self, query: str, **kwargs: Any) -> Response:
        turn = self._begin_turn(kwargs)
        config = turn.config
        with self._sync_turn(turn.deadline):
            messages = self._messages_for_request(turn.generation, query, config)
            response = self.provider._execute_response(
                messages,
                config,
                config.extra.get("output_type"),
                config.extra.get("retry", DEFAULT_RETRY_COUNT),
                config.extra.get("response_model"),
                config.extra.get("validation_retries", 0),
                turn.started_at,
            )
            self._remember(turn.generation, query, response.text)
            return response

    async def ask_async(self, query: str, **kwargs: Any) -> Response:
        turn = self._begin_turn(kwargs)
        config = turn.config
        async with self._async_turn(turn.deadline):
            messages = self._messages_for_request(turn.generation, query, config)
            response = await self.provider._execute_response_async(
                messages,
                config,
                config.extra.get("output_type"),
                config.extra.get("retry", DEFAULT_RETRY_COUNT),
                config.extra.get("response_model"),
                config.extra.get("validation_retries", 0),
                turn.started_at,
            )
            self._remember(turn.generation, query, response.text)
            return response

    def ask_stream(self, query: str, **kwargs: Any) -> Generator[str, None, None]:
        turn = self._begin_turn(kwargs, streaming=True)
        config = turn.config
        with self._sync_turn(turn.deadline):
            messages = self._messages_for_request(turn.generation, query, config)
            retry = config.extra.get("retry", DEFAULT_RETRY_COUNT)
            chunks = []
            with closing(self.provider._iter_with_retry(
                lambda: self.provider._send_request_stream(messages, config),
                retry,
                deadline=turn.deadline,
                config=config,
            )) as stream:
                for chunk in stream:
                    chunks.append(chunk)
                    yield chunk
            answer = "".join(chunks)
            self._remember(turn.generation, query, answer)
            self.provider._attach_metadata(Response(text=answer), turn.started_at, config._retry_count)

    async def ask_stream_async(self, query: str, **kwargs: Any) -> AsyncGenerator[str, None]:
        turn = self._begin_turn(kwargs, streaming=True)
        config = turn.config
        async with self._async_turn(turn.deadline):
            messages = self._messages_for_request(turn.generation, query, config)
            retry = config.extra.get("retry", DEFAULT_RETRY_COUNT)
            chunks = []
            async with aclosing(self.provider._aiter_with_retry(
                lambda: open_async_stream(self.provider._send_request_stream_async, messages, config),
                retry,
                deadline=turn.deadline,
                config=config,
            )) as stream:
                async for chunk in stream:
                    chunks.append(chunk)
                    yield chunk
            answer = "".join(chunks)
            self._remember(turn.generation, query, answer)
            self.provider._attach_metadata(Response(text=answer), turn.started_at, config._retry_count)
