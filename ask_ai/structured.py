import enum
import math
import re
import types
import typing
from copy import deepcopy
from dataclasses import MISSING, fields, is_dataclass
from typing import Any, Literal, Optional, get_args, get_origin, get_type_hints

from ._budget import RequestBudget
from ._dispatch import before_redispatch
from ._json import loads
from .exceptions import StructuredValidationError


class _UnsupportedNativeSchema(ValueError):
    pass


def _choice_value(choice: Any) -> Any:
    return choice.value if isinstance(choice, enum.Enum) else choice


def _choice_schema(choices: typing.Iterable[Any]) -> dict[str, Any]:
    types_by_value = {str: "string", bool: "boolean", int: "integer", float: "number", type(None): "null"}
    grouped: dict[str, list[Any]] = {}
    for choice in choices:
        value = _choice_value(choice)
        kind = types_by_value.get(type(value))
        if kind is None or (kind == "number" and not math.isfinite(value)):
            raise StructuredValidationError("Enum and Literal values must be finite JSON scalars.")
        grouped.setdefault(kind, []).append(value)
    if not grouped:
        raise StructuredValidationError("An empty enum cannot describe a response.")
    variants = [{"type": kind, "enum": values} for kind, values in grouped.items()]
    return variants[0] if len(variants) == 1 else {"anyOf": variants}


def _schema_for_type(annotation: Any) -> dict[str, Any]:
    origin = get_origin(annotation)
    args = get_args(annotation)

    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return _choice_schema(annotation)
    if origin in (typing.Union, types.UnionType):
        return {"anyOf": [_schema_for_type(option) for option in args]}
    if origin is Literal:
        return _choice_schema(args)
    if origin is tuple and args and args[-1] is not Ellipsis:
        return {
            "type": "array",
            "prefixItems": [_schema_for_type(item) for item in args],
            "minItems": len(args),
            "maxItems": len(args),
        }
    if origin in (list, tuple, set):
        item_type = args[0] if args else Any
        return {"type": "array", "items": _schema_for_type(item_type)}
    if origin is dict:
        value_type = args[1] if len(args) > 1 else Any
        return {"type": "object", "additionalProperties": _schema_for_type(value_type)}
    if annotation is Any:
        return {}
    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is type(None):
        return {"type": "null"}
    if is_dataclass(annotation) or hasattr(annotation, "model_json_schema") or hasattr(annotation, "schema"):
        return json_schema_for_model(annotation) or {}
    if hasattr(annotation, "__required_keys__"):
        hints = get_type_hints(annotation)
        properties = {}
        required = []
        required_origins = tuple(
            value
            for value in (
                getattr(typing, "Required", None),
                getattr(typing, "NotRequired", None),
            )
            if value is not None
        )
        for key, hint in hints.items():
            field_origin = get_origin(hint)
            if field_origin in required_origins:
                hint = get_args(hint)[0]
            properties[key] = _schema_for_type(hint)
            if key in annotation.__required_keys__:
                required.append(key)
        return {"type": "object", "properties": properties, "required": required}
    return {}


def json_schema_for_model(model_class: Any) -> Optional[dict[str, Any]]:
    if isinstance(model_class, dict):
        return deepcopy(model_class)
    if hasattr(model_class, "model_json_schema"):
        return deepcopy(model_class.model_json_schema())
    if hasattr(model_class, "schema"):
        return deepcopy(model_class.schema())
    if isinstance(model_class, type) and is_dataclass(model_class):
        hints = get_type_hints(model_class)
        properties = {
            field.name: _schema_for_type(hints.get(field.name, Any))
            for field in fields(model_class) if field.init
        }
        required = [
            field.name
            for field in fields(model_class)
            if field.init and field.default is MISSING and field.default_factory is MISSING
        ]
        return {"type": "object", "properties": properties, "required": required}
    if hasattr(model_class, "__required_keys__"):
        return _schema_for_type(model_class)
    return None


def _is_nullable(schema: dict[str, Any]) -> bool:
    schema_type = schema.get("type")
    if isinstance(schema_type, list) and "null" in schema_type:
        return True
    return any(
        branch.get("type") == "null"
        for key in ("anyOf", "oneOf")
        for branch in schema.get(key, [])
        if isinstance(branch, dict)
    )


def _normalize_strict_schema(schema: dict[str, Any]) -> None:
    if "prefixItems" in schema or isinstance(schema.get("items"), list):
        raise _UnsupportedNativeSchema("Positional tuples need the original schema.")
    schema.pop("default", None)
    for key in ("$defs", "definitions"):
        definitions = schema.get(key)
        if isinstance(definitions, dict):
            for definition in definitions.values():
                if isinstance(definition, dict):
                    _normalize_strict_schema(definition)
    for key in ("items", "not"):
        child = schema.get(key)
        if isinstance(child, dict):
            _normalize_strict_schema(child)
    for key in ("allOf", "anyOf", "oneOf"):
        branches = schema.get(key)
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, dict):
                    _normalize_strict_schema(branch)

    properties = schema.get("properties")
    if isinstance(properties, dict):
        if schema.get("additionalProperties") not in (None, False):
            raise _UnsupportedNativeSchema("Strict output schemas cannot allow additional properties.")
        original_required = set(schema.get("required", []))
        for name, child in properties.items():
            if not isinstance(child, dict):
                raise _UnsupportedNativeSchema("Schema properties must be JSON Schema objects.")
            _normalize_strict_schema(child)
            if name not in original_required and not _is_nullable(child):
                # Missing and null have distinct meanings for defaults and TypedDict.
                raise _UnsupportedNativeSchema("Cannot force an optional field to be nullable.")
        schema["required"] = list(properties)
        schema["additionalProperties"] = False
    elif schema.get("type") == "object":
        if schema.get("additionalProperties") not in (None, False):
            raise _UnsupportedNativeSchema("Strict output schemas cannot allow additional properties.")
        schema["additionalProperties"] = False


def strict_json_schema(model_class: Any) -> Optional[dict[str, Any]]:
    """Return a strict JSON Schema for supported response models."""
    schema = json_schema_for_model(model_class)
    if schema is None or schema.get("type") != "object":
        return None
    schema = deepcopy(schema)
    try:
        _normalize_strict_schema(schema)
    except _UnsupportedNativeSchema:
        return None
    return schema


def structured_output_name(model_class: Any) -> str:
    """Make a stable schema name accepted by OpenAI-compatible APIs."""
    if isinstance(model_class, dict):
        name = model_class.get("title", "response")
    else:
        name = getattr(model_class, "__name__", "response")
    name = "".join(char if char.isalnum() or char in "_-" else "_" for char in name)
    return name[:64] or "response"


# Match the rejected feature itself. A schema keyword error or an unrelated
# unsupported option must never authorize a second provider request.
_SCHEMA_FEATURE = (
    r"(?:response[ _]?format(?:\.type)?|response[ _]?(?:json[ _]?)?schema|"
    r"json[ _]?schema|output[ _]?config(?:\.format)?|structured[ _]?outputs?)"
)
_SCHEMA_REJECTION = re.compile(
    rf"(?:(?<![\w.]){_SCHEMA_FEATURE}(?: (?:parameter|option|format))? "
    r"(?:(?:is |are )?(?:unsupported|not supported)|isnt supported)"
    r"|\b(?:unsupported|does not support|doesnt support|no support for) "
    rf"(?:(?:parameter|option|value for):? )?(?:the )?{_SCHEMA_FEATURE})"
    # Exclude nested field paths and phrases like "unsupported JSON schema keyword".
    r"(?=$|[!,;]|\.(?!\w)| (?:in|on|with|by|for|when|yet|at)\b)"
)


def is_unsupported_response_schema_error(error: Exception) -> bool:
    """Allow prompt fallback only for explicit rejections of native output support."""
    status_code = getattr(error, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(error, "response", None), "status_code", None)
    if status_code is None:
        status_code = getattr(error, "code", None)
    if status_code not in (400, 422):
        return False

    # Some SDKs expose the inner error, others return the entire response.
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        body = body.get("error", body)
    details = body if isinstance(body, dict) else {}
    param = details.get("param") or getattr(error, "param", None)
    if param:
        if not isinstance(param, str) or not re.fullmatch(_SCHEMA_FEATURE, param.casefold()):
            return False
        if details.get("code") in ("unsupported_parameter", "unsupported_value"):
            return True

    message = details.get("message") or getattr(error, "message", None) or str(error)
    if not isinstance(message, str):
        return False
    normalized = re.sub(r"""['"`’]""", "", message.casefold().replace("-", "_"))
    normalized = " ".join(normalized.split())
    return _SCHEMA_REJECTION.search(normalized) is not None


def _prepare_fallback(budget: Optional[RequestBudget], kwargs: dict[str, Any]) -> None:
    if budget is None:
        return
    remaining = budget.charge()
    if remaining is None:
        return
    if "config" in kwargs:  # GenAI uses milliseconds inside http_options.
        options = dict(kwargs["config"]["http_options"])
        options["timeout"] = min(options["timeout"], max(1, int(remaining * 1000)))
        kwargs["config"]["http_options"] = options
    else:
        kwargs["timeout"] = min(kwargs.get("timeout") or remaining, remaining)


def call_with_schema_fallback(
    call, native_kwargs: dict[str, Any], fallback_kwargs: dict[str, Any],
    *, budget: Optional[RequestBudget] = None,
):
    try:
        return call(**native_kwargs)
    except Exception as error:
        if not is_unsupported_response_schema_error(error) or (budget is not None and not budget.available):
            raise
    _prepare_fallback(budget, fallback_kwargs)
    return call(**fallback_kwargs)


async def call_with_schema_fallback_async(
    call, native_kwargs: dict[str, Any], fallback_kwargs: dict[str, Any],
    *, budget: Optional[RequestBudget] = None,
):
    try:
        return await call(**native_kwargs)
    except Exception as error:
        if not is_unsupported_response_schema_error(error) or (budget is not None and not budget.available):
            raise
    await before_redispatch()
    _prepare_fallback(budget, fallback_kwargs)
    return await call(**fallback_kwargs)


def _validate_dataclass(model_class: type[Any], data: Any) -> Any:
    if not isinstance(data, dict):
        raise StructuredValidationError("Dataclass responses must be JSON objects.")
    hints = get_type_hints(model_class)
    values = {}
    for field in fields(model_class):
        if not field.init:
            continue
        if field.name not in data:
            if field.default is MISSING and field.default_factory is MISSING:
                raise StructuredValidationError(f"Missing dataclass field: {field.name}")
            continue
        expected = hints.get(field.name)
        try:
            values[field.name] = _parse_structured_value(data[field.name], expected)
        except StructuredValidationError as error:
            raise StructuredValidationError(
                f"Invalid type for dataclass field: {field.name}"
            ) from error
    try:
        return model_class(**values)
    except (TypeError, ValueError) as error:
        raise StructuredValidationError("Dataclass construction failed.") from error


def _parse_structured_value(value: Any, expected: Any) -> Any:
    origin = get_origin(expected)
    args = get_args(expected)
    if expected is Any:
        return value
    if origin in (typing.Union, types.UnionType):
        if value is None and type(None) in args:
            return None
        for option in args:
            if option is type(None):
                continue
            try:
                return _parse_structured_value(value, option)
            except StructuredValidationError:
                pass
        raise StructuredValidationError("Value does not match any union type.")
    if isinstance(expected, type) and is_dataclass(expected):
        return _validate_dataclass(expected, value)
    if hasattr(expected, "__required_keys__"):
        return _validate_typed_dict(expected, value)
    if hasattr(expected, "model_validate") or hasattr(expected, "parse_obj"):
        return _validate_pydantic(expected, value)
    if isinstance(expected, type) and issubclass(expected, enum.Enum):
        if not any(type(value) is type(item.value) for item in expected):
            raise StructuredValidationError("Invalid enum value type.")
        try:
            return expected(value)
        except ValueError as error:
            raise StructuredValidationError("Value is not a valid enum member.") from error
    if origin is list:
        if not isinstance(value, list):
            raise StructuredValidationError("Expected a JSON array.")
        return [
            _parse_structured_value(item, args[0]) if args else item
            for item in value
        ]
    if origin is tuple:
        if not isinstance(value, list):
            raise StructuredValidationError("Expected a JSON array for tuple.")
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_parse_structured_value(item, args[0]) for item in value)
        if args and len(value) != len(args):
            raise StructuredValidationError("Tuple has an unexpected number of items.")
        return tuple(
            _parse_structured_value(item, item_type)
            for item, item_type in zip(value, args)
        ) if args else tuple(value)
    if origin is set:
        if not isinstance(value, list):
            raise StructuredValidationError("Expected a JSON array for set.")
        try:
            return {
                _parse_structured_value(item, args[0]) if args else item
                for item in value
            }
        except TypeError as error:
            raise StructuredValidationError("Set elements must be hashable.") from error
    if origin is dict:
        if not isinstance(value, dict):
            raise StructuredValidationError("Expected a JSON object.")
        if len(args) < 2:
            return value
        return {
            _parse_structured_value(key, args[0]): _parse_structured_value(item, args[1])
            for key, item in value.items()
        }
    if origin is Literal:
        for option in args:
            candidate = _choice_value(option)
            if type(value) is type(candidate) and value == candidate:
                return option
        raise StructuredValidationError("Unexpected literal value.")
    if expected is float and type(value) is int:
        try:
            return float(value)
        except OverflowError as error:
            raise StructuredValidationError("Integer exceeds the finite float range.") from error
    if expected is int and isinstance(value, bool):
        raise StructuredValidationError("Expected an integer.")
    if not isinstance(expected, type) or not isinstance(value, expected):
        raise StructuredValidationError("Value does not match the expected type.")
    return value


def _validate_typed_dict(model_class: Any, data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise StructuredValidationError("TypedDict responses must be JSON objects.")
    missing = model_class.__required_keys__ - data.keys()
    if missing:
        raise StructuredValidationError(f"Missing TypedDict fields: {sorted(missing)}")
    result = dict(data)
    for key, expected in get_type_hints(model_class).items():
        if key in data:
            try:
                result[key] = _parse_structured_value(data[key], expected)
            except StructuredValidationError as error:
                raise StructuredValidationError(f"Invalid type for TypedDict field: {key}") from error
    return result


def _validate_pydantic(model_class: Any, data: Any) -> Any:
    validate = getattr(model_class, "model_validate", None) or model_class.parse_obj
    try:
        return validate(data)
    except (ValueError, TypeError) as error:
        raise StructuredValidationError(f"Structured response validation failed: {error}") from error


def _local_references_only(schema: Any) -> None:
    if isinstance(schema, list):
        for part in schema:
            _local_references_only(part)
    elif isinstance(schema, dict):
        for key, item in schema.items():
            if key in {"$ref", "$dynamicRef", "$recursiveRef"} and isinstance(item, str) and not item.startswith("#"):
                raise StructuredValidationError("External JSON Schema references are not supported.")
            _local_references_only(item)


def _schema_validator(schema: dict[str, Any]):
    try:
        import jsonschema
    except ImportError as error:
        raise StructuredValidationError(
            "JSON Schema validation requires the 'jsonschema' optional dependency."
        ) from error
    _local_references_only(schema)
    validator = jsonschema.validators.validator_for(schema)
    try:
        validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as error:
        raise StructuredValidationError("Invalid JSON Schema.") from error
    return validator(schema)


def preflight_schema(model_class: Any) -> Optional[dict[str, Any]]:
    """Reject invalid caller configuration before dispatch or validation retries."""
    if isinstance(model_class, dict):
        _schema_validator(model_class)
    elif not isinstance(model_class, type) or not (
        is_dataclass(model_class) or hasattr(model_class, "__required_keys__")
        or hasattr(model_class, "model_validate") or hasattr(model_class, "parse_obj")
    ):
        raise StructuredValidationError("Unsupported response model.")
    return json_schema_for_model(model_class)


def parse_structured(text: str, model_class: Any) -> Any:
    """Parse and validate JSON text against a supported response schema."""
    try:
        data = loads(text)
    except (TypeError, ValueError, RecursionError) as error:
        raise StructuredValidationError(f"Structured response is not valid JSON: {error}") from error

    if isinstance(model_class, dict):
        validator = _schema_validator(model_class)
        try:
            validator.validate(data)
        except Exception as error:
            raise StructuredValidationError(f"JSON Schema validation failed: {error}") from error
        return data
    if isinstance(model_class, type) and is_dataclass(model_class):
        return _validate_dataclass(model_class, data)
    if hasattr(model_class, "__required_keys__"):
        return _validate_typed_dict(model_class, data)
    if hasattr(model_class, "model_validate") or hasattr(model_class, "parse_obj"):
        return _validate_pydantic(model_class, data)
    raise StructuredValidationError(f"Unsupported response model: {model_class!r}")
