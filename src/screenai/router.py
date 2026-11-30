"""Model selection and retry policy.

- mode="auto": requests start on the provider's `fast` tier; the model may call `escalate_to_deep`.
- mode="fixed": always `models.fixed` (a "provider:model" spec), no escalation.
Retries happen only for rate_limit/unavailable/timeout: one backoff retry on the same model, then each
`models.fallback` spec in order. Auth/bad_request/not_found errors surface immediately.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from .config import PROVIDERS, Config
from .errors import ProviderError
from .providers import get_provider
from .providers.base import Effort, Message, ToolSpec, Turn

BACKOFF_SECONDS = 1.5

TIER_EFFORT: dict[str, Effort] = {"fast": "low", "deep": "high", "fixed": "medium", "fallback": "medium"}


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    tier: str = "fast"

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}"


def parse_spec(text: str, default_provider: str, tier: str = "fast") -> ModelSpec:
    text = (text or "").strip()
    head, sep, rest = text.partition(":")
    if sep and head in PROVIDERS:
        provider, model = head, rest
    else:
        provider, model = default_provider, text
    if not model:
        raise ProviderError("config", f"no hay modelo configurado para el nivel '{tier}' de {provider} "
                            f"(screenai model set {tier} <modelo>)", provider=provider)
    return ModelSpec(provider, model, tier)


def resolve(config: Config, tier: str = "fast") -> ModelSpec:
    provider = config.get("models.provider", "gemini")
    if config.get("models.mode") == "fixed":
        return parse_spec(config.get("models.fixed", ""), provider, "fixed")
    value = config.get(f"models.{provider}.{tier}", "")
    return parse_spec(value, provider, tier)


def can_escalate(config: Config, spec: ModelSpec) -> bool:
    if config.get("models.mode") != "auto" or spec.tier != "fast":
        return False
    try:
        return resolve(config, "deep") != ModelSpec(spec.provider, spec.model, "deep")
    except ProviderError:
        return False


def fallback_specs(config: Config) -> list[ModelSpec]:
    provider = config.get("models.provider", "gemini")
    out = []
    for item in config.get("models.fallback", []) or []:
        try:
            out.append(parse_spec(str(item), provider, "fallback"))
        except ProviderError:
            continue
    return out


def call(config: Config, spec: ModelSpec, *, system: str, messages: list[Message], tools: list[ToolSpec],
         sleep: Callable[[float], None] = time.sleep,
         on_switch: Callable[[ModelSpec, ProviderError], None] | None = None) -> tuple[Turn, ModelSpec]:
    """Run one turn with the retry policy. Returns the turn and the spec that actually answered."""
    chain: list[tuple[ModelSpec, float]] = [(spec, 0.0), (spec, BACKOFF_SECONDS)]
    seen = {(spec.provider, spec.model)}
    for fb in fallback_specs(config):
        if (fb.provider, fb.model) not in seen:
            seen.add((fb.provider, fb.model))
            chain.append((fb, 0.0))
    last: ProviderError | None = None
    previous = spec
    for current, delay in chain:
        if last is not None and on_switch and current != previous:
            on_switch(current, last)
        previous = current
        if delay:
            sleep(delay)
        try:
            provider = get_provider(current.provider, config)
            turn = provider.chat(model=current.model, system=system, messages=messages, tools=tools,
                                 effort=TIER_EFFORT.get(current.tier, "medium"))
            return turn, current
        except ProviderError as e:
            if not e.provider:
                e.provider, e.model = current.provider, current.model
            if not e.retryable:
                raise
            last = e
    assert last is not None
    raise last
