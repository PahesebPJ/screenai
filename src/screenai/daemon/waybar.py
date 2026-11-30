"""Waybar integration: status JSON, refresh signal and a text-level installer for config.jsonc."""
from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import Config
from ..errors import ScreenAIError
from . import ipc

SIGNAL = 12
MODULE_NAME = "custom/screenai"
ANCHOR_MODULE = "custom/wavepill"
ICON = "\U000F06A9"
ICON_BUSY = "\U000F051F"
BACKUP_SUFFIX = ".bak-screenai"

_TOOLTIPS = {
    "stopped": "ScreenAI: chat apagado (clic para abrir)",
    "hidden": "ScreenAI: chat oculto (clic para mostrar)",
    "shown": "ScreenAI: chat abierto (clic para ocultar)",
    "busy": "ScreenAI: pensando…",
}


class WaybarError(ScreenAIError):
    pass


# ── status / refresh ─────────────────────────────────────────────────────────
def status(config: Config | None = None) -> dict[str, Any]:
    reply = ipc.send({"cmd": "status"}, timeout=1)
    if not reply or not reply.get("ok"):
        state = "stopped"
    elif reply.get("busy"):
        state = "busy"
    else:
        state = "shown" if reply.get("visible") else "hidden"
    return {"text": ICON_BUSY if state == "busy" else ICON, "alt": state, "class": state,
            "tooltip": _TOOLTIPS[state]}


def _signal_waybar(signal: str) -> None:
    try:
        subprocess.run(["pkill", signal, "-x", "waybar"], check=False, capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


def refresh() -> None:
    _signal_waybar(f"-RTMIN+{SIGNAL}")


def reload() -> None:
    _signal_waybar("-USR2")


# ── snippet ──────────────────────────────────────────────────────────────────
def _command() -> str:
    found = shutil.which("screenai")
    if not found:
        sibling = Path(sys.executable).parent / "screenai"
        found = str(sibling) if sibling.exists() else "screenai"
    return shlex.quote(found)


def _module_lines(indent: str, step: str) -> list[str]:
    cmd = _command()
    body = [
        ("exec", f"{cmd} status"),
        ("return-type", "json"),
        ("signal", SIGNAL),
        ("interval", 10),
        ("on-click", f"{cmd} chat"),
        ("on-click-right", f"{cmd} panel quit"),
    ]
    lines = [f'{indent}"{MODULE_NAME}": {{']
    for i, (key, value) in enumerate(body):
        comma = "," if i < len(body) - 1 else ""
        lines.append(f"{indent}{step}{json.dumps(key)}: {json.dumps(value)}{comma}")
    lines.append(f"{indent}}}")
    return lines


def snippet() -> str:
    return "\n".join(_module_lines("  ", "  ")) + "\n"


# ── jsonc text editing ───────────────────────────────────────────────────────
def _mask(text: str, *, strings: bool = True) -> str:
    """Same-length copy with comments (and string contents when `strings`) replaced by spaces."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if strings:
                for k in range(i + 1, min(j, n)):
                    if out[k] != "\n":
                        out[k] = " "
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j == -1 else j
            out[i:j] = " " * (j - i)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out)


def _loads(text: str) -> Any:
    clean = _mask(text, strings=False)
    structural = _mask(clean)
    drop = {m.start() for m in re.finditer(r",(?=\s*[}\]])", structural)}
    clean = "".join(ch for idx, ch in enumerate(clean) if idx not in drop)
    return json.loads(clean)


def _string_tokens(text: str, masked: str, value: str) -> list[int]:
    needle = json.dumps(value)
    return [m.start() for m in re.finditer(re.escape(needle), text) if masked[m.start()] == '"']


def _matching(masked: str, open_idx: int) -> int:
    pairs = {"[": "]", "{": "}"}
    depth = 0
    for i in range(open_idx, len(masked)):
        if masked[i] in pairs:
            depth += 1
        elif masked[i] in "]}":
            depth -= 1
            if depth == 0:
                return i
    raise WaybarError("el JSON de la config de Waybar está desbalanceado")


def _line_start(text: str, idx: int) -> int:
    return text.rfind("\n", 0, idx) + 1


def _indent_of(text: str, idx: int) -> str:
    start = _line_start(text, idx)
    line = text[start:idx]
    return line[: len(line) - len(line.lstrip())]


def _insert_in_modules_right(text: str, masked: str) -> str:
    keys = _string_tokens(text, masked, "modules-right")
    if not keys:
        raise WaybarError('no se encontró "modules-right" en la config de Waybar')
    open_idx = masked.index("[", keys[0])
    close_idx = _matching(masked, open_idx)
    entry = json.dumps(MODULE_NAME)
    anchors = [i for i in _string_tokens(text, masked, ANCHOR_MODULE) if open_idx < i < close_idx]
    if anchors:
        start = anchors[0]
        end = start + len(json.dumps(ANCHOR_MODULE))
        has_comma = re.match(r"\s*,", masked[end:close_idx]) is not None
        own_line = not text[_line_start(text, start):start].strip()
        if not own_line:
            if has_comma:
                comma = masked.index(",", end) + 1
                return text[:comma] + f" {entry}," + text[comma:]
            return text[:end] + f", {entry}" + text[end:]
        indent = _indent_of(text, start)
        eol = text.find("\n", end)
        eol = len(text) if eol == -1 else eol
        if has_comma:
            return text[:eol] + f"\n{indent}{entry}," + text[eol:]
        return text[:end] + "," + text[end:eol] + f"\n{indent}{entry}" + text[eol:]
    inner = masked[open_idx + 1:close_idx]
    stripped = inner.strip()
    if not stripped:
        return text[:open_idx + 1] + entry + text[open_idx + 1:]
    first = open_idx + 1 + (len(inner) - len(inner.lstrip()))
    if "\n" in masked[open_idx + 1:first]:
        start = _line_start(text, first)
        return text[:start] + f"{_indent_of(text, first)}{entry},\n" + text[start:]
    return text[:first] + f"{entry}, " + text[first:]


def _add_definition(text: str, masked: str) -> str:
    start = masked.index("{")
    end = _matching(masked, start)
    keys = _string_tokens(text, masked, "modules-right")
    step_src = _indent_of(text, keys[0]) if keys else "  "
    step = step_src or "  "
    before = masked[start + 1:end].rstrip()
    needs_comma = bool(before) and not before.endswith(",")
    last = start + 1 + len(before)
    line_begin = _line_start(text, end)
    if text[line_begin:end].strip():
        compact = " ".join(line.strip() for line in _module_lines("", ""))
        pieces = (", " if needs_comma else "") + compact
        if before and not needs_comma:
            pieces = " " + compact
        return text[:last] + pieces + text[last:]
    block = "\n".join(_module_lines(step, step)) + "\n"
    if needs_comma:
        text = text[:last] + "," + text[last:]
        line_begin += 1
    return text[:line_begin] + block + text[line_begin:]


def apply_to_text(text: str) -> str:
    """Return `text` with the module registered (unchanged when already complete)."""
    masked = _mask(text)
    in_list = bool(_tokens_in_modules_right(text, masked))
    suffix_len = len(json.dumps(MODULE_NAME))
    has_definition = any(re.match(r"\s*:", masked[i + suffix_len:])
                         for i in _string_tokens(text, masked, MODULE_NAME))
    if in_list and has_definition:
        return text
    if not in_list:
        text = _insert_in_modules_right(text, masked)
        masked = _mask(text)
    if not has_definition:
        text = _add_definition(text, masked)
    _validate(text)
    return text


def _tokens_in_modules_right(text: str, masked: str) -> list[int]:
    keys = _string_tokens(text, masked, "modules-right")
    if not keys:
        return []
    open_idx = masked.index("[", keys[0])
    close_idx = _matching(masked, open_idx)
    return [i for i in _string_tokens(text, masked, MODULE_NAME) if open_idx < i < close_idx]


def _validate(text: str) -> None:
    try:
        data = _loads(text)
    except ValueError as e:
        raise WaybarError(f"la edición dejaría un JSON inválido ({e}); no se modificó nada") from e
    if not isinstance(data, dict) or MODULE_NAME not in data.get("modules-right", []) \
            or not isinstance(data.get(MODULE_NAME), dict):
        raise WaybarError("no se pudo registrar el módulo de forma segura; no se modificó nada")


# ── install ──────────────────────────────────────────────────────────────────
def default_path() -> Path:
    override = os.environ.get("SCREENAI_WAYBAR_CONFIG")
    return Path(override) if override else Path.home() / ".config/waybar/config.jsonc"


def _backup_path(path: Path) -> Path:
    bak = path.with_name(path.name + BACKUP_SUFFIX)
    if bak.exists():
        bak = path.with_name(f"{path.name}{BACKUP_SUFFIX}-{time.strftime('%Y%m%d%H%M%S')}")
    return bak


def _write_atomic(path: Path, text: str) -> None:
    target = path.resolve()
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".screenai-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def install(path: str | Path | None = None, *, assume_yes: bool = False, input_fn: Callable[[str], str] = input,
            echo: Callable[[str], None] = print, reload_fn: Callable[[], None] | None = None) -> str:
    """Register the module in a jsonc Waybar config. Returns "unchanged", "declined" or "installed"."""
    target = Path(path) if path else default_path()
    if not target.is_file():
        raise WaybarError(f"no existe la config de Waybar: {target}")
    original = target.read_text(encoding="utf-8")
    updated = apply_to_text(original)
    if updated == original:
        echo(f"✔ {MODULE_NAME} ya está en {target}")
        return "unchanged"
    diff = difflib.unified_diff(original.splitlines(), updated.splitlines(), f"{target}", f"{target} (nuevo)",
                                lineterm="", n=2)
    echo("\n".join(diff))
    if not assume_yes:
        answer = input_fn(f"¿Modificar {target}? [s/N] ").strip().lower()
        if answer not in ("s", "si", "sí", "y", "yes"):
            echo("Sin cambios.")
            return "declined"
    backup = _backup_path(target)
    shutil.copy2(target, backup)
    _write_atomic(target, updated)
    echo(f"✔ módulo añadido (respaldo en {backup})")
    (reload_fn or reload)()
    return "installed"
