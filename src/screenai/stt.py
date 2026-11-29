"""Speech-to-text for providers that cannot take audio natively (`stt.engine`: gemini|openai|whisper|auto)."""
from __future__ import annotations

import importlib.util
import mimetypes
import os
import subprocess
import sys
import tempfile
from typing import Any

from . import config as cfgmod
from .config import Config
from .errors import ScreenAIError
from .providers.base import Media

ENGINES = ("gemini", "openai", "whisper")
_WHISPER_MODELS: dict[str, Any] = {}

_NO_ENGINE_HINT = ("no hay motor de voz a texto disponible: configura una API key de Gemini u OpenAI "
                   "(screenai provider key gemini) o instala el motor local (screenai stt enable-whisper)")


def _openai_usable(config: Config) -> bool:
    return bool(config.api_key("openai")) and not (config.get("providers.openai.base_url", "") or "").strip()


def resolve_engine(config: Config) -> str:
    engine = config.get("stt.engine", "auto")
    if engine in ENGINES:
        return engine
    whisper_installed = importlib.util.find_spec("faster_whisper") is not None
    if config.get("models.provider") == "ollama" and whisper_installed:
        return "whisper"  # local setups keep the voice on-device when they can
    if config.api_key("gemini"):
        return "gemini"
    if _openai_usable(config):
        return "openai"
    if whisper_installed:
        return "whisper"
    raise ScreenAIError(_NO_ENGINE_HINT)


def transcribe(audio: Media, config: Config) -> str:
    engine = resolve_engine(config)
    if engine == "gemini":
        return _gemini(audio, config)
    if engine == "openai":
        return _openai(audio, config)
    return _whisper(audio, config)


def _gemini(audio: Media, config: Config) -> str:
    from .providers.gemini import GeminiProvider

    model = config.get("stt.gemini_model", "") or config.get("models.gemini.fast", "")
    model = model.removeprefix("gemini:")
    return GeminiProvider(config).transcribe(audio.data, audio.mime, model)


def _openai(audio: Media, config: Config) -> str:
    from .providers.openai import OpenAIProvider

    model = config.get("stt.openai_model", "") or "whisper-1"
    return OpenAIProvider(config).transcribe(audio.data, audio.mime, model)


def _load_whisper(name: str) -> Any:
    if name not in _WHISPER_MODELS:
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise ScreenAIError("faster-whisper no está instalado (screenai stt enable-whisper)") from None
        _WHISPER_MODELS[name] = WhisperModel(name, device="auto", compute_type="int8")
    return _WHISPER_MODELS[name]


def _whisper(audio: Media, config: Config) -> str:
    model = _load_whisper(config.get("stt.whisper_model", "small") or "small")
    suffix = mimetypes.guess_extension(audio.mime) or ".wav"
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="screenai-stt-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(audio.data)
        segments, _info = model.transcribe(path, language="es")
        return " ".join(s.text.strip() for s in segments).strip()
    finally:
        os.unlink(path)


# ── CLI ──────────────────────────────────────────────────────────────────────
def _load(args):
    return cfgmod.load(getattr(args, "config", None))


def cmd_show(args) -> int:
    config = _load(args)
    configured = config.get("stt.engine", "auto")
    print(f"motor configurado: {configured}")
    try:
        print(f"motor activo: {resolve_engine(config)}" + (" (auto)" if configured == "auto" else ""))
    except ScreenAIError as e:
        print(f"motor activo: ninguno — {e}")
    return 0


def cmd_set(args) -> int:
    config = _load(args)
    if args.engine not in (*ENGINES, "auto"):
        print(f"screenai: motor inválido {args.engine!r} (usa auto|gemini|openai|whisper)", file=sys.stderr)
        return 1
    cfgmod.set_value(config, "stt.engine", args.engine)
    print(f"stt.engine = {args.engine}")
    return 0


def _confirm(question: str) -> bool:
    try:
        return input(question + " ").strip().lower() in ("s", "si", "sí", "y", "yes")
    except EOFError:
        return False


def cmd_enable_whisper(args) -> int:
    config = _load(args)
    model = config.get("stt.whisper_model", "small") or "small"
    print(f"Whisper local (faster-whisper, modelo '{model}'):\n"
          "  - disco: ≈500 MB para el modelo 'small' (se descarga en el primer uso)\n"
          "  - RAM: ≈1 GB solo mientras transcribe\n"
          "  - velocidad: 1–3 s por frase en CPU")
    if not args.yes and not _confirm("¿Instalar faster-whisper en el venv de screenai? [s/N]"):
        print("Cancelado.")
        return 1
    result = subprocess.run([sys.executable, "-P", "-m", "pip", "install", "faster-whisper"], check=False)
    if result.returncode != 0:
        print("screenai: falló la instalación de faster-whisper", file=sys.stderr)
        return result.returncode
    cfgmod.set_value(config, "stt.engine", "whisper")
    print("stt.engine = whisper")
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("stt", help="voz a texto: show | set | enable-whisper")
    p.set_defaults(func=cmd_show)
    sub = p.add_subparsers(dest="stt_command", metavar="<acción>")

    s = sub.add_parser("show", help="motor activo y a qué resuelve 'auto'")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("set", help="elegir motor (auto|gemini|openai|whisper)")
    s.add_argument("engine")
    s.set_defaults(func=cmd_set)

    s = sub.add_parser("enable-whisper", help="instalar y activar Whisper local (faster-whisper)")
    s.add_argument("--yes", "-y", action="store_true", help="no pedir confirmación")
    s.set_defaults(func=cmd_enable_whisper)
