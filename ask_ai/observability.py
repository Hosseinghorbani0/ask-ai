import math
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union


@dataclass(frozen=True)
class Usage:
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None


def usage_from_fields(
    source: Any,
    input_field: str,
    output_field: str,
    total_field: Optional[str] = None,
) -> Optional[Usage]:
    """Normalize provider-specific token usage fields without inventing missing counts."""
    if source is None:
        return None

    def field(name: Optional[str]) -> Optional[int]:
        if name is None:
            return None
        value = source.get(name) if isinstance(source, dict) else getattr(source, name, None)
        return value if type(value) is int and value >= 0 else None

    input_tokens = field(input_field)
    output_tokens = field(output_field)
    total_tokens = field(total_field)
    if input_tokens is None and output_tokens is None and total_tokens is None:
        return None
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
    )


@dataclass(frozen=True)
class ResponseMetadata:
    provider: str
    model: str
    latency_ms: float
    retry_count: int
    usage: Optional[Usage] = None
    estimated_cost: Optional[float] = None
    failure_reason: Optional[str] = None
    # One entry per response rejected before a local validation retry.
    prior_validation_usage: tuple[Optional[Usage], ...] = ()


class Observability:
    """Optional request observability middleware."""

    def __init__(
        self,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
        pricing: Optional[dict[str, dict[str, float]]] = None,
    ):
        self.on_event = on_event
        self.pricing = pricing or {}

    def emit(self, event: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:
            return

    def cost(self, model: str, usage: Optional[Union[Usage, dict[str, Any]]]) -> Optional[float]:
        """Estimate token cost per million. Unknown prices or counts stay unknown."""
        if isinstance(usage, dict):
            usage = usage_from_fields(usage, "input_tokens", "output_tokens", "total_tokens")
        if usage is None or usage.input_tokens is None or usage.output_tokens is None:
            return None
        prices = self.pricing.get(model)
        if not isinstance(prices, dict):
            return None
        if any(type(n) is not int or n < 0 for n in (usage.input_tokens, usage.output_tokens)):
            return None
        try:
            incoming, outgoing = prices["input"], prices["output"]
            if any(
                type(n) not in (int, float) or n < 0 or not math.isfinite(n)
                for n in (incoming, outgoing)
            ):
                return None
            cost = (usage.input_tokens * incoming + usage.output_tokens * outgoing) / 1_000_000
            return cost if math.isfinite(cost) else None
        except (KeyError, OverflowError):
            return None
