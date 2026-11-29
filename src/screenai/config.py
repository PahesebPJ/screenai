"""Configuration: schema v2 defaults, legacy migration, validation and safe persistence.

The config file holds API keys, so every write goes through `save()` which keeps it chmod 600,
and nothing in this module logs values.
"""
from __future__ import annotations

import copy
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError

PROVIDERS = ("gemini", "claude", "openai", "ollama")
POLICIES = ("ask", "allow", "deny")

DEFAULTS: dict[str, Any] = {
    "models": {
        "mode": "auto",
        "provider": "gemini",
        "fixed": "",
        "fallback": [],
        "max_steps": 8,
        "gemini": {"fast": "gemini-3.5-flash-lite", "deep": "gemini-3.5-flash"},
        "claude": {"fast": "claude-sonnet-5-5", "deep": "claude-opus-5-5"},
        "openai": {"fast": "", "deep": ""},
        "ollama": {"fast": "qwen3:8b", "deep": "qwen3:8b", "vision_model": "gemma3:4b"},
    },
    "providers": {
        "gemini": {"api_key": ""},
        "claude": {"api_key": "", "refusal_fallback": True},
        "openai": {"api_key": "", "base_url": ""},
        "ollama": {"host": "http://localhost:11434", "keep_alive": "5m"},
    },
    "capture": {"format": "jpeg", "quality": 80, "dir": "/tmp/screenai"},
    "stt": {"engine": "auto", "gemini_model": "", "openai_model": "", "whisper_model": "small"},
    "tts": {"engine": "piper", "voice": "es_ES-sharvard-medium", "speed": 145, "enabled": True},
    "actions": {
        "capture_screen": "allow",
        "open_site": "ask",
        "open_url": "ask",
        "launch_app": "ask",
        "remember": "allow",
        "recall": "allow",
        "set_reminder": "ask",
        "list_reminders": "allow",
        "cancel_reminder": "ask",
    },
    "sites": {
        "youtube": "https://www.youtube.com/results?search_query={q}",
        "crunchyroll": "https://www.crunchyroll.com/search?q={q}",
        "google": "https://www.google.com/search?q={q}",
        "spotify": "https://open.spotify.com/search/{q}",
        "netflix": "https://www.netflix.com/search?q={q}",
        "wikipedia": "https://es.wikipedia.org/w/index.php?search={q}",
    },
    "memory": {"enabled": True, "db": "~/.local/share/screenai/memory.sqlite",
               "project": "screenai-assistant", "briefing_tokens": 400},
    "ui": {"show_notification": True, "notification_duration": 12000, "panel": True},
}

# Tables whose keys are user-defined (no unknown-key warnings inside them).
_OPEN_TABLES = {("sites",), ("actions",)}

SECRET_KEYS = {"api_key"}


def config_dir() -> Path:
    return Path(os.environ.get("SCREENAI_CONFIG_DIR", Path.home() / ".config/screenai"))


def data_dir() -> Path:
    return Path(os.environ.get("SCREENAI_DATA_DIR", Path.home() / ".local/share/screenai"))


def default_config_path() -> Path:
    return config_dir() / "config.toml"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def migrate_legacy(raw: dict) -> tuple[dict, list[str]]:
    """Translate the v0.1 layout ([api] table, unused [capture] keys) into v2. Returns (new, notes)."""
    raw = copy.deepcopy(raw)
    notes: list[str] = []
    api = raw.pop("api", None)
    if isinstance(api, dict):
        provider = api.get("provider", "gemini") or "gemini"
        if provider not in PROVIDERS:
            provider = "gemini"
        prov = raw.setdefault("providers", {}).setdefault(provider, {})
        if api.get("api_key") and not prov.get("api_key"):
            prov["api_key"] = api["api_key"]
        models = raw.setdefault("models", {})
        models.setdefault("provider", provider)
        if api.get("model"):
            tier = models.setdefault(provider, {})
            tier.setdefault("fast", api["model"])
            tier.setdefault("deep", api["model"])
        notes.append(f"[api] migrado a [providers.{provider}] y [models.{provider}]")
    capture = raw.get("capture")
    if isinstance(capture, dict):
        for legacy in ("mode", "output"):
            if legacy in capture:
                capture.pop(legacy)
                notes.append(f"[capture].{legacy} eliminado (la captura ahora es bajo demanda)")
    return raw, notes


def _unknown_keys(data: dict, schema: dict, prefix: tuple[str, ...] = ()) -> list[str]:
    found: list[str] = []
    if prefix in _OPEN_TABLES:
        return found
    for k, v in data.items():
        path = prefix + (k,)
        if k not in schema:
            found.append(".".join(path))
        elif isinstance(v, dict) and isinstance(schema[k], dict):
            found.extend(_unknown_keys(v, schema[k], path))
    return found


@dataclass
class Config:
    data: dict[str, Any]
    path: Path | None = None
    warnings: list[str] = field(default_factory=list)
    migrated: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def provider_settings(self, provider: str) -> dict[str, Any]:
        return dict(self.get(f"providers.{provider}", {}) or {})

    def api_key(self, provider: str) -> str:
        env = {"gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "claude": ("ANTHROPIC_API_KEY",),
               "openai": ("OPENAI_API_KEY",)}.get(provider, ())
        key = self.provider_settings(provider).get("api_key", "") or ""
        if key and not key.startswith("PEGA_"):
            return key
        for name in env:
            if os.environ.get(name):
                return os.environ[name]
        return ""

    def secrets(self) -> list[str]:
        out = []
        for p in PROVIDERS:
            k = self.api_key(p)
            if k:
                out.append(k)
        return out

    def redact(self, text: str) -> str:
        for s in self.secrets():
            if len(s) >= 6:
                text = text.replace(s, "***")
        return text

    def validate(self) -> list[str]:
        """Return human-readable problems (empty = valid). Unknown keys are reported as warnings."""
        problems: list[str] = []
        mode = self.get("models.mode")
        if mode not in ("auto", "fixed"):
            problems.append(f"models.mode debe ser 'auto' o 'fixed' (actual: {mode!r})")
        provider = self.get("models.provider")
        if provider not in PROVIDERS:
            problems.append(f"models.provider debe ser uno de {', '.join(PROVIDERS)} (actual: {provider!r})")
        if mode == "fixed" and not self.get("models.fixed"):
            problems.append("models.mode='fixed' requiere models.fixed = 'proveedor:modelo'")
        for name, policy in (self.get("actions") or {}).items():
            if policy not in POLICIES:
                problems.append(f"actions.{name} debe ser ask|allow|deny (actual: {policy!r})")
        for name, tpl in (self.get("sites") or {}).items():
            if not isinstance(tpl, str) or not re.match(r"^https?://", tpl):
                problems.append(f"sites.{name} debe ser una URL http(s)")
            elif "{q}" not in tpl:
                problems.append(f"sites.{name} debe contener {{q}} donde va la búsqueda")
        if self.get("tts.engine") not in ("piper", "espeak", "none"):
            problems.append("tts.engine debe ser piper|espeak|none")
        if self.get("stt.engine") not in ("auto", "gemini", "openai", "whisper"):
            problems.append("stt.engine debe ser auto|gemini|openai|whisper")
        return problems


def load(path: str | Path | None = None) -> Config:
    p = Path(path) if path else default_config_path()
    raw: dict[str, Any] = {}
    if p.exists():
        try:
            with open(p, "rb") as f:
                raw = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"config.toml inválido ({p}): {e}") from e
    migrated, notes = migrate_legacy(raw)
    warnings = list(notes)
    warnings += [f"clave desconocida: {k}" for k in _unknown_keys(migrated, DEFAULTS)]
    data = _deep_merge(DEFAULTS, migrated)
    return Config(data=data, path=p, warnings=warnings, migrated=bool(notes), raw=migrated)


# ── Persistence ──────────────────────────────────────────────────────────────

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if _BARE_KEY.match(k) else '"' + k.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        esc = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{esc}"'
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    raise TypeError(f"tipo no soportado en config: {type(v).__name__}")


def dumps(data: dict[str, Any]) -> str:
    lines: list[str] = ["# ScreenAI — configuración (generada por `screenai config`)", ""]

    def emit(table: dict, prefix: list[str]) -> None:
        scalars = {k: v for k, v in table.items() if not isinstance(v, dict)}
        subs = {k: v for k, v in table.items() if isinstance(v, dict)}
        if prefix and (scalars or not subs):
            lines.append("[" + ".".join(_key(p) for p in prefix) + "]")
            for k, v in scalars.items():
                lines.append(f"{_key(k)} = {_value(v)}")
            lines.append("")
        for k, v in subs.items():
            emit(v, prefix + [k])

    emit(data, [])
    return "\n".join(lines).rstrip() + "\n"


def save(raw: dict[str, Any], path: str | Path | None = None, *, backup: bool = True) -> Path:
    """Write the user's (non-default-merged) table to disk with 0600 permissions."""
    p = Path(path) if path else default_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if backup and p.exists():
        bak = p.with_suffix(".toml.bak")
        bak.write_bytes(p.read_bytes())
        os.chmod(bak, 0o600)
    tmp = p.with_suffix(".toml.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(dumps(raw))
    os.replace(tmp, p)
    os.chmod(p, 0o600)
    return p


def parse_cli_value(text: str) -> Any:
    """Parse a value typed on the command line using TOML rules, falling back to a plain string."""
    try:
        return tomllib.loads(f"v = {text}")["v"]
    except tomllib.TOMLDecodeError:
        return text


def set_value(cfg: Config, dotted: str, value: Any) -> Path:
    """Set a dotted key in the user's file (raw layer) and persist it."""
    raw = copy.deepcopy(cfg.raw)
    node = raw
    parts = dotted.split(".")
    for part in parts[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            node[part] = nxt
        node = nxt
    node[parts[-1]] = value
    path = save(raw, cfg.path)
    cfg.raw = raw
    cfg.data = _deep_merge(DEFAULTS, raw)
    return path


def unset_value(cfg: Config, dotted: str) -> Path:
    raw = copy.deepcopy(cfg.raw)
    node = raw
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.get(part, {})
        if not isinstance(node, dict):
            break
    else:
        node.pop(parts[-1], None)
    path = save(raw, cfg.path)
    cfg.raw = raw
    cfg.data = _deep_merge(DEFAULTS, raw)
    return path


def mask(dotted: str, value: Any) -> Any:
    if dotted.split(".")[-1] in SECRET_KEYS and value:
        s = str(value)
        return "…" + s[-2:] if len(s) > 8 else "***"
    return value
