# ScreenAI 🤖🔊

> Pulsa un atajo, habla o escribe, y el asistente responde en voz y, si hace falta, mira tu pantalla o actúa en el escritorio.

**ScreenAI v0.2** es un asistente de escritorio para **Arch Linux / Omarchy (Hyprland + Wayland)**. Usa un modelo de lenguaje
(Gemini, Claude, OpenAI o modelos locales con Ollama / LM Studio) con herramientas: captura de pantalla bajo demanda,
apertura de sitios y aplicaciones, memoria a largo plazo y recordatorios. Todas las acciones sensibles piden permiso.

## Características

- **Captura bajo demanda:** el modelo llama a `capture_screen` solo cuando la petición lo necesita (JPEG por defecto).
- **Modelos intercambiables:** `auto` (rápido, con escalado a un modelo profundo) o `fixed`; proveedores `gemini`, `claude`, `openai` (incluido cualquier servidor compatible) y `ollama`.
- **Acciones de escritorio:** abrir sitios (`open_site`), URLs (`open_url`) y aplicaciones instaladas (`launch_app`), con permisos `ask|allow|deny`.
- **Memoria y recordatorios:** memoria propia basada en memoseb y avisos con timers de `systemd --user`.
- **Voz y chat:** voz a texto nativa o local (Whisper, opcional), panel de chat GTK4 opcional e integración con Waybar.

## Atajos

Tras instalar, **los atajos vienen desactivados** para que `Super+V` siga pegando. Actívalos con `screenai-toggle on`
(o con `Super+Alt+V`).

| Atajo | Acción | Script / comando |
|-------|--------|------------------|
| `Super+Alt+V` | Activar / desactivar atajos de ScreenAI | `screenai-toggle` |
| `Super+V` | Voz (pulsa para grabar, pulsa otra vez para enviar) | `screenai-voice` |
| `Super+Shift+V` | Voz (mismo comportamiento) | `screenai-voice` |
| `Super+Shift+S` | Menú de prompts | `screenai-menu` |
| `Super+Shift+A` | Abrir / ocultar el chat | `screenai chat` |

## Instalación rápida

### Para personas

```bash
cd /ruta/a/screenai
bash install.sh              # añade --yes para instalar paquetes faltantes sin preguntar
screenai doctor              # comprueba dependencias, configuración y modelos
screenai setup               # TUI con gum: proveedor, claves, permisos, recordatorios
screenai-toggle on           # activa los atajos
```

Guarda tu API key con `screenai provider key gemini` (no se muestra al escribirla). Detalles en [USAGE.md](USAGE.md).

### Para agentes de IA

```bash
bash install.sh --yes
printf '%s' "$GEMINI_API_KEY" | screenai provider key gemini --stdin   # o cualquier otra clave ya exportada
screenai config validate
screenai doctor
screenai-toggle on
```

`doctor` y `config validate` devuelven código de salida distinto de cero cuando hay problemas de configuración.
Las claves nunca se escriben en logs ni en la salida de `config show`.

## Configuración rápida

La configuración vive en `~/.config/screenai/config.toml` (permisos `600`). Los valores no indicados usan los defaults.

```toml
[models]
mode     = "auto"        # auto (fast + escalado a deep) | fixed
provider = "gemini"      # gemini | claude | openai | ollama

[actions]
open_site  = "ask"       # ask (preguntar) | allow (sin preguntar) | deny (desactivada)
launch_app = "ask"
```

Ejemplos desde la CLI:

```bash
screenai model provider claude                  # cambia el proveedor activo
screenai model mode fixed claude:claude-opus-5-5
screenai site add github "https://github.com/search?q={q}"
screenai actions set open_url deny
screenai remind add 08:00 "tomar la medicación" --days laborables
```

Con los sitios por defecto, puedes pedir por voz o escrito: **«abre YouTube y busca música lofi»**. El modelo llama a
`open_site` con `site=youtube` y `query=música lofi`; antes de abrir nada, verás la acción y deberás aprobarla.

### Modelos locales

```bash
screenai model provider ollama                      # requiere `ollama serve` y modelos descargados
screenai model set fast qwen3:8b --provider ollama
screenai model set deep claude:claude-opus-5-5      # escalar a la nube solo en peticiones difíciles
```

Para LM Studio u otro servidor compatible con OpenAI, usa `screenai config set providers.openai.base_url http://localhost:1234/v1`.
Más opciones en [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Documentación

- 📖 [USAGE.md](USAGE.md): guía de uso, atajos, CLI y ejemplos.
- 🏛️ [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): arquitectura, bucle de herramientas y flujo de datos.
- 🧩 [docs/COMPONENTS.md](docs/COMPONENTS.md): módulos, herramientas, scripts y comandos.
- ⚙️ [docs/CONFIGURATION.md](docs/CONFIGURATION.md): todas las claves, variables de entorno y rutas.
- 🛠️ [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md): diagnóstico y problemas frecuentes.
- 📝 [CHANGELOG.md](CHANGELOG.md): novedades por versión.

## Verificación

```bash
.venv/bin/screenai --version                 # screenai 0.2.0
.venv/bin/python -m pytest -q                # tests
.venv/bin/ruff check src tests               # lint
```

Para el entorno de desarrollo: `python -m venv .venv && .venv/bin/pip install -e ".[dev]"`.

## Seguridad

- Las API keys van solo en `~/.config/screenai/config.toml` (permisos `600`) o en variables de entorno
  (`GEMINI_API_KEY` / `GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`). `config.toml` está en `.gitignore`.
- Las herramientas nunca ejecutan cadenas de shell; las URLs se validan (solo `http`/`https`) y las apps se buscan en
  sus entradas `.desktop` y se lanzan con el lanzador del escritorio; ScreenAI no lee ni ejecuta la línea `Exec=`.
- La memoria rechaza guardar contraseñas, claves y tokens.

## Licencia

MIT. Consulta [LICENSE](LICENSE).
