"""Static consumer tests. Checked with the SDK in CI, never executed or billed."""

from contextlib import aclosing, closing
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing_extensions import assert_type

    from ask_ai import (
        Completed,
        ConversationSession,
        Observability,
        OpenAI,
        Response,
        ResponseMetadata,
        StreamEvent,
        TextDelta,
        Usage,
    )

    def sync_example(provider: OpenAI) -> None:
        with provider.use(Observability()) as client:
            assert_type(client, OpenAI)
            assert_type(client.ask("hello"), Response)
            assert_type(client.session(), ConversationSession)
            assert_type(client.session().ask("hello"), Response)
            with closing(client.ask_stream_events("hello")) as events:
                for event in events:
                    assert_type(event, StreamEvent)
                    if isinstance(event, Completed):
                        assert_type(event.response, Response)
                        assert_type(event.response.finish_reason, str | None)
                        if event.response.metadata is not None:
                            assert_type(event.response.metadata, ResponseMetadata)
                            assert_type(event.response.metadata.prior_validation_usage, tuple[Usage | None, ...])

    async def async_example(provider: OpenAI) -> None:
        async with provider as client:
            assert_type(client, OpenAI)
            assert_type(await client.ask_async("hello"), Response)
            assert_type(await client.session().ask_async("hello"), Response)
            async with aclosing(client.ask_stream_events_async("hello")) as events:
                async for event in events:
                    assert_type(event, StreamEvent)
                    if isinstance(event, TextDelta):
                        assert_type(event.text, str)
                    if isinstance(event, Completed):
                        assert_type(event.response.text, str)
