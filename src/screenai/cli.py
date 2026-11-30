"""`screenai` command-line entrypoint.

Feature modules add their own subcommands by exposing `register(subparsers)`; they are listed in
PLUGIN_MODULES and skipped when missing, so this file is the only place that wires the CLI together.
"""
from __future__ import annotations

import argparse
import getpass
import importlib
import json
import re
import shutil
import sys
from pathlib import Path

from . import __version__, router
from . import config as cfgmod
from .errors import ProviderError, ScreenAIError

PLUGIN_MODULES = (
    "screenai.scheduler",
    "screenai.tools.memory",
    "screenai.stt",
    "screenai.daemon.cli",
    "screenai.setup_tui",
)


def _load(args) -> cfgmod.Config:
    return cfgmod.load(getattr(args, "config", None))


def _err(msg: str) -> int:
    print(f"screenai: {msg}", file=sys.stderr)
    return 1


def _confirmer(config: cfgmod.Config, mode: str):
    from .tools.base import DenyAll

    try:
        from .confirm import default_confirmer
    except ImportError:
        return DenyAll()
    return default_confirmer(config, mode=mode)


# ── ask ──────────────────────────────────────────────────────────────────────
def cmd_ask(args) -> int:
    from .agent import Agent
    from .notify import notify
    from .providers.base import Media
    from .tools.screen import capture

    config = _load(args)
    text = " ".join(args.text).strip()
    if text == "-":
        text = sys.stdin.read().strip()
    audio = None
    if args.audio:
        audio = Media(data=Path(args.audio).read_bytes(), mime="audio/wav")
    if not text and audio is None:
        return _err("escribe una pregunta o pasa --audio")
    images = []
    if args.screen:
        try:
            images.append(capture(config))
        except RuntimeError as e:
            return _err(str(e))

    def on_event(kind: str, data: dict) -> None:
        if args.verbose:
            print(f"· {kind}: {json.dumps(data, ensure_ascii=False, default=str)}", file=sys.stderr)

    tmp = cfgmod.runtime_dir(config)
    tmp.mkdir(parents=True, exist_ok=True)
    agent = Agent(config, confirmer=_confirmer(config, args.confirm), on_event=on_event)
    try:
        result = agent.ask(text, audio=audio, images=images)
    except ProviderError as e:
        msg = config.redact(e.user_message())
        (tmp / "error.txt").write_text(msg + "\n")
        if args.notify:
            notify("ScreenAI", f"❌ {msg}", urgency="critical")
        return _err(msg)
    except ScreenAIError as e:
        msg = config.redact(str(e))
        if args.notify:
            notify("ScreenAI", f"❌ {msg}", urgency="critical")
        return _err(msg)

    (tmp / "response.txt").write_text(result.text + "\n")
    if args.json:
        print(json.dumps({"text": result.text, "model": str(result.spec), "escalated": result.escalated,
                          "actions": result.actions}, ensure_ascii=False, default=str))
    else:
        print(result.text)
    if args.notify and config.get("ui.show_notification", True):
        notify("ScreenAI", "💬 " + result.text[:220], timeout_ms=int(config.get("ui.notification_duration", 12000)))
    if args.speak:
        from .tts import speak

        speak(result.text, config)
    return 0


# ── config ───────────────────────────────────────────────────────────────────
def cmd_config(args) -> int:
    config = _load(args)
    action = args.action
    if action == "path":
        print(config.path)
    elif action == "show":
        def walk(node, prefix=""):
            for k, v in node.items():
                key = f"{prefix}{k}"
                if isinstance(v, dict):
                    walk(v, key + ".")
                else:
                    print(f"{key} = {json.dumps(cfgmod.mask(key, v), ensure_ascii=False)}")
        walk(config.data)
    elif action == "get":
        if not args.key:
            return _err("uso: screenai config get <clave>")
        value = config.get(args.key)
        if value is None:
            return _err(f"clave no encontrada: {args.key}")
        print(json.dumps(cfgmod.mask(args.key, value), ensure_ascii=False) if not isinstance(value, str)
              else cfgmod.mask(args.key, value))
    elif action == "set":
        if not args.key or args.value is None:
            return _err("uso: screenai config set <clave> <valor>")
        value = cfgmod.parse_cli_value(args.value)
        if args.key.split(".")[-1] in cfgmod.SECRET_KEYS or cfgmod.contains_secret(value):
            return _err("para claves secretas usa: screenai provider key <proveedor>")
        cfgmod.set_value(config, args.key, value)
        problems = config.validate()
        print(f"✔ {args.key} actualizado")
        for p in problems:
            print(f"⚠ {p}")
    elif action == "unset":
        if not args.key:
            return _err("uso: screenai config unset <clave>")
        cfgmod.unset_value(config, args.key)
        print(f"✔ {args.key} vuelve al valor por defecto")
    elif action == "validate":
        problems = config.validate()
        for w in config.warnings:
            print(f"⚠ {w}")
        for p in problems:
            print(f"✘ {p}")
        if config.migrated:
            print("ℹ la config usa el formato v0.1; ejecuta `screenai config migrate` para reescribirla")
        if not problems:
            print(f"✔ configuración válida ({config.path})")
        return 1 if problems else 0
    elif action == "migrate":
        if not config.migrated:
            print("✔ la config ya está en formato v2")
            return 0
        # Dedicated backup: the rolling .toml.bak is overwritten by every later save.
        legacy = config.path.with_suffix(".toml.v1.bak")
        if not legacy.exists():
            cfgmod._write_private(legacy, config.path.read_bytes())
        cfgmod.save(config.raw, config.path)
        print(f"✔ config migrada a v2 (respaldo de la v0.1 en {legacy})")
    elif action == "init":
        if config.path.exists() and not args.force:
            return _err(f"{config.path} ya existe (usa --force para reescribirla con valores por defecto)")
        cfgmod.save({"models": {"mode": "auto", "provider": "gemini"}}, config.path)
        print(f"✔ creada {config.path}")
    return 0


# ── model / provider ─────────────────────────────────────────────────────────
def cmd_model(args) -> int:
    from .providers import get_provider

    config = _load(args)
    action = args.action
    if action == "show":
        print(f"modo:      {config.get('models.mode')}")
        print(f"proveedor: {config.get('models.provider')}")
        if config.get("models.mode") == "fixed":
            print(f"fijo:      {config.get('models.fixed')}")
        for tier in ("fast", "deep"):
            try:
                print(f"{tier:<10} {router.resolve(config, tier) if config.get('models.mode') == 'auto' else '-'}")
            except ProviderError as e:
                print(f"{tier:<10} ✘ {e}")
        fb = config.get("models.fallback") or []
        print(f"fallback:  {', '.join(fb) if fb else '(ninguno)'}")
        return 0
    if action == "list":
        provider_name = args.provider or config.get("models.provider")
        try:
            names = get_provider(provider_name, config).list_models()
        except ProviderError as e:
            return _err(config.redact(e.user_message()))
        for n in names:
            print(n)
        return 0
    if action == "set":
        if len(args.values) != 2 or args.values[0] not in ("fast", "deep", "vision_model"):
            return _err("uso: screenai model set fast|deep|vision_model <modelo> [--provider X]")
        tier, model = args.values
        provider_name = args.provider or config.get("models.provider")
        cfgmod.set_value(config, f"models.{provider_name}.{tier}", model)
        print(f"✔ {provider_name}.{tier} = {model}")
        return 0
    if action == "mode":
        if not args.values or args.values[0] not in ("auto", "fixed"):
            return _err("uso: screenai model mode auto | screenai model mode fixed <proveedor:modelo>")
        mode = args.values[0]
        if mode == "fixed":
            if len(args.values) < 2:
                return _err("indica el modelo: screenai model mode fixed claude:claude-opus-5-5")
            spec = router.parse_spec(args.values[1], config.get("models.provider"), "fixed")
            cfgmod.set_value(config, "models.fixed", str(spec))
        cfgmod.set_value(config, "models.mode", mode)
        print(f"✔ modo {mode}" + (f" → {config.get('models.fixed')}" if mode == "fixed" else ""))
        return 0
    if action == "provider":
        if not args.values or args.values[0] not in cfgmod.PROVIDERS:
            return _err(f"uso: screenai model provider {'|'.join(cfgmod.PROVIDERS)}")
        cfgmod.set_value(config, "models.provider", args.values[0])
        print(f"✔ proveedor activo: {args.values[0]}")
        return 0
    if action == "fallback":
        specs = [str(router.parse_spec(v, config.get("models.provider"), "fallback")) for v in args.values]
        cfgmod.set_value(config, "models.fallback", specs)
        print("✔ fallback: " + (", ".join(specs) if specs else "(ninguno)"))
        return 0
    return _err(f"acción desconocida: {action}")


def cmd_provider(args) -> int:
    config = _load(args)
    if args.action == "key":
        if args.name not in ("gemini", "claude", "openai"):
            return _err("uso: screenai provider key gemini|claude|openai")
        key = sys.stdin.readline().strip() if args.stdin else getpass.getpass(f"API key de {args.name}: ").strip()
        if not key:
            return _err("API key vacía; no se cambió nada")
        cfgmod.set_value(config, f"providers.{args.name}.api_key", key)
        print(f"✔ API key de {args.name} guardada en {config.path} (permisos 600)")
        return 0
    if args.action == "show":
        for name in cfgmod.PROVIDERS:
            settings = {k: cfgmod.mask(k, v) for k, v in config.provider_settings(name).items()}
            has_key = "sí" if config.api_key(name) else "no"
            extra = "" if name == "ollama" else f"  key={has_key}"
            print(f"{name:<7}{extra}  {json.dumps(settings, ensure_ascii=False)}")
        return 0
    return _err(f"acción desconocida: {args.action}")


# ── actions / sites ──────────────────────────────────────────────────────────
def cmd_actions(args) -> int:
    from .tools import build_toolbox, policy_for

    config = _load(args)
    if args.action == "list":
        box = build_toolbox(config)
        for name, tool in sorted(box.items()):
            print(f"{name:<18} {policy_for(config, tool)}")
        return 0
    if args.action == "set":
        if args.policy not in cfgmod.POLICIES or not args.tool:
            return _err("uso: screenai actions set <herramienta> ask|allow|deny")
        cfgmod.set_value(config, f"actions.{args.tool}", args.policy)
        print(f"✔ {args.tool} → {args.policy}")
        return 0
    return _err(f"acción desconocida: {args.action}")


def cmd_site(args) -> int:
    config = _load(args)
    if args.action == "list":
        for name, tpl in sorted((config.get("sites") or {}).items()):
            print(f"{name:<14} {tpl}")
        return 0
    if args.action == "add":
        if not args.name or not args.url:
            return _err("uso: screenai site add <nombre> <url con {q}>")
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", args.name.lower()):
            return _err("el nombre solo puede tener letras, números, '-' o '_' (sin puntos ni espacios)")
        if not args.url.startswith(("https://", "http://")) or "{q}" not in args.url:
            return _err("la URL debe empezar por http(s):// y contener {q}")
        cfgmod.set_value(config, f"sites.{args.name.lower()}", args.url)
        print(f"✔ sitio {args.name.lower()} agregado")
        return 0
    if args.action == "rm":
        if not args.name:
            return _err("uso: screenai site rm <nombre>")
        cfgmod.unset_value(config, f"sites.{args.name.lower()}")
        print(f"✔ sitio {args.name.lower()} eliminado (los sitios por defecto reaparecen)")
        return 0
    return _err(f"acción desconocida: {args.action}")


# ── doctor ───────────────────────────────────────────────────────────────────
DEPENDENCIES = (
    ("grim", "grim", "captura de pantalla"),
    ("pw-record", "pipewire", "grabación de voz"),
    ("notify-send", "libnotify", "notificaciones"),
    ("espeak-ng", "espeak-ng", "voz de respaldo"),
    ("xdg-open", "xdg-utils", "abrir sitios"),
    ("gtk-launch", "gtk3", "lanzar apps"),
    ("hyprctl", "hyprland", "atajos"),
    ("systemctl", "systemd", "recordatorios"),
    ("gum", "gum", "TUI de configuración"),
    ("memoseb", "npm i -g memoseb", "memoria"),
)


def cmd_doctor(args) -> int:
    config = _load(args)
    bad = 0
    print("Dependencias:")
    for binary, pkg, purpose in DEPENDENCIES:
        found = shutil.which(binary)
        mark = "✔" if found else "✘"
        hint = "" if found else (f"  → sudo pacman -S {pkg}" if " " not in pkg else f"  → {pkg}")
        print(f"  {mark} {binary:<12} {purpose}{hint}")
        bad += 0 if found else 1
    launchers = [b for b in ("omarchy-launch-walker", "walker", "wofi", "rofi") if shutil.which(b)]
    print(f"  {'✔' if launchers else '✘'} lanzador     {', '.join(launchers) or 'instala walker, wofi o rofi'}")
    print("\nConfiguración:")
    problems = config.validate()
    for w in config.warnings:
        print(f"  ⚠ {w}")
    for p in problems:
        print(f"  ✘ {p}")
    if not problems:
        print(f"  ✔ {config.path}")
    print("\nModelos:")
    for tier in ("fast", "deep"):
        try:
            spec = router.resolve(config, tier)
        except ProviderError as e:
            print(f"  ✘ {tier}: {e}")
            continue
        needs_key = spec.provider != "ollama" and not config.api_key(spec.provider)
        print(f"  {'✘' if needs_key else '✔'} {tier}: {spec}" + ("  (falta API key)" if needs_key else ""))
        if config.get("models.mode") == "fixed":
            break
    return 1 if problems else 0


# ── parser ───────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="screenai", description="Asistente de escritorio para Hyprland")
    p.add_argument("--config", help="ruta alternativa a config.toml")
    p.add_argument("--version", action="version", version=f"screenai {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<comando>")

    a = sub.add_parser("ask", help="hacer una petición (texto o --audio)")
    a.add_argument("text", nargs="*", help="pregunta u orden ('-' lee de stdin)")
    a.add_argument("--screen", action="store_true", help="adjuntar una captura desde el inicio")
    a.add_argument("--audio", help="archivo WAV con la petición por voz")
    a.add_argument("--speak", action="store_true", help="leer la respuesta en voz alta")
    a.add_argument("--notify", action="store_true", help="mostrar notificaciones")
    a.add_argument("--json", action="store_true")
    a.add_argument("--confirm", choices=("auto", "panel", "notify", "zenity", "terminal"), default="auto",
                   help="cómo pedir permiso para acciones")
    a.add_argument("-v", "--verbose", action="store_true")
    a.set_defaults(func=cmd_ask)

    c = sub.add_parser("config", help="ver o cambiar la configuración")
    c.add_argument("action", choices=("path", "show", "get", "set", "unset", "validate", "migrate", "init"))
    c.add_argument("key", nargs="?")
    c.add_argument("value", nargs="?")
    c.add_argument("--force", action="store_true")
    c.set_defaults(func=cmd_config)

    m = sub.add_parser("model", help="modelos: show | list | set | mode | provider | fallback")
    m.add_argument("action", choices=("show", "list", "set", "mode", "provider", "fallback"))
    m.add_argument("values", nargs="*")
    m.add_argument("--provider", choices=cfgmod.PROVIDERS)
    m.set_defaults(func=cmd_model)

    pr = sub.add_parser("provider", help="credenciales de proveedores")
    pr.add_argument("action", choices=("key", "show"))
    pr.add_argument("name", nargs="?")
    pr.add_argument("--stdin", action="store_true", help="leer la API key de stdin")
    pr.set_defaults(func=cmd_provider)

    ac = sub.add_parser("actions", help="permisos de herramientas (ask|allow|deny)")
    ac.add_argument("action", choices=("list", "set"))
    ac.add_argument("tool", nargs="?")
    ac.add_argument("policy", nargs="?")
    ac.set_defaults(func=cmd_actions)

    s = sub.add_parser("site", help="sitios para buscar (plantillas con {q})")
    s.add_argument("action", choices=("list", "add", "rm"))
    s.add_argument("name", nargs="?")
    s.add_argument("url", nargs="?")
    s.set_defaults(func=cmd_site)

    d = sub.add_parser("doctor", help="comprobar dependencias, config y modelos")
    d.set_defaults(func=cmd_doctor)

    for module_name in PLUGIN_MODULES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        register = getattr(module, "register", None)
        if register:
            register(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except cfgmod.ConfigError as e:
        return _err(str(e))
    except ProviderError as e:
        return _err(e.user_message())
    except ScreenAIError as e:
        return _err(str(e))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
