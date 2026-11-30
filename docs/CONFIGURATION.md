# Configuración de ScreenAI v0.2

## Dónde está y cómo se carga

- Archivo: `~/.config/screenai/config.toml` (o `$SCREENAI_CONFIG_DIR/config.toml`). Se puede elegir otro con `screenai --config RUTA`.
- Plantilla de referencia: `config.toml.example` del repositorio. `install.sh` la copia si no existe el archivo.
- Las claves que no aparecen usan los defaults de `DEFAULTS` en `src/screenai/config.py`. El archivo solo necesita lo que cambies.
- Cargar la configuración **no** reescribe el archivo. Solo `screenai config set|unset|migrate|init` escriben.

Comandos útiles:

```bash
screenai config path                   # ruta del archivo
screenai config show                   # todas las claves efectivas; las claves secretas aparecen enmascaradas
screenai config get models.mode        # una clave
screenai config set ui.notification_duration 8000
screenai config unset ui.notification_duration   # vuelve al default
screenai config validate               # problemas (✘) y avisos (⚠); código 1 si hay problemas
screenai config init [--force]         # crea el archivo con models.mode=auto y models.provider=gemini
```

Los valores de `config set` se interpretan como TOML (`true`, `8000`, `["a","b"]`); si no es TOML válido, se guardan como texto.

## Modelos

```toml
[models]
mode      = "auto"                 # "auto" | "fixed"
provider  = "gemini"               # gemini | claude | openai | ollama
fixed     = ""                     # "proveedor:modelo" cuando mode = "fixed"
fallback  = []                     # ["proveedor:modelo", ...] ante 429/5xx/timeout
max_steps = 8                      # pasos máximos del bucle de herramientas

[models.gemini]
fast = "gemini-4-hydrogen"
deep = "gemini-3.5-flash"

[models.claude]
fast = "claude-sonnet-5-5"
deep = "claude-opus-5-5"

[models.openai]
fast = ""                          # sin default: indica un modelo antes de usar openai
deep = ""

[models.ollama]
fast = "qwen3:8b"
deep = "qwen3:8b"
vision_model = "gemma3:4b"         # describe capturas si el modelo activo no ve imágenes
```

- `mode = "auto"`: cada petición empieza en `fast`; el modelo puede llamar a `escalate_to_deep` y pasar a `deep`.
  La herramienta solo se ofrece si `deep` es distinto de `fast`.
- `mode = "fixed"`: usa `fixed` siempre y nunca escala. `validate` exige `fixed` en este modo.
- Cada nivel acepta `modelo` o `proveedor:modelo`. Ejemplo para mezclar: `deep = "claude:claude-opus-5-5"` con `provider = "ollama"`.
- `fallback` solo se prueba ante `rate_limit`, `unavailable` o `timeout`. Ante `auth`, `bad_request` o `not_found` el error se muestra.

Ver los modelos resueltos y elegir:

```bash
screenai model show
screenai model list --provider claude
screenai model set fast claude-sonnet-5-5 --provider claude
screenai model mode fixed gemini:gemini-3.5-flash
screenai model mode auto
screenai model fallback claude:claude-sonnet-5-5 ollama:qwen3:8b
```

## Proveedores y claves

```toml
[providers.gemini]
api_key = ""                       # vacío = usar GEMINI_API_KEY o GOOGLE_API_KEY

[providers.claude]
api_key = ""                       # vacío = usar ANTHROPIC_API_KEY
refusal_fallback = true            # envía el parámetro fallbacks de la API (beta); ver COMPONENTS.md

[providers.openai]
api_key  = ""                      # vacío = usar OPENAI_API_KEY
base_url = ""                      # vacío = API de OpenAI; p. ej. "http://localhost:1234/v1" (LM Studio)

[providers.ollama]
host       = "http://localhost:11434"   # debe ser http(s)
keep_alive = "5m"                       # cuánto tiempo queda el modelo cargado tras usarse
```

Prioridad de la clave: el valor de `api_key` si no está vacío y no empieza por `PEGA_` (la plantilla usa ese prefijo como
marcador); si no, la variable de entorno del proveedor.

Gestión de claves:

```bash
screenai provider key gemini           # pide la clave sin mostrarla (getpass)
printf '%s' "$CLAVE" | screenai provider key claude --stdin
screenai provider show                 # estado por proveedor, con la clave enmascarada
```

- `provider key` acepta `gemini`, `claude` y `openai`. Guarda la clave con permisos `600`.
- `config set` rechaza las claves `api_key`: usa siempre `provider key`.
- Los mensajes de error pasan por `redact()`: una clave conocida se sustituye por `***`.

## Captura de pantalla

```toml
[capture]
format  = "jpeg"                   # jpeg | png (cualquier otro valor se trata como jpeg)
quality = 80                       # solo JPEG; se acota entre 10 y 100
dir     = ""                       # "" = $XDG_RUNTIME_DIR/screenai (0700)
```

`screenai-voice` y `screenai-toggle` usan siempre el directorio por defecto (`$XDG_RUNTIME_DIR/screenai`, o `/tmp/screenai-<uid>`). Las capturas se borran en cuanto se leen.

## Voz

```toml
[stt]
engine        = "auto"             # auto | gemini | openai | whisper
gemini_model  = ""                 # vacío = models.gemini.fast
openai_model  = ""                 # vacío = whisper-1
whisper_model = "small"            # solo whisper local

[tts]
enabled = true                     # false = nunca leer en voz alta
engine  = "piper"                  # piper | espeak | none
voice   = "es_ES-sharvard-medium"  # archivo ~/.local/share/piper/voices/<voz>.onnx
speed   = 145                      # palabras por minuto, solo espeak-ng
```

`auto` elige Gemini si hay clave; si no, OpenAI si hay clave y no hay `base_url`; si no, Whisper local si está instalado.
Instalar Whisper local: `screenai stt enable-whisper` (≈500 MB de disco; ≈1 GB de RAM mientras transcribe).

## Permisos de acciones

```toml
[actions]
capture_screen  = "allow"
open_site       = "ask"
open_url        = "ask"
launch_app      = "ask"
remember        = "ask"
recall          = "allow"
set_reminder    = "ask"
list_reminders  = "allow"
cancel_reminder = "ask"
```

- Valores válidos: `ask` (confirmar), `allow` (sin preguntar) y `deny` (la herramienta devuelve un error al modelo).
- Una herramienta sin entrada usa su política por defecto; un valor no válido equivale a `ask`.
- `screenai actions list` y `screenai actions set <herramienta> ask|allow|deny`.

## Sitios

```toml
[sites]
youtube     = "https://www.youtube.com/results?search_query={q}"
crunchyroll = "https://www.crunchyroll.com/search?q={q}"
google      = "https://www.google.com/search?q={q}"
spotify     = "https://open.spotify.com/search/{q}"
netflix     = "https://www.netflix.com/search?q={q}"
wikipedia   = "https://es.wikipedia.org/w/index.php?search={q}"
```

- Cada plantilla debe empezar por `http://` o `https://` y contener `{q}`.
- El nombre del sitio se normaliza (minúsculas, sin acentos). La herramienta `open_site` solo acepta los nombres de esta tabla.
- `screenai site add <nombre> <url>` y `screenai site rm <nombre>`. Quitar un sitio por defecto lo restaura.

## Memoria

```toml
[memory]
enabled         = true
db              = "~/.local/share/screenai/memory.sqlite"   # admite ~ y variables de entorno
project         = "screenai-assistant"
briefing_tokens = 400              # presupuesto del resumen inyectado en el prompt (0 = desactivado)
```

Requiere `memoseb` en el `PATH`. `screenai memory path` muestra la ruta efectiva.

## Recordatorios

No tienen clave propia en `config.toml`. Se guardan en `~/.config/screenai/reminders.toml` (permisos `600`) y los timers
se generan en `~/.config/systemd/user/`. Ver [COMPONENTS.md](COMPONENTS.md#cli-screenai-srcscreenaicli-py-y-módulos-de-comandos).

## Interfaz

```toml
[ui]
show_notification     = true      # notificación con la respuesta (con --notify)
notification_duration = 12000     # ms
panel                 = true      # incluir el panel de chat como primer backend de confirmación
panel_style           = "window"  # window: ventana flotante (Super+arrastrar la mueve) · overlay: capa fija arriba a la derecha
```

## Prompt del sistema

`~/.config/screenai/system_prompt.txt` sustituye las instrucciones base. Si el archivo no existe, se usa el prompt
por defecto del código. `install.sh` **reemplaza** este archivo con el de `system_prompt.txt` del repositorio en cada
ejecución; si tu versión difería, se guarda en `system_prompt.txt.bak`. Si lo personalizas, vuelve a aplicar tus cambios
tras cada actualización.

En cada petición, el asistente añade automáticamente las reglas de uso de herramientas, el resumen de memoria
y la fecha y hora locales.

## Variables de entorno

| Variable | Efecto |
|----------|--------|
| `SCREENAI_CONFIG_DIR` | Directorio de configuración (por defecto `~/.config/screenai`) |
| `SCREENAI_DATA_DIR` | Directorio de datos (por defecto `~/.local/share/screenai`) |
| `SCREENAI_SYSTEMD_DIR` | Directorio de units de usuario para recordatorios (por defecto `~/.config/systemd/user`) |
| `SCREENAI_SOCKET` | Ruta del socket IPC del panel |
| `SCREENAI_WAYBAR_CONFIG` | Ruta de `config.jsonc` de Waybar para `screenai waybar install` |
| `SCREENAI_LOG` | Nivel de log del panel (por defecto `WARNING`) |
| `SCREENAI_NO_LAYER_SHELL` | Desactiva el uso de gtk4-layer-shell en el panel |
| `GEMINI_API_KEY`, `GOOGLE_API_KEY` | Clave de Gemini si `providers.gemini.api_key` está vacía |
| `ANTHROPIC_API_KEY` | Clave de Claude si `providers.claude.api_key` está vacía |
| `OPENAI_API_KEY` | Clave de OpenAI si `providers.openai.api_key` está vacía |
| `XDG_RUNTIME_DIR`, `XDG_DATA_HOME`, `XDG_DATA_DIRS` | Rutas XDG estándar (socket, índice de apps) |
| `SCREENAI_HOME`, `SCREENAI_BIN` | Solo para los scripts Bash: ubicación de la instalación y del binario |

## Seguridad de la configuración

- Permisos `600` en `config.toml`, `config.toml.bak`, `reminders.toml` y en las escrituras de `config`. Al guardar,
  el archivo temporal se crea con `0600` y luego reemplaza al original.
- `config show`, `config get` y `provider show` enmascaran las claves (`…` + últimos 2 caracteres, o `***` si es corta).
- `config.toml` está en `.gitignore`. No lo subas a git.

## Migración desde v0.1

Un `config.toml` con la tabla `[api]` de v0.1 sigue funcionando: `load()` la traduce en memoria a `[providers.<proveedor>]`
y `[models.<proveedor>]`, y `validate` lo marca. Para reescribirlo en formato v2:

```bash
screenai config validate     # avisa de que la configuración usa el formato v0.1
screenai config migrate      # reescribe config.toml y guarda config.toml.bak
```

Las claves `[capture].mode` y `[capture].output` de v0.1 se eliminan en la migración: la captura ahora es bajo demanda.

## Claves desconocidas

`validate` y `doctor` avisan de claves que no existen en el esquema (`clave desconocida: …`). Las tablas `[sites]` y
`[actions]` aceptan claves libres.

## Validación

`screenai config validate` reporta, entre otros:

- `models.mode` debe ser `auto` o `fixed`; `models.provider` debe ser un proveedor válido.
- `models.mode = "fixed"` exige `models.fixed`.
- Cada política de `[actions]` debe ser `ask`, `allow` o `deny`.
- Cada plantilla de `[sites]` debe ser `http(s)://` y contener `{q}`.
- `tts.engine` debe ser `piper`, `espeak` o `none`; `stt.engine` debe ser `auto`, `gemini`, `openai` o `whisper`.
