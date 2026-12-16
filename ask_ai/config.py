import difflib
import warnings
from typing import Any, Iterable, Optional

from ._budget import RequestBudget

_NOT_PROVIDED = object()

CONFIG_OPTION_NAMES = frozenset(
    {
        "temperature",
        "max_tokens",
        "top_p",
        "frequency_penalty",
        "presence_penalty",
        "stop",
        "system_message",
        "prompt",
        "system",
        "safe_mode",
        "timeout",
        "total_timeout",
        "retry",
        "max_attempts",
        "response_model",
        "validation_retries",
        "output_type",
        "image",
        "clean",
        "strip",
        "code",
        "json",
    }
)


def validate_option_names(
    options: Iterable[str],
    allowed: Iterable[str],
    strict: bool = False,
) -> None:
    allowed_set = set(allowed)
    allowed_names = sorted(allowed_set)
    for name in sorted(set(options) - allowed_set):
        suggestions = difflib.get_close_matches(name, allowed_names, n=1, cutoff=0.6)
        suggestion = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
        message = f"Unknown option '{name}'.{suggestion}"
        if strict:
            raise ValueError(message)
        warnings.warn(message, UserWarning, stacklevel=3)


class AdvancedConfig:
    """
    Configuration class for advanced AI settings.
    Supports both direct init and aliased parameters for usability.
    """
    _budget: Optional[RequestBudget] = None

    @property
    def _retry_count(self) -> int:
        return self._budget.retry_count if self._budget is not None else 0

    def __init__(
        self,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        top_p: Optional[float] = None,
        frequency_penalty: Optional[float] = None,
        presence_penalty: Optional[float] = None,
        stop: Optional[list[str]] = None,
        system_message: Optional[str] = None,
        safe_mode: Any = _NOT_PROVIDED,
        **kwargs
    ):
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.top_p = top_p
        self.frequency_penalty = frequency_penalty
        self.presence_penalty = presence_penalty
        self.stop = stop

        prompt = kwargs.pop("prompt", None)
        system = kwargs.pop("system", None)
        if system_message is None:
            system_message = prompt if prompt is not None else system

        self.system_message = system_message
        if safe_mode is not _NOT_PROVIDED:
            warnings.warn(
                "safe_mode is deprecated and has no defined behavior; it will be removed in a future release.",
                DeprecationWarning,
                stacklevel=2,
            )
        self.safe_mode = False if safe_mode is _NOT_PROVIDED else safe_mode
        self._safe_mode_provided = safe_mode is not _NOT_PROVIDED
        self.extra: dict[str, Any] = kwargs

    def to_dict(self) -> dict[str, Any]:
        """Convert config to a dictionary, filtering None values."""
        result = {}
        for k, v in self.__dict__.items():
            if k == 'extra' or k.startswith('_') or (k == 'safe_mode' and not self._safe_mode_provided):
                continue
            if v is not None:
                result[k] = v
        if self.extra:
            result["extra"] = dict(self.extra)
        return result

    def merge(self, other: 'AdvancedConfig') -> 'AdvancedConfig':
        """
        Merge another config into this one (other overrides self).
        Returns a new AdvancedConfig without mutating either input.
        """
        merged = AdvancedConfig()

        # Copy self values
        for k, v in self.__dict__.items():
            if k == 'extra' or k.startswith('_'):
                continue
            setattr(merged, k, v)
        merged._safe_mode_provided = self._safe_mode_provided

        # Override with other values (only non-None)
        for k, v in other.__dict__.items():
            if k == 'extra' or k.startswith('_'):
                continue
            if k == 'safe_mode':
                if other._safe_mode_provided:
                    setattr(merged, k, v)
                    merged._safe_mode_provided = True
            elif v is not None:
                setattr(merged, k, v)

        # Extra options may explicitly clear inherited defaults with None.
        merged_extra = dict(self.extra)
        merged_extra.update(other.extra)
        merged.extra = merged_extra

        return merged

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'AdvancedConfig':
        """Create an AdvancedConfig from a dictionary."""
        values = dict(data)
        extra = values.pop("extra", {})
        return cls(**{**extra, **values})


def expand_options(options: dict[str, Any]) -> dict[str, Any]:
    """Apply a supplied AdvancedConfig before explicit keywords in the same layer."""
    values = dict(options)
    supplied = values.pop("config", None)
    if supplied is None:
        return values
    if not isinstance(supplied, AdvancedConfig):
        raise TypeError("config must be an AdvancedConfig instance.")
    defaults = supplied.to_dict()
    extra = defaults.pop("extra", {})
    if {"prompt", "system", "system_message"} & values.keys():
        defaults.pop("system_message", None)
    return {**defaults, **extra, **values}
