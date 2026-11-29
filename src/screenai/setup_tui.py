"""`screenai setup`: interactive configuration with gum (charmbracelet/gum).

Every change goes through the regular CLI commands (`cli.main([...])`) so the TUI never duplicates
validation logic and stays in sync with what `screenai <cmd>` does.
"""
from __future__ import annotations

import shutil
import subprocess
import sys

from . import config as cfgmod

BACK = "← Volver"


class GumMissing(RuntimeError):
    pass


def _gum(*args: str, capture: bool = True) -> tuple[int, str]:
    if not shutil.which("gum"):
        raise GumMissing("gum no está instalado (sudo pacman -S gum)")
    proc = subprocess.run(["gum", *args], stdout=subprocess.PIPE if capture else None, text=True, check=False)
    return proc.returncode, (proc.stdout or "").strip()


def choose(header: str, options: list[str]) -> str | None:
    code, out = _gum("choose", "--header", header, *options)
    return out if code == 0 and out and out != BACK else None


def ask(prompt: str, value: str = "", *, password: bool = False) -> str | None:
    args = ["input", "--prompt", f"{prompt}: ", "--width", "80"]
    if value:
        args += ["--value", value]
    if password:
        args.append("--password")
    code, out = _gum(*args)
    return out if code == 0 else None


def confirm(question: str) -> bool:
    code, _ = _gum("confirm", question, capture=False)
    return code == 0


def run(argv: list[str]) -> int:
    from .cli import main

    print(f"$ screenai {' '.join(argv)}")
    try:
        code = main(argv)
    except SystemExit as e:  # argparse rejects some inputs (e.g. text starting with '-'); stay in the TUI
        code = e.code if isinstance(e.code, int) else 2
    _gum("style", "--faint", "(Enter para continuar)", capture=False)
    input()
    return code


class Setup:
    def __init__(self, config_path: str | None) -> None:
        self.config_path = config_path

    def cfg(self) -> cfgmod.Config:
        return cfgmod.load(self.config_path)

    def argv(self, *args: str) -> list[str]:
        return (["--config", self.config_path] if self.config_path else []) + list(args)

    # ── sections ─────────────────────────────────────────────────────────────
    def models(self) -> None:
        while True:
            cfg = self.cfg()
            provider = cfg.get("models.provider")
            mode = cfg.get("models.mode")
            choice = choose(
                f"Modelos — modo {mode}, proveedor {provider}",
                ["Ver configuración actual", "Cambiar proveedor activo", "Modo auto (rápido + profundo)",
                 "Modo fijo (un solo modelo)", "Elegir modelo rápido", "Elegir modelo profundo",
                 "Modelo de visión (Ollama)", "Fallback ante 429/503", BACK])
            if choice is None:
                return
            if choice.startswith("Ver"):
                run(self.argv("model", "show"))
            elif choice.startswith("Cambiar proveedor"):
                p = choose("Proveedor activo", [*cfgmod.PROVIDERS, BACK])
                if p:
                    run(self.argv("model", "provider", p))
            elif choice.startswith("Modo auto"):
                run(self.argv("model", "mode", "auto"))
            elif choice.startswith("Modo fijo"):
                spec = ask("proveedor:modelo", cfg.get("models.fixed") or f"{provider}:")
                if spec:
                    run(self.argv("model", "mode", "fixed", spec))
            elif choice.startswith("Elegir modelo"):
                tier = "fast" if "rápido" in choice else "deep"
                model = self._pick_model(cfg, provider, cfg.get(f"models.{provider}.{tier}", ""))
                if model:
                    run(self.argv("model", "set", tier, model, "--provider", provider))
            elif choice.startswith("Modelo de visión"):
                model = self._pick_model(cfg, "ollama", cfg.get("models.ollama.vision_model", ""))
                if model:
                    run(self.argv("model", "set", "vision_model", model, "--provider", "ollama"))
            elif choice.startswith("Fallback"):
                current = ", ".join(cfg.get("models.fallback") or [])
                text = ask("lista proveedor:modelo separada por comas (vacío = ninguno)", current)
                if text is not None:
                    run(self.argv("model", "fallback", *[s.strip() for s in text.split(",") if s.strip()]))

    def _pick_model(self, cfg: cfgmod.Config, provider: str, current: str) -> str | None:
        from .errors import ProviderError
        from .providers import get_provider

        names: list[str] = []
        try:
            names = get_provider(provider, cfg).list_models()
        except ProviderError as e:
            print(f"No se pudo listar modelos de {provider}: {cfg.redact(e.user_message())}", file=sys.stderr)
        if names:
            options = [*names[:60], "✎ Escribir otro…", BACK]
            pick = choose(f"Modelos de {provider} (actual: {current or '—'})", options)
            if pick and not pick.startswith("✎"):
                return pick
            if pick is None:
                return None
        return ask(f"modelo de {provider} (también vale proveedor:modelo)", current)

    def keys(self) -> None:
        cfg = self.cfg()
        options = [f"{p} ({'configurada' if cfg.api_key(p) else 'sin key'})" for p in ("gemini", "claude", "openai")]
        pick = choose("API keys (se guardan con permisos 600)", [*options, "Ollama / servidor local", BACK])
        if pick is None:
            return
        if pick.startswith("Ollama"):
            host = ask("host de Ollama", cfg.get("providers.ollama.host"))
            if host:
                run(self.argv("config", "set", "providers.ollama.host", host))
            keep = ask("keep_alive (cuánto queda cargado en VRAM)", cfg.get("providers.ollama.keep_alive"))
            if keep:
                run(self.argv("config", "set", "providers.ollama.keep_alive", keep))
            base = ask("base_url OpenAI-compatible (LM Studio/llama-server; vacío = OpenAI)",
                       cfg.get("providers.openai.base_url", ""))
            if base is not None:
                run(self.argv("config", "set", "providers.openai.base_url", base))
            return
        provider = pick.split(" ")[0]
        key = ask(f"API key de {provider}", password=True)
        if not key:
            return
        proc_cfg = self.cfg()
        cfgmod.set_value(proc_cfg, f"providers.{provider}.api_key", key)
        print(f"✔ API key de {provider} guardada en {proc_cfg.path}")

    def actions(self) -> None:
        from .tools import build_toolbox, policy_for

        while True:
            cfg = self.cfg()
            box = build_toolbox(cfg)
            options = [f"{n:<18} {policy_for(cfg, t)}" for n, t in sorted(box.items())]
            pick = choose("Permisos: ask = preguntar · allow = sin preguntar · deny = desactivada", [*options, BACK])
            if pick is None:
                return
            name = pick.split()[0]
            policy = choose(f"Permiso para {name}", ["ask", "allow", "deny", BACK])
            if policy == "allow" and name in ("open_url", "launch_app", "open_site") and \
                    not confirm(f"¿Permitir que {name} se ejecute sin preguntarte?"):
                continue
            if policy:
                run(self.argv("actions", "set", name, policy))

    def sites(self) -> None:
        while True:
            cfg = self.cfg()
            sites = cfg.get("sites") or {}
            pick = choose("Sitios de búsqueda", ["Agregar sitio", *[f"Quitar {n}" for n in sorted(sites)], BACK])
            if pick is None:
                return
            if pick == "Agregar sitio":
                name = ask("nombre (p. ej. twitch)")
                url = ask("URL con {q} (p. ej. https://www.twitch.tv/search?term={q})")
                if name and url:
                    run(self.argv("site", "add", name, url))
            else:
                run(self.argv("site", "rm", pick.removeprefix("Quitar ")))

    def reminders(self) -> None:
        while True:
            pick = choose("Recordatorios (solo suenan si el PC está encendido a esa hora)",
                          ["Ver recordatorios", "Nuevo recordatorio", "Borrar recordatorio", "Probar uno ahora", BACK])
            if pick is None:
                return
            if pick.startswith("Ver"):
                run(self.argv("remind", "list"))
            elif pick.startswith("Nuevo"):
                when = ask("hora HH:MM")
                text = ask("texto del recordatorio")
                if not when or not text:
                    continue
                kind = choose("¿Cuándo?", ["Todos los días", "Días laborables", "Fines de semana",
                                           "Días concretos", "Una sola vez (fecha)", BACK])
                extra: list[str] = []
                if kind == "Días laborables":
                    extra = ["--days", "laborables"]
                elif kind == "Fines de semana":
                    extra = ["--days", "fines"]
                elif kind == "Días concretos":
                    days = ask("días separados por coma (lun,mar,mie,jue,vie,sab,dom)")
                    extra = ["--days", days] if days else []
                elif kind and kind.startswith("Una sola"):
                    date = ask("fecha YYYY-MM-DD")
                    extra = ["--date", date] if date else []
                elif kind is None:
                    continue
                run(self.argv("remind", "add", when, *text.split(), *extra))
            elif pick.startswith("Borrar"):
                rid = ask("id del recordatorio (ver la lista)")
                if rid:
                    run(self.argv("remind", "rm", rid))
            elif pick.startswith("Probar"):
                rid = ask("id del recordatorio")
                if rid:
                    run(self.argv("remind", "fire", rid))

    def voice(self) -> None:
        cfg = self.cfg()
        pick = choose("Voz", [f"Transcripción (STT): {cfg.get('stt.engine')}",
                              f"Lectura en voz alta: {'sí' if cfg.get('tts.enabled') else 'no'}",
                              f"Motor TTS: {cfg.get('tts.engine')}", "Instalar Whisper local (opcional)", BACK])
        if pick is None:
            return
        if pick.startswith("Transcripción"):
            engine = choose("Motor de transcripción cuando el modelo no acepta audio",
                            ["auto", "gemini", "openai", "whisper", BACK])
            if engine:
                run(self.argv("stt", "set", engine))
        elif pick.startswith("Lectura"):
            run(self.argv("config", "set", "tts.enabled", "false" if cfg.get("tts.enabled") else "true"))
        elif pick.startswith("Motor TTS"):
            engine = choose("Motor TTS", ["piper", "espeak", "none", BACK])
            if engine:
                run(self.argv("config", "set", "tts.engine", f'"{engine}"'))
        elif pick.startswith("Instalar Whisper"):
            run(self.argv("stt", "enable-whisper"))

    def memory(self) -> None:
        cfg = self.cfg()
        pick = choose(f"Memoria propia ({cfg.get('memory.db')})",
                      [f"Activada: {'sí' if cfg.get('memory.enabled') else 'no'} (cambiar)", "Buscar en la memoria",
                       "Estadísticas", "Exportar a JSON", BACK])
        if pick is None:
            return
        if pick.startswith("Activada"):
            run(self.argv("config", "set", "memory.enabled", "false" if cfg.get("memory.enabled") else "true"))
        elif pick.startswith("Buscar"):
            q = ask("¿qué buscas?")
            if q:
                run(self.argv("memory", "recall", q))
        elif pick.startswith("Estad"):
            run(self.argv("memory", "stats"))
        elif pick.startswith("Exportar"):
            run(self.argv("memory", "export"))

    def panel(self) -> None:
        pick = choose("Chat y Waybar", ["Abrir / ocultar el chat", "Ver módulo para Waybar",
                                        "Instalar ícono en Waybar", "Activar/desactivar atajos de Hyprland", BACK])
        if pick is None:
            return
        if pick.startswith("Abrir"):
            run(self.argv("chat"))
        elif pick.startswith("Ver módulo"):
            run(self.argv("waybar", "snippet"))
        elif pick.startswith("Instalar"):
            run(self.argv("waybar", "install"))
        elif pick.startswith("Activar"):
            toggle = shutil.which("screenai-toggle")
            if toggle:
                subprocess.run([toggle], check=False)
            else:
                print("screenai-toggle no está instalado (ejecuta install.sh)")

    def loop(self) -> int:
        sections = {
            "🧠 Modelos y proveedor": self.models,
            "🔑 API keys y servidores locales": self.keys,
            "🛡  Permisos de acciones": self.actions,
            "🌐 Sitios de búsqueda": self.sites,
            "⏰ Recordatorios": self.reminders,
            "🎙  Voz (STT / TTS)": self.voice,
            "💾 Memoria": self.memory,
            "💬 Chat, Waybar y atajos": self.panel,
            "🩺 Diagnóstico": lambda: run(self.argv("doctor")),
        }
        while True:
            pick = choose("ScreenAI — configuración", [*sections, "Salir"])
            if pick is None or pick == "Salir":
                return 0
            sections[pick]()


def cmd_setup(args) -> int:
    try:
        return Setup(args.config).loop()
    except GumMissing as e:
        print(f"screenai: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        return 130


def register(sub) -> None:
    p = sub.add_parser("setup", help="configuración interactiva (TUI con gum)")
    p.set_defaults(func=cmd_setup)
