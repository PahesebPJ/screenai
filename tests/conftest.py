from __future__ import annotations

from collections.abc import Callable

import pytest

from screenai import config as cfgmod
from screenai import providers
from screenai.errors import ProviderError
from screenai.providers.base import Message, ToolSpec, Turn


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENAI_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("SCREENAI_DATA_DIR", str(tmp_path / "data"))
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    providers.clear_cache()
    yield tmp_path
    providers.clear_cache()


@pytest.fixture
def make_config(tmp_path):
    def _make(raw: dict | None = None) -> cfgmod.Config:
        path = tmp_path / "config" / "config.toml"
        raw = raw or {}
        raw.setdefault("capture", {})["dir"] = str(tmp_path / "tmp")
        cfgmod.save(raw, path, backup=False)
        return cfgmod.load(path)
    return _make


class FakeProvider:
    """Scripted provider: `script` is a list of Turn | ProviderError | callable(messages) -> Turn."""

    def __init__(self, name: str, script: list, *, audio: bool = True, vision: bool = True) -> None:
        self.name = name
        self.script = list(script)
        self.calls: list[dict] = []
        self._audio = audio
        self._vision = vision

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec],
             effort: str = "low") -> Turn:
        self.calls.append({"model": model, "system": system, "messages": list(messages),
                           "tools": [t.name for t in tools], "effort": effort})
        if not self.script:
            raise AssertionError("FakeProvider script exhausted")
        step = self.script.pop(0)
        if isinstance(step, ProviderError):
            raise step
        if isinstance(step, Callable):
            return step(messages)
        return step

    def supports_audio(self, model: str) -> bool:
        return self._audio

    def supports_vision(self, model: str) -> bool:
        return self._vision

    def list_models(self) -> list[str]:
        return ["fake-a", "fake-b"]


@pytest.fixture
def install_fake():
    def _install(config: cfgmod.Config, name: str, script: list, **kw) -> FakeProvider:
        fake = FakeProvider(name, script, **kw)
        providers._cache[providers.cache_key(name, config)] = fake
        return fake
    return _install
