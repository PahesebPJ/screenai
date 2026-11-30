"""Long-term assistant memory backed by a dedicated memoseb vault (never the developer's own vault).

Every invocation passes `--db`, `--project` and `--json` explicitly. memoseb has no `--` separator, so text that
starts with a dash is stripped of it before being sent (it would be rejected as a flag otherwise).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from ..config import Config, data_dir
from ..errors import ScreenAIError
from ..providers.base import ToolSpec
from .base import Tool, ToolArgumentError, ToolContext, ToolOutput, require_str

log = logging.getLogger(__name__)

TIMEOUT_S = 15
MAX_CONTENT = 1000
MAX_TITLE = 80
MAX_RECALL = 10
LIST_BUDGET_TOKENS = 20000

KIND_CATEGORY = {
    "preferencia": "convention",
    "dato": "domain",
    "rutina": "decision",
    "persona": "domain",
}

_SECRET_WORDS = re.compile(
    r"contrase[ñn]a|password|passwd|api[\s_-]?key|secret[oa]?\b|clave\s+(?:privada|secreta)|private\s+key|"
    r"\b(?:access|auth|bearer)[\s_-]?token\b",
    re.IGNORECASE,
)
_SECRET_PREFIX = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-\S+)")
_TOKEN_CANDIDATE = re.compile(r"[A-Za-z0-9_+/=]{24,}")


class MemoryClientError(ScreenAIError, RuntimeError):
    """memoseb is unavailable or returned a failure; message is user-safe."""


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def looks_like_secret(text: str) -> bool:
    if _SECRET_WORDS.search(text) or _SECRET_PREFIX.search(text) or "-----BEGIN" in text:
        return True
    for token in _TOKEN_CANDIDATE.findall(text):
        has_digit = any(c.isdigit() for c in token)
        has_alpha = any(c.isalpha() for c in token)
        if has_digit and has_alpha and _entropy(token) >= 3.5:
            return True
    return False


def enabled(config: Config) -> bool:
    return bool(config.get("memory.enabled", True))


def db_path(config: Config) -> Path:
    raw = config.get("memory.db") or str(data_dir() / "memory.sqlite")
    return Path(os.path.expandvars(str(raw))).expanduser()


def project_id(config: Config) -> str:
    return str(config.get("memory.project") or "screenai-assistant")


def binary() -> str | None:
    return shutil.which("memoseb")


def _clean(text: str) -> str:
    return re.sub(r"^[\s-]+", "", text).strip()


def _ensure_db_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError as e:
        log.debug("could not chmod %s: %s", path.parent, e)


def run(config: Config, *args: str) -> dict[str, Any]:
    """Run a memoseb subcommand and return its envelope payload. Raises MemoryClientError on any failure."""
    exe = binary()
    if not exe:
        raise MemoryClientError("memoseb no está instalado")
    path = db_path(config)
    _ensure_db_dir(path)
    # Our --db/--project go last: memoseb lets the last occurrence win, so no argument can override them.
    cmd = [exe, *args, "--json", "--project", project_id(config), "--db", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise MemoryClientError("memoseb tardó demasiado en responder") from None
    except OSError as e:
        raise MemoryClientError(f"no se pudo ejecutar memoseb ({e.strerror or type(e).__name__})") from None
    try:
        envelope = json.loads(proc.stdout)
    except ValueError:
        envelope = None
    if not isinstance(envelope, dict):
        detail = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        raise MemoryClientError(f"respuesta inválida de memoseb (código {proc.returncode}) {' '.join(detail)}".strip())
    if envelope.get("status") != "success":
        fault = envelope.get("fault") or {}
        raise MemoryClientError(f"memoseb falló: {fault.get('reason') or fault.get('code') or 'error desconocido'}")
    payload = envelope.get("payload")
    return payload if isinstance(payload, dict) else {}


def _memories(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("memories")
    return [m for m in items if isinstance(m, dict)] if isinstance(items, list) else []


def _flat(text: Any) -> str:
    return " ".join(str(text or "").split())


def _line(memory: dict[str, Any]) -> str:
    title, content = _flat(memory.get("title")), _flat(memory.get("content"))
    return f"- {title}: {content}" if title and title != content else f"- {content}"


def briefing(config: Config) -> str:
    """Compact memory digest for the system prompt; "" on any problem or when there is nothing yet."""
    if not enabled(config) or not binary() or not db_path(config).exists():
        return ""
    budget = max(int(config.get("memory.briefing_tokens", 400) or 0), 0)
    if not budget:
        return ""
    try:
        payload = run(config, "context", "--max-tokens", str(budget))
    except MemoryClientError as e:
        log.debug("memory briefing failed: %s", e)
        return ""
    lines: list[str] = []
    used = 0
    for memory in _memories(payload):
        line = _line(memory)
        cost = len(line) // 4 + 1
        if used + cost > budget:
            break
        lines.append(line)
        used += cost
    return "\n".join(lines)


def remember_memory(config: Config, content: str, title: str = "", kind: str = "dato") -> dict[str, Any]:
    content = _clean(content)
    title = _flat(_clean(title))[:MAX_TITLE] or _flat(content)[:MAX_TITLE]
    category = KIND_CATEGORY.get(kind, "domain")
    payload = run(config, "remember", content, "--title", title, "--category", category, "--tags", kind)
    memory = payload.get("memory")
    return memory if isinstance(memory, dict) else {}


def recall_memories(config: Config, query: str, limit: int = 5) -> list[dict[str, Any]]:
    payload = run(config, "recall", _clean(query), "--limit", str(limit))
    return _memories(payload)[:limit]


def list_memories(config: Config) -> list[dict[str, Any]]:
    return _memories(run(config, "context", "--max-tokens", str(LIST_BUDGET_TOKENS)))


def forget_memory(config: Config, memory_id: str) -> bool:
    return bool(run(config, "forget", memory_id).get("deleted"))


# ── tools ────────────────────────────────────────────────────────────────────
def _parse_remember(args: dict[str, Any]) -> tuple[str, str, str]:
    content = _clean(require_str(args, "content", max_len=MAX_CONTENT))
    if not content:
        raise ToolArgumentError("falta el argumento 'content'")
    title = require_str(args, "title", max_len=MAX_TITLE, optional=True)
    kind = args.get("kind") or "dato"
    if kind not in KIND_CATEGORY:
        raise ToolArgumentError(f"'kind' debe ser uno de: {', '.join(KIND_CATEGORY)}")
    if looks_like_secret(content) or looks_like_secret(title):
        raise ToolArgumentError("no guardo contraseñas, claves ni tokens; el contenido parece un secreto")
    return content, title, kind


def _unavailable(config: Config) -> ToolOutput | None:
    if not enabled(config):
        return ToolOutput(text="La memoria está desactivada en la configuración.", is_error=True)
    if not binary():
        return ToolOutput(text="memoseb no está instalado, no puedo usar la memoria.", is_error=True)
    return None


def _run_remember(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    content, title, kind = _parse_remember(args)
    if (blocked := _unavailable(ctx.config)) is not None:
        return blocked
    try:
        remember_memory(ctx.config, content, title, kind)
    except MemoryClientError as e:
        return ToolOutput(text=str(e), is_error=True)
    return ToolOutput(text="Guardado en la memoria.")


def _parse_recall(args: dict[str, Any]) -> tuple[str, int]:
    query = _clean(require_str(args, "query", max_len=200))
    if not query:
        raise ToolArgumentError("falta el argumento 'query'")
    raw = args.get("limit", 5)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != int(raw):
        raise ToolArgumentError("'limit' debe ser un entero")
    return query, min(max(int(raw), 1), MAX_RECALL)


def _run_recall(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    query, limit = _parse_recall(args)
    if (blocked := _unavailable(ctx.config)) is not None:
        return blocked
    try:
        found = recall_memories(ctx.config, query, limit)
    except MemoryClientError as e:
        return ToolOutput(text=str(e), is_error=True)
    if not found:
        return ToolOutput(text="No encontré nada en la memoria sobre eso.")
    return ToolOutput(text="\n".join(_line(m) for m in found))


REMEMBER_SPEC = ToolSpec(
    name="remember",
    description=("Guarda en la memoria a largo plazo un dato DURADERO que el usuario quiere que recuerdes o una "
                 "preferencia clara suya (p. ej. 'recuerda que no tomo azúcar', 'mi hermana se llama Ana'). "
                 "No la uses para conversación pasada, datos efímeros ni deducciones tuyas. NUNCA guardes "
                 "contraseñas, claves de API, tokens ni datos bancarios."),
    parameters={
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "El hecho a recordar, en una frase autosuficiente (máx. 1000)."},
            "title": {"type": "string", "description": "Título corto opcional."},
            "kind": {"type": "string", "enum": list(KIND_CATEGORY),
                     "description": "preferencia, dato, rutina o persona (por defecto dato)."},
        },
        "required": ["content"],
    },
)

RECALL_SPEC = ToolSpec(
    name="recall",
    description=("Busca en la memoria a largo plazo lo que el usuario te pidió recordar. Úsala cuando la "
                 "pregunta dependa de datos personales o preferencias que no estén ya en el contexto."),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Palabras clave de lo que buscas."},
            "limit": {"type": "integer", "description": "Máximo de resultados (1-10, por defecto 5)."},
        },
        "required": ["query"],
    },
)


def _describe_remember(args: dict[str, Any]) -> str:
    content, _title, _kind = _parse_remember(args)
    short = _flat(content)
    return f"Guardar en la memoria: «{short[:120]}{'…' if len(short) > 120 else ''}»"


def _describe_recall(args: dict[str, Any]) -> str:
    query, _limit = _parse_recall(args)
    return f"Buscar en la memoria: «{query}»"


def tools(config: Config) -> list[Tool]:
    if not enabled(config) or not binary():
        return []
    return [
        Tool(spec=REMEMBER_SPEC, run=_run_remember, describe=_describe_remember, default_policy="ask"),
        Tool(spec=RECALL_SPEC, run=_run_recall, describe=_describe_recall, default_policy="allow"),
    ]


# ── CLI ──────────────────────────────────────────────────────────────────────
def _load(args: argparse.Namespace) -> Config:
    from .. import config as cfgmod

    return cfgmod.load(getattr(args, "config", None))


def _guarded(fn):
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return fn(args, _load(args))
        except MemoryClientError as e:
            print(f"screenai: {e}", file=sys.stderr)
            return 1
    return wrapper


def _print_memories(items: list[dict[str, Any]]) -> None:
    for m in items:
        print(f"{m.get('id', '?')}  {_line(m)[2:]}")


@_guarded
def _cmd_recall(args: argparse.Namespace, config: Config) -> int:
    found = recall_memories(config, args.query, min(max(args.limit, 1), 50))
    if not found:
        print("Sin resultados.")
    _print_memories(found)
    return 0


@_guarded
def _cmd_list(args: argparse.Namespace, config: Config) -> int:
    items = list_memories(config)
    if not items:
        print("La memoria está vacía.")
    _print_memories(items)
    return 0


@_guarded
def _cmd_forget(args: argparse.Namespace, config: Config) -> int:
    if forget_memory(config, args.id):
        print("Olvidado.")
        return 0
    print(f"screenai: no existe la memoria {args.id}", file=sys.stderr)
    return 1


@_guarded
def _cmd_export(args: argparse.Namespace, config: Config) -> int:
    target = Path(args.file).expanduser().resolve() if args.file else Path.cwd() / "screenai-memory.json"
    payload = run(config, "export", str(target))
    print(f"Exportado {payload.get('memoryCount', '?')} recuerdos a {payload.get('filePath', target)}")
    return 0


@_guarded
def _cmd_stats(args: argparse.Namespace, config: Config) -> int:
    payload = run(config, "stats")
    print(f"Recuerdos: {payload.get('memoryCount', 0)}  Tokens: {payload.get('totalTokens', 0)}")
    print(f"Base de datos: {db_path(config)}  Proyecto: {project_id(config)}")
    return 0


def _cmd_path(args: argparse.Namespace) -> int:
    print(db_path(_load(args)))
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    mem = subparsers.add_parser("memory", help="memoria a largo plazo del asistente")
    sub = mem.add_subparsers(dest="memory_cmd", required=True)
    r = sub.add_parser("recall", help="buscar en la memoria")
    r.add_argument("query")
    r.add_argument("--limit", type=int, default=10)
    r.set_defaults(func=_cmd_recall)
    sub.add_parser("list", help="listar recuerdos").set_defaults(func=_cmd_list)
    f = sub.add_parser("forget", help="olvidar un recuerdo por id")
    f.add_argument("id")
    f.set_defaults(func=_cmd_forget)
    e = sub.add_parser("export", help="exportar la memoria a JSON")
    e.add_argument("file", nargs="?")
    e.set_defaults(func=_cmd_export)
    sub.add_parser("stats", help="estadísticas de la memoria").set_defaults(func=_cmd_stats)
    sub.add_parser("path", help="ruta de la base de datos").set_defaults(func=_cmd_path)
