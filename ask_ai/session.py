import asyncio
import threading
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import aclosing, closing
from typing import Any, Optional

from .base import DEFAULT_RETRY_COUNT, Response
from .config import AdvancedConfig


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

    def _begin_turn(self) -> int:
        # Capture before waiting for the per-mode lock, including queued calls.
        with self._history_lock:
            return self._generation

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
        generation = self._begin_turn()
        with self._sync_lock:
            return self._ask_locked(generation, query, kwargs)

    def _ask_locked(self, generation: int, query: str, kwargs: dict[str, Any]) -> Response:
        self._validate_options(kwargs)
        started_at = time.perf_counter()
        config = self.provider._build_final_config(kwargs, defaults=self.defaults)
        messages = self._messages_for_request(generation, query, config)
        response = self.provider._execute_response(
            messages,
            config,
            config.extra.get("output_type"),
            config.extra.get("retry", DEFAULT_RETRY_COUNT),
            config.extra.get("response_model"),
            config.extra.get("validation_retries", 0),
            started_at,
        )
        self._remember(generation, query, response.text)
        return response

    async def ask_async(self, query: str, **kwargs: Any) -> Response:
        generation = self._begin_turn()
        async with self._async_lock:
            return await self._ask_async_locked(generation, query, kwargs)

    async def _ask_async_locked(self, generation: int, query: str, kwargs: dict[str, Any]) -> Response:
        self._validate_options(kwargs)
        started_at = time.perf_counter()
        config = self.provider._build_final_config(kwargs, defaults=self.defaults)
        messages = self._messages_for_request(generation, query, config)
        response = await self.provider._execute_response_async(
            messages,
            config,
            config.extra.get("output_type"),
            config.extra.get("retry", DEFAULT_RETRY_COUNT),
            config.extra.get("response_model"),
            config.extra.get("validation_retries", 0),
            started_at,
        )
        self._remember(generation, query, response.text)
        return response

    def ask_stream(self, query: str, **kwargs: Any) -> Generator[str, None, None]:
        generation = self._begin_turn()
        with self._sync_lock:
            self._validate_options(kwargs, streaming=True)
            started_at = time.perf_counter()
            config = self.provider._build_final_config(kwargs, defaults=self.defaults, streaming=True)
            messages = self._messages_for_request(generation, query, config)
            retry = config.extra.get("retry", DEFAULT_RETRY_COUNT)
            chunks = []
            with closing(self.provider._iter_with_retry(
                lambda: self.provider._send_request_stream(messages, config),
                retry,
                deadline=self.provider._create_deadline(config),
                config=config,
            )) as stream:
                for chunk in stream:
                    chunks.append(chunk)
                    yield chunk
            answer = "".join(chunks)
            self._remember(generation, query, answer)
            self.provider._attach_metadata(Response(text=answer), started_at, config._retry_count)

    async def ask_stream_async(self, query: str, **kwargs: Any) -> AsyncGenerator[str, None]:
        generation = self._begin_turn()
        async with self._async_lock:
            self._validate_options(kwargs, streaming=True)
            started_at = time.perf_counter()
            config = self.provider._build_final_config(kwargs, defaults=self.defaults, streaming=True)
            messages = self._messages_for_request(generation, query, config)
            retry = config.extra.get("retry", DEFAULT_RETRY_COUNT)
            chunks = []
            async with aclosing(self.provider._aiter_with_retry(
                lambda: self.provider._send_request_stream_async(messages, config),
                retry,
                deadline=self.provider._create_deadline(config),
                config=config,
            )) as stream:
                async for chunk in stream:
                    chunks.append(chunk)
                    yield chunk
            answer = "".join(chunks)
            self._remember(generation, query, answer)
            self.provider._attach_metadata(Response(text=answer), started_at, config._retry_count)
