from dataclasses import dataclass
from typing import Literal, TypedDict

import pytest

from ask_ai import AdvancedConfig, OpenAI
from ask_ai.base import Response
from ask_ai.exceptions import StructuredValidationError
from ask_ai.structured import parse_structured


@dataclass
class User:
    name: str
    age: int


class UserDict(TypedDict):
    name: str


def test_structured_response_supports_dataclass_and_typed_dict():
    assert parse_structured('{"name": "Ada", "age": 37}', User) == User("Ada", 37)
    assert parse_structured('{"name": "Ada"}', UserDict) == {"name": "Ada"}


def test_structured_response_exposes_raw_and_parsed():
    response = Response('{"name": "Ada", "age": 37}', response_model=User)
    assert response.raw == '{"name": "Ada", "age": 37}'
    assert response.parsed == User("Ada", 37)


def test_structured_response_rejects_invalid_data():
    with pytest.raises(StructuredValidationError):
        parse_structured('{"name": "Ada", "age": "wrong"}', User)


def test_response_to_model_validates_dataclass_field_types():
    with pytest.raises(StructuredValidationError, match="age"):
        Response('{"name": "Ada", "age": "wrong"}').to_model(User)
    assert Response('{"name": "Ada", "age": 37}').to_model(User) == User("Ada", 37)


def test_empty_json_schema_is_a_valid_response_model():
    assert Response("42", response_model={}).parsed == 42


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("42", 42),
        ('"text"', "text"),
        ("true", True),
        ("null", None),
        ("[1, 2]", [1, 2]),
        ('{"key": "value"}', {"key": "value"}),
    ],
)
def test_response_json_returns_typed_json_values(payload, expected):
    assert Response(payload).json == expected


def test_dataclass_default_fields_are_applied_when_omitted():
    @dataclass
    class UserWithDefault:
        name: str
        active: bool = True

    assert parse_structured('{"name": "Ada"}', UserWithDefault) == UserWithDefault("Ada")


def test_invalid_literal_value_raises_structured_validation_error():
    @dataclass
    class Result:
        status: Literal["ok", "error"]

    with pytest.raises(StructuredValidationError, match="status"):
        parse_structured('{"status": "unknown"}', Result)


def test_structured_response_retries_validation_errors(monkeypatch):
    provider = object.__new__(OpenAI)
    provider.config = AdvancedConfig()
    provider.persona = None
    provider.model = "test"
    responses = iter([
        Response('{"name": "Ada", "age": "wrong"}'),
        Response('{"name": "Ada", "age": 37}'),
    ])
    provider._send_request = lambda messages, config, output_type: next(responses)
    provider._get_default_model = lambda: "test"

    result = provider.ask("extract", response_model=User, validation_retries=1)

    assert result.parsed == User("Ada", 37)

def test_structured_retry_includes_validation_feedback():
    provider = object.__new__(OpenAI)
    provider.config = AdvancedConfig()
    provider.persona = None
    provider.model = "test"
    captured_messages = []
    responses = iter([
        Response('{"name": "Ada", "age": "wrong"}'),
        Response('{"name": "Ada", "age": 37}'),
    ])

    def send_request(messages, config, output_type):
        captured_messages.append(messages)
        return next(responses)

    provider._send_request = send_request
    result = provider.ask("extract", response_model=User, validation_retries=1)

    assert result.parsed == User("Ada", 37)
    assert captured_messages[1][-2]["role"] == "assistant"
    assert captured_messages[1][-2]["content"] == '{"name": "Ada", "age": "wrong"}'
    assert "failed schema validation" in captured_messages[1][-1]["content"]


def test_pydantic_validation_exception_is_normalized():
    class Model:
        @classmethod
        def model_validate(cls, value):
            raise ValueError("invalid model")

    with pytest.raises(StructuredValidationError, match="invalid model"):
        parse_structured("{}", Model)


def test_release_version_is_0_7_0():
    import ask_ai

    assert ask_ai.__version__ == "0.7.0"



@dataclass
class Envelope:
    users: list[UserDict]
    pair: tuple[int, str]
    enabled: bool = True


def test_nested_types_tuple_schema_and_defaults():
    from ask_ai.structured import json_schema_for_model, strict_json_schema

    result = parse_structured('{"users":[{"name":"Ada"}],"pair":[1,"x"]}', Envelope)
    assert result == Envelope([{"name":"Ada"}], (1,"x"), True)
    schema = json_schema_for_model(Envelope)["properties"]["pair"]
    assert schema["prefixItems"] == [{"type":"integer"}, {"type":"string"}]
    assert schema["minItems"] == schema["maxItems"] == 2
    assert strict_json_schema(Envelope) is None


@pytest.mark.parametrize("bad", [
    '{"users":[{"name":1}],"pair":[1,"a"]}', '{"users":[{}],"pair":[1,"a"]}',
    '{"users":[],"pair":[true,"a"]}', '{"users":[],"pair":[1,"a"],"enabled":null}',
    '{"users":[],"pair":[1]}', '{"users":[],"pair":[1,2]}'
])
def test_nested_invalid_values_are_validation_errors(bad):
    with pytest.raises(StructuredValidationError):
        parse_structured(bad, Envelope)


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "not-json"])
def test_non_json_values_rejected(bad):
    with pytest.raises(StructuredValidationError):
        parse_structured(bad, {})


def test_nonnullable_default_not_widened_to_null():
    from ask_ai.structured import strict_json_schema

    @dataclass
    class Defaults:
        number: int = 42

    assert strict_json_schema(Defaults) is None
    assert parse_structured("{}", Defaults).number == 42
    with pytest.raises(StructuredValidationError):
        parse_structured('{"number":null}', Defaults)



def test_nested_pydantic_in_dataclass():
    from pydantic import BaseModel

    class Value(BaseModel):
        number: int

    @dataclass
    class Message:
        item: Value

    result = parse_structured('{"item":{"number":1}}', Message)
    assert result.item.number == 1
    with pytest.raises(StructuredValidationError):
        parse_structured('{"item":{"number":null}}', Message)


def test_parsed_is_validated_once():
    calls = []

    class Model:
        @classmethod
        def model_validate(cls, value):
            calls.append(value)
            return value

    response = Response('{"answer":42}', response_model=Model)
    assert response.parsed == response.parsed == {"answer":42}
    assert calls == [{"answer":42}]
