from __future__ import annotations

import base64
import itertools
import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from ..config import Config
from ..errors import ProviderError, kind_from_status
from .base import Effort, Message, ToolCall, ToolSpec, Turn

log = logging.getLogger(__name__)

# Local models can take a minute just to load into memory.
TIMEOUT_S = 180.0
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_think(text: str) -> str:
    return _THINK_BLOCK.sub("", text).strip()


class OllamaProvider:
    name = "ollama"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._caps: dict[str, frozenset[str]] = {}
        self._warned_no_tools: set[str] = set()
        self._ids = itertools.count(1)

    @property
    def host(self) -> str:
        host = (self.config.get("providers.ollama.host", "") or "http://localhost:11434").strip().rstrip("/")
        parsed = urlparse(host)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ProviderError("config", f"providers.ollama.host debe ser una URL http(s) (actual: {host!r})",
                                provider=self.name)
        return host

    # ── transport ────────────────────────────────────────────────────────────
    def _request(self, path: str, payload: dict[str, Any] | None, model: str = "") -> dict[str, Any]:
        host = self.host
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(host + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                body = resp.read()
        except urllib.error.HTTPError as e:
            raise self._http_error(e, model) from None
        except TimeoutError:
            raise ProviderError("timeout", "Ollama tardó demasiado en responder", provider=self.name,
                                model=model) from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise ProviderError("timeout", "Ollama tardó demasiado en responder", provider=self.name,
                                    model=model) from None
            raise self._unreachable(host, model) from None
        except OSError:
            raise self._unreachable(host, model) from None
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            raise ProviderError("bad_request", "Ollama devolvió una respuesta que no es JSON",
                                provider=self.name, model=model) from None
        if not isinstance(parsed, dict):
            raise ProviderError("bad_request", "Ollama devolvió una respuesta inesperada",
                                provider=self.name, model=model)
        return parsed

    def _unreachable(self, host: str, model: str) -> ProviderError:
        return ProviderError("unavailable", f"Ollama no responde en {host} (¿ollama serve?)",
                             provider=self.name, model=model)

    def _http_error(self, e: urllib.error.HTTPError, model: str) -> ProviderError:
        try:
            detail = str(json.loads(e.read()).get("error", ""))
        except (ValueError, AttributeError, OSError):
            detail = ""
        detail = self.config.redact(detail)[:300]
        if e.code == 404 or "not found" in detail.lower():
            hint = f"{detail or 'modelo no encontrado'} (ollama pull {model})" if model else detail
            return ProviderError("not_found", hint, provider=self.name, model=model, status=e.code)
        kind = kind_from_status(e.code, detail)
        if kind in ("unknown", "auth", "rate_limit"):
            kind = "bad_request" if e.code < 500 else "unavailable"
        return ProviderError(kind, detail or f"Ollama respondió HTTP {e.code}", provider=self.name,
                             model=model, status=e.code)

    # ── capabilities ─────────────────────────────────────────────────────────
    def capabilities(self, model: str) -> frozenset[str]:
        if model not in self._caps:
            info = self._request("/api/show", {"model": model}, model)
            self._caps[model] = frozenset(str(c) for c in info.get("capabilities") or [])
        return self._caps[model]

    def supports_vision(self, model: str) -> bool:
        try:
            return "vision" in self.capabilities(model)
        except ProviderError:
            return False

    def supports_audio(self, model: str) -> bool:
        return False

    def list_models(self) -> list[str]:
        data = self._request("/api/tags", None)
        return sorted(str(m.get("name") or m.get("model")) for m in data.get("models") or [])

    # ── conversion ───────────────────────────────────────────────────────────
    @staticmethod
    def _messages(system: str, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system:
            out.append({"role": "system", "content": system})
        for m in messages:
            if m.role == "user":
                msg: dict[str, Any] = {"role": "user", "content": m.text}
                if m.images:
                    msg["images"] = [base64.b64encode(i.data).decode("ascii") for i in m.images]
                out.append(msg)
            elif m.role == "assistant":
                msg = {"role": "assistant", "content": m.text}
                if m.tool_calls:
                    msg["tool_calls"] = [{"function": {"name": c.name, "arguments": c.arguments}}
                                         for c in m.tool_calls]
                elif not m.text:
                    continue
                out.append(msg)
            elif m.role == "tool":
                for r in m.tool_results:
                    content = f"Error: {r.content}" if r.is_error else r.content
                    out.append({"role": "tool", "tool_name": r.name, "content": content})
        return out

    @staticmethod
    def _tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
        return [{"type": "function",
                 "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools]

    # ── API ──────────────────────────────────────────────────────────────────
    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec],
             effort: Effort = "low") -> Turn:
        caps = self.capabilities(model)
        keep_alive = self.config.get("providers.ollama.keep_alive", "5m")
        if isinstance(keep_alive, str) and re.fullmatch(r"-?\d+", keep_alive):
            keep_alive = int(keep_alive)
        payload: dict[str, Any] = {"model": model, "stream": False, "keep_alive": keep_alive,
                                   "messages": self._messages(system, messages)}
        if tools:
            if "tools" in caps:
                payload["tools"] = self._tools(tools)
            elif model not in self._warned_no_tools:
                self._warned_no_tools.add(model)
                log.warning("ollama model %s has no tool support; calling without tools", model)
        if "thinking" in caps and effort == "low":
            payload["think"] = False
        data = self._request("/api/chat", payload, model)
        message = data.get("message") or {}
        calls = [self._tool_call(tc) for tc in message.get("tool_calls") or []]
        text = strip_think(str(message.get("content") or ""))
        if not text and not calls:
            raise ProviderError("bad_request", f"Ollama no devolvió respuesta (done_reason={data.get('done_reason')})",
                                provider=self.name, model=model)
        return Turn(text=text, tool_calls=calls, raw=None, model=model)

    def _tool_call(self, tc: dict[str, Any]) -> ToolCall:
        fn = tc.get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = None
        if not isinstance(args, dict):
            raise ProviderError("bad_request", f"argumentos de herramienta inválidos para {fn.get('name')!r}",
                                provider=self.name)
        return ToolCall(id=f"ollama-{next(self._ids)}", name=str(fn.get("name") or ""), arguments=args)
