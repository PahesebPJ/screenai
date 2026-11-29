"""Provider registry. Adapters are imported lazily so a missing optional SDK only breaks that provider."""
from __future__ import annotations

import importlib

from ..config import PROVIDERS, Config
from ..errors import ProviderError
from .base import Provider

_MODULES = {
    "gemini": ("screenai.providers.gemini", "GeminiProvider"),
    "claude": ("screenai.providers.claude", "ClaudeProvider"),
    "openai": ("screenai.providers.openai", "OpenAIProvider"),
    "ollama": ("screenai.providers.ollama", "OllamaProvider"),
}

_cache: dict[tuple[int, str], Provider] = {}


def get_provider(name: str, config: Config) -> Provider:
    if name not in PROVIDERS:
        raise ProviderError("config", f"proveedor desconocido: {name!r}", provider=name)
    key = (id(config), name)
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
