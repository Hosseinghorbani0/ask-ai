from dataclasses import dataclass
from enum import Enum
from typing import Literal

import pytest

from ask_ai import AskAIParsingError, Response, StructuredValidationError, parse_structured
from ask_ai.structured import json_schema_for_model, strict_json_schema
from tests.test_observability import ObservableProvider


@dataclass
class Score:
    value: float


@pytest.mark.parametrize("json_value", ["NaN", "Infinity", "-Infinity", "1e999", "-1e999"])
def test_unrepresentable_numbers_do_not_reach_consumers(json_value):
    raw = '{"value":' + json_value + '}'
    with pytest.raises(StructuredValidationError):
        parse_structured(raw, Score)
    for text in [raw, f"```json\n{raw}\n```", f"Here is the answer\n```json\n{raw}\n```"]:
        with pytest.raises(AskAIParsingError):
            _ = Response(text).json


@pytest.mark.parametrize("raw", [
    '{"value":1,"value":2}',
    r'{"value":1,"\u0076alue":2}',
    '{"value":2,"nested":[{"private":1,"private":2}]}',
])
def test_duplicate_names_never_select_one_answer_silently(raw):
    with pytest.raises(StructuredValidationError) as exc:
        parse_structured(raw, Score)
    assert "private" not in str(exc.value)
    with pytest.raises(AskAIParsingError) as exc:
        _ = Response(raw).json
    assert "private" not in str(exc.value)


def test_identical_keys_in_separate_objects_and_finite_numbers_are_supported():
    assert Response('[{"v":1},{"v":2},1e308]').json == [{"v": 1}, {"v": 2}, 1e308]
    assert parse_structured('{"value":-1.25e-3}', Score) == Score(-0.00125)
    assert Response('prefix\n```json\n42\n```').json == 42


def test_large_integer_in_a_float_field_is_a_validation_failure():
    raw = '{"value":' + '1' * 400 + '}'
    assert isinstance(Response(raw).json["value"], int)
    with pytest.raises(StructuredValidationError):
        parse_structured(raw, Score)


def test_duplicate_key_validation_can_use_the_existing_correction_budget():
    class Fix(ObservableProvider):
        calls = 0

        def _send_request(self, *args):
            self.calls += 1
            return Response('{"value":1,"value":2}' if self.calls == 1 else '{"value":3}')

    client = Fix(api_key="offline")
    result = client.ask("score", response_model=Score, validation_retries=1, max_attempts=2)
    assert result.parsed == Score(3) and client.calls == 2


class State(Enum):
    OFF = "off"
    ON = 1


@dataclass
class Mixed:
    status: Literal["pending", 1, None]
    mode: State


@pytest.mark.parametrize("status", [None, "pending", 1])
def test_mixed_enums_allow_every_declared_value_in_the_generated_schema(status):
    import json

    import jsonschema

    item = {"status": status, "mode": 1}
    for schema in [json_schema_for_model(Mixed), strict_json_schema(Mixed)]:
        jsonschema.validate(item, schema)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({**item, "status": True}, schema)
    assert parse_structured(json.dumps(item), Mixed) == Mixed(status, State.ON)


def test_enum_literal_round_trips_as_a_member():
    @dataclass
    class OnlyOn:
        value: Literal[State.ON]

    assert json_schema_for_model(OnlyOn)["properties"]["value"]["enum"] == [1]
    assert parse_structured('{"value":1}', OnlyOn).value is State.ON
    with pytest.raises(StructuredValidationError):
        parse_structured('{"value":true}', OnlyOn)
