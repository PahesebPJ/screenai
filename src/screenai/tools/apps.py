"""Launch installed desktop applications (`launch_app`) from the XDG `.desktop` index.

The model only supplies a free-text name; it is resolved against the index and the application is started
through its desktop id (gtk-launch / gio / uwsm-app). The `Exec=` line is never executed by this module.
"""
from __future__ import annotations

import configparser
import logging
import os
import re
import shutil
import subprocess
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Config
from ..providers.base import ToolSpec
from .base import Tool, ToolArgumentError, ToolContext, ToolOutput, require_str

log = logging.getLogger(__name__)

MAX_DESKTOP_FILE = 1_000_000
MAX_CANDIDATES = 5
FLATPAK_SYSTEM_DIR = Path("/var/lib/flatpak/exports/share/applications")


@dataclass(frozen=True)
class DesktopApp:
    desktop_id: str  # includes the ".desktop" suffix
    path: Path
    name: str
    aliases: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()

    @property
    def stem(self) -> str:
        return self.desktop_id.removesuffix(".desktop")


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", stripped).strip()


def _compact(text: str) -> str:
    return text.replace(" ", "")


def application_dirs() -> list[Path]:
    home = Path.home()
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    data_dirs = [Path(p) for p in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if p]
    roots = [data_home, *data_dirs]
    dirs = [r / "applications" for r in roots]
    dirs += [home / ".local/share/flatpak/exports/share/applications",
             FLATPAK_SYSTEM_DIR]
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _split_list(value: str) -> list[str]:
    return [p.strip() for p in value.split(";") if p.strip()]


def _parse(path: Path, desktop_id: str) -> DesktopApp | None:
    try:
        if path.stat().st_size > MAX_DESKTOP_FILE:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
        parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",),
                                           comment_prefixes=("#",), allow_no_value=True)
        parser.optionxform = str  # type: ignore[assignment,method-assign]  # keys like Name[es] are case-sensitive
        parser.read_string(text)
    except (OSError, configparser.Error) as e:
        log.debug("skipping %s: %s", path, e)
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    entry = parser["Desktop Entry"]
    if (entry.get("Type") or "").strip() != "Application":
        return None
    if any((entry.get(k) or "").strip().lower() == "true" for k in ("NoDisplay", "Hidden")):
        return None
    name = (entry.get("Name") or "").strip()
    if not name:
        return None
    alias_keys = [k for k in entry if k == "GenericName" or k.startswith(("Name[es", "GenericName[es"))]
    aliases = [(entry.get(k) or "").strip() for k in alias_keys]
    keywords: list[str] = []
    for k in entry:
        if k == "Keywords" or k.startswith("Keywords[es"):
            keywords += _split_list(entry.get(k) or "")
    return DesktopApp(desktop_id=desktop_id, path=path, name=name,
                      aliases=tuple(a for a in aliases if a and a != name), keywords=tuple(keywords))


def build_index(dirs: list[Path] | None = None) -> list[DesktopApp]:
    apps: list[DesktopApp] = []
    seen_ids: set[str] = set()
    for base in dirs if dirs is not None else application_dirs():
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.desktop")):
            desktop_id = path.relative_to(base).as_posix().replace("/", "-")
            if desktop_id in seen_ids:
                continue
            seen_ids.add(desktop_id)
            if not path.is_file():
                continue
            app = _parse(path, desktop_id)
            if app:
                apps.append(app)
    return apps


_index: list[DesktopApp] | None = None
_index_lock = threading.Lock()


def get_index() -> list[DesktopApp]:
    global _index
    with _index_lock:
        if _index is None:
            _index = build_index()
        return _index


def reset_index() -> None:
    global _index
    with _index_lock:
        _index = None


# match tiers, best first
EXACT, PREFIX, SUBSTRING, KEYWORD = 4, 3, 2, 1


def _tier(app: DesktopApp, query: str) -> int:
    names = [normalize(n) for n in (app.name, *app.aliases)]
    ids = [normalize(app.stem), normalize(app.stem.rsplit(".", 1)[-1])]
    compact_q = _compact(query)
    if any(query == c or compact_q == _compact(c) for c in (*names, *ids)):
        return EXACT
    if any(n.startswith(query) for n in names):
        return PREFIX
    if any(query in n for n in (*names, ids[0])):
        return SUBSTRING
    if any(query == normalize(k) or query in normalize(k) for k in app.keywords):
        return KEYWORD
    return 0


def find_apps(index: list[DesktopApp], name: str) -> list[DesktopApp]:
    """Best-matching apps (all sharing the top tier), de-duplicated by display name."""
    query = normalize(name)
    if not query:
        return []
    scored = [(t, app) for app in index if (t := _tier(app, query))]
    if not scored:
        return []
    best = max(t for t, _ in scored)
    out: list[DesktopApp] = []
    seen: set[str] = set()
    for t, app in scored:
        key = normalize(app.name)
        if t == best and key not in seen:
            seen.add(key)
            out.append(app)
    return out


def resolve(name: str) -> DesktopApp:
    matches = find_apps(get_index(), name)
    if not matches:
        raise ToolArgumentError(f"no encontré ninguna aplicación instalada llamada '{name[:60]}'")
    if len(matches) > 1:
        listing = ", ".join(f"«{a.name}»" for a in matches[:MAX_CANDIDATES])
        raise ToolArgumentError(f"'{name[:60]}' es ambiguo; podría ser: {listing}. Pregunta al usuario cuál.")
    return matches[0]


_uwsm_ok: bool | None = None


def _uwsm_ready() -> bool:
    global _uwsm_ok
    if _uwsm_ok is None:
        _uwsm_ok = False
        if shutil.which("uwsm-app"):
            try:
                done = subprocess.run(["uwsm-app", "ping"], capture_output=True, timeout=3, check=False)
                _uwsm_ok = done.returncode == 0
            except (OSError, subprocess.SubprocessError):
                _uwsm_ok = False
    return _uwsm_ok


def _launch_command(app: DesktopApp) -> list[str] | None:
    if _uwsm_ready():
        return ["uwsm-app", "--", app.desktop_id]
    if shutil.which("gtk-launch"):
        return ["gtk-launch", app.stem]
    if shutil.which("gio"):
        return ["gio", "launch", str(app.path)]
    return None


def _launch(app: DesktopApp) -> None:
    """Start the app detached. Raises FileNotFoundError when no launcher is available."""
    cmd = _launch_command(app)
    if cmd is None:
        raise FileNotFoundError("gtk-launch")
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()


def _describe(args: dict[str, Any]) -> str:
    app = resolve(require_str(args, "name", max_len=100))
    return f"Abrir la aplicación «{app.name}» ({app.desktop_id})"


def _run(args: dict[str, Any], _ctx: ToolContext) -> ToolOutput:
    try:
        app = resolve(require_str(args, "name", max_len=100))
    except ToolArgumentError as e:
        return ToolOutput(text=str(e), is_error=True)
    try:
        _launch(app)
    except FileNotFoundError:
        return ToolOutput(text="No hay lanzador de aplicaciones (sudo pacman -S gtk3 glib2)", is_error=True)
    except OSError as e:
        return ToolOutput(text=f"No se pudo abrir «{app.name}» ({type(e).__name__})", is_error=True)
    return ToolOutput(text=f"Aplicación «{app.name}» lanzada.")


SPEC = ToolSpec(
    name="launch_app",
    description=("Abre una aplicación instalada en el escritorio del usuario por su nombre "
                 "(p. ej. 'Spotify', 'Firefox', 'Terminal'). Si el nombre es ambiguo o no existe, "
                 "recibirás candidatos: pregunta al usuario. Para sitios web usa open_site u open_url."),
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "description": "Nombre de la aplicación"},
    }, "required": ["name"]},
)


def tools(config: Config) -> list[Tool]:
    return [Tool(spec=SPEC, run=_run, describe=_describe)]
