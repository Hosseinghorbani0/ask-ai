import asyncio
from dataclasses import dataclass

import pytest

from ask_ai import ProviderTimeoutError, Response, Router
from ask_ai.structured import is_unsupported_response_schema_error
from tests.test_observability import ObservableProvider


class Rejected(Exception):
    status_code = 422


@pytest.mark.parametrize("message", [
    "This model does not support structured outputs.",
    "Unsupported parameter: 'response_format'.",
    "Invalid parameter: 'response_format' of type 'json_schema' is not supported.",
    "The responseJsonSchema parameter isn't supported by this model.",
    "output_config.format is unsupported",
    "Unsupported value for response_format",
])
def test_explicit_schema_rejection(message):
    assert is_unsupported_response_schema_error(Rejected(message))


@pytest.mark.parametrize("message", [
    "Unsupported schema property: title",
    "Unsupported JSON Schema keyword: maxLength.",
    "Unsupported response_format field example.",
    "Invalid schema: JSON schema unsupported property 'title'.",
    "response_format: unsupported parameter foo",
    "Unsupported parameter: response_format[additionalProperties]",
    "Invalid schema. This endpoint does not support temperature.",
    "response_format.json_schema.schema.properties.foo is not supported",
    "The response_format is invalid. Unsupported value for 'max_tokens'.",
    "Unsupported parameter: response_format.json_schema.schema.additionalProperties",
    "Invalid JSON schema: unsupported keyword '$ref'",
])
def test_ambiguous_or_invalid_schema_never_downgrades(message):
    assert not is_unsupported_response_schema_error(Rejected(message))


def test_provider_error_fields_take_precedence_over_a_rendered_request():
    failure = Rejected("400 response_format is not supported")
    failure.body = {"error": {"message": "Unsupported parameter", "param": "temperature"}}
    assert not is_unsupported_response_schema_error(failure)
    failure.body = {"message": "response_format is not supported", "param": "temperature"}
    assert not is_unsupported_response_schema_error(failure)
    failure.body = {"message": "Not supported", "param": "response_format", "code": "unsupported_parameter"}
    assert is_unsupported_response_schema_error(failure)


@pytest.mark.parametrize("asynchronous", [True, False])
def test_validation_feedback_stays_with_the_provider_that_generated_it(asynchronous):
    @dataclass
    class Output:
        value: int

    class Recorder(ObservableProvider):
        def __init__(self, *answers):
            super().__init__(api_key="offline")
            self.answers = iter(answers)
            self.received = []

        def _send_request(self, messages, config, output_type=None):
            self.received.append(messages)
            answer = next(self.answers)
            if isinstance(answer, Exception):
                raise answer
            return Response(answer)

        async def _send_request_async(self, *args):
            return self._send_request(*args)

    private = "only first provider knows this"
    first = Recorder(private, ProviderTimeoutError("transient"))
    second = Recorder('{"value": 5}')
    owner = ObservableProvider(api_key="offline")
    options = dict(
        providers=[Router([first, second], max_attempts=3)],
        response_model=Output,
        validation_retries=1,
        retry=0,
        max_attempts=3,
    )
    if asynchronous:
        result = asyncio.run(owner.ask_async("original query", **options))
    else:
        result = owner.ask("original query", **options)
    assert result.parsed == Output(value=5)
    assert len(first.received) == 2 and private in repr(first.received[1])
    assert second.received == [first.received[0]]
    assert private not in repr(second.received)
