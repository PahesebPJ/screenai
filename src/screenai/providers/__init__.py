"""Provider registry. Adapters are imported lazily so a missing optional SDK only breaks that provider."""
from __future__ import annotations

import hashlib
import importlib
import json

from ..config import PROVIDERS, Config
from ..errors import ProviderError
from .base import Provider

_MODULES = {
    "gemini": ("screenai.providers.gemini", "GeminiProvider"),
    "claude": ("screenai.providers.claude", "ClaudeProvider"),
    "openai": ("screenai.providers.openai", "OpenAIProvider"),
    "ollama": ("screenai.providers.ollama", "OllamaProvider"),
}

_cache: dict[tuple[str, str], Provider] = {}


def cache_key(name: str, config: Config) -> tuple[str, str]:
    """Same provider settings (incl. resolved key) → same instance, so the long-lived chat daemon reuses
    clients and capability caches across config reloads instead of accumulating one per request."""
    settings = {**config.provider_settings(name), "api_key": config.api_key(name)}
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True, default=str).encode()).hexdigest()
    return name, digest


def get_provider(name: str, config: Config) -> Provider:
    if name not in PROVIDERS:
        raise ProviderError("config", f"proveedor desconocido: {name!r}", provider=name)
    key = cache_key(name, config)
    if key in _cache:
        return _cache[key]
    module_name, cls_name = _MODULES[name]
    try:
        module = importlib.import_module(module_name)
    except ImportError as e:
        raise ProviderError(
            "config", f"el proveedor {name} no está disponible ({e.name or e}). "
            f"Instala su SDK en el venv de screenai", provider=name) from e
    provider = getattr(module, cls_name)(config)
    _cache[key] = provider
    return provider


def clear_cache() -> None:
    _cache.clear()
