"""Open websites in the user's default browser (`open_site`, `open_url`).

Tool arguments are untrusted (they may be influenced by on-screen content), so every URL is rebuilt and
validated here, shown verbatim in the confirmation, and handed to `xdg-open` as a single argv element.
"""
from __future__ import annotations

import subprocess
import threading
import unicodedata
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

from ..config import Config
from ..providers.base import ToolSpec
from .base import Tool, ToolArgumentError, ToolContext, ToolOutput, require_str

MAX_QUERY = 200
MAX_URL = 2000
DISPLAY_NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "github": "GitHub"}


def _launch(url: str) -> None:
    """Hand the URL to the desktop's opener. Raises FileNotFoundError when xdg-open is missing."""
    proc = subprocess.Popen(["xdg-open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()


def normalize_name(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if c.isalnum() and not unicodedata.combining(c))


def _has_control(text: str) -> bool:
    return any(unicodedata.category(c).startswith("C") for c in text)


def validate_url(url: str) -> str:
    """Return `url` if it is a plain http(s) URL with a host; raise ToolArgumentError otherwise."""
    if len(url) > MAX_URL:
        raise ToolArgumentError(f"la URL es demasiado larga (máx. {MAX_URL})")
    if any(c.isspace() or c == "\\" for c in url) or _has_control(url):
        raise ToolArgumentError("la URL contiene espacios o caracteres no permitidos")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port
    except ValueError:
        raise ToolArgumentError("URL mal formada") from None
    if parts.scheme not in ("http", "https"):
        raise ToolArgumentError("solo se permiten URLs http o https")
    if not host:
        raise ToolArgumentError("la URL no tiene dominio")
    if "@" in parts.netloc:
        raise ToolArgumentError("la URL no puede incluir usuario o contraseña")
    if not host.isascii():
        raise ToolArgumentError("el dominio debe estar en formato ASCII (punycode)")
    return url


def _sites(config: Config) -> dict[str, str]:
    raw = config.get("sites") or {}
    return {str(k): v for k, v in raw.items() if isinstance(v, str) and "{q}" in v}


def _origin(template: str) -> str:
    parts = urlsplit(template)
    return f"{parts.scheme}://{parts.netloc}/"


def build_site_url(template: str, query: str) -> str:
    if not query:
        return validate_url(_origin(template))
    in_path = "{q}" in urlsplit(template).path
    encoded = quote(query, safe="") if in_path else quote_plus(query)
    return validate_url(template.replace("{q}", encoded))


def _resolve_site(sites: dict[str, str], name: str) -> tuple[str, str]:
    wanted = normalize_name(name)
    for key, template in sites.items():
        if normalize_name(key) == wanted and wanted:
            return key, template
    raise ToolArgumentError(f"sitio desconocido '{name[:40]}'. Disponibles: {', '.join(sites)}")


def _display(key: str) -> str:
    return DISPLAY_NAMES.get(key.casefold(), key[:1].upper() + key[1:])


def _plan_site(sites: dict[str, str], args: dict[str, Any]) -> tuple[str, str, str]:
    site = require_str(args, "site", max_len=60)
    query = require_str(args, "query", max_len=MAX_QUERY, optional=True)
    if _has_control(query):
        raise ToolArgumentError("'query' contiene caracteres de control")
    key, template = _resolve_site(sites, site)
    return key, query, build_site_url(template, query)


def _plan_url(args: dict[str, Any]) -> str:
    return validate_url(require_str(args, "url", max_len=MAX_URL + 1))


def _open(url: str) -> ToolOutput:
    try:
        _launch(url)
    except FileNotFoundError:
        return ToolOutput(text="xdg-open no está instalado (sudo pacman -S xdg-utils)", is_error=True)
    except OSError as e:
        return ToolOutput(text=f"No se pudo abrir el navegador ({type(e).__name__})", is_error=True)
    return ToolOutput(text=f"Abierto en el navegador: {url}")


def _site_tool(sites: dict[str, str]) -> Tool:
    names = list(sites)

    def describe(args: dict[str, Any]) -> str:
        key, query, url = _plan_site(sites, args)
        if query:
            return f"Abrir {_display(key)} y buscar «{query}»\n{url}"
        return f"Abrir {_display(key)}\n{url}"

    def run(args: dict[str, Any], _ctx: ToolContext) -> ToolOutput:
        return _open(_plan_site(sites, args)[2])

    spec = ToolSpec(
        name="open_site",
        description=("Abre un sitio web conocido en el navegador del usuario y, si se indica, busca algo en él "
                     "(p. ej. 'abre YouTube y busca lofi'). Sitios disponibles: " + ", ".join(names) +
                     ". Para cualquier otro sitio usa open_url."),
        parameters={"type": "object", "properties": {
            "site": {"type": "string", "enum": names, "description": "Nombre del sitio"},
            "query": {"type": "string", "description": "Texto a buscar; vacío para solo abrir el sitio"},
        }, "required": ["site"]},
    )
    return Tool(spec=spec, run=run, describe=describe)


def _url_describe(args: dict[str, Any]) -> str:
    return f"Abrir en el navegador\n{_plan_url(args)}"


def _url_run(args: dict[str, Any], _ctx: ToolContext) -> ToolOutput:
    return _open(_plan_url(args))


URL_SPEC = ToolSpec(
    name="open_url",
    description="Abre una URL http o https concreta en el navegador del usuario.",
    parameters={"type": "object", "properties": {
        "url": {"type": "string", "description": "URL completa que empieza por http:// o https://"},
    }, "required": ["url"]},
)


def tools(config: Config) -> list[Tool]:
    out: list[Tool] = []
    sites = _sites(config)
    if sites:
        out.append(_site_tool(sites))
    out.append(Tool(spec=URL_SPEC, run=_url_run, describe=_url_describe))
    return out
