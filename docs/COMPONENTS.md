# Catálogo de componentes de ScreenAI v0.2

Referencia de cada pieza del repositorio, con los comandos y flags tal como los muestra `screenai <comando> --help`.
Todos los comandos aceptan `--config RUTA` (antes del subcomando) para usar otro `config.toml`.

## Scripts Bash (`scripts/`)

| Script | Instalado como | Atajo | Qué hace |
|--------|----------------|-------|----------|
| `screenai-menu.sh` | `~/.local/bin/screenai-menu` | `Super+Shift+S` | Abre el lanzador con `prompts.txt`; un prompt con 📷 añade `--screen`; ejecuta `screenai ask --notify --speak -- "<prompt>"` |
| `screenai-voice.sh` | `~/.local/bin/screenai-voice` | `Super+V`, `Super+Shift+V` | Primera pulsación: `pw-record` a 16 kHz mono en `$XDG_RUNTIME_DIR/screenai/voice_prompt.wav`. Segunda: detiene, descarta audios de menos de 4000 bytes y ejecuta `screenai ask --audio … --notify --speak`. Antirrebote de 500 ms. No captura pantalla |
| `screenai-toggle.sh` | `~/.local/bin/screenai-toggle` | `Super+Alt+V` | `on`/`off`/`status`/`toggle`. Regenera `~/.config/hypr/conf.d/screenai.conf`, recarga Hyprland y, al desactivar, detiene la grabación y el TTS |

Variables de entorno de los scripts: `SCREENAI_HOME` (por defecto `~/.local/share/screenai`) y `SCREENAI_BIN`
(por defecto `$SCREENAI_HOME/venv/bin/screenai`).

Los scripts de voz usan el directorio por defecto (`$XDG_RUNTIME_DIR/screenai`, o `/tmp/screenai-<uid>`), aunque `capture.dir` cambie.

## Instalador (`install.sh`)

```bash
bash install.sh [--yes]
```

`--yes` instala sin preguntar los paquetes de pacman que falten. El instalador es repetible y nunca sobrescribe
`config.toml` ni el estado de los atajos. Lo que hace, en orden:

1. **Dependencias del sistema.** Comprueba los binarios `grim`, `pw-record`, `notify-send`, `espeak-ng`, `xdg-open`,
   `gtk-launch`, `canberra-gtk-play`, `python3` y `gum`; los paquetes `gtk4`, `gtk4-layer-shell` y `python-gobject`
   (con `pacman -Q`); y un lanzador (`omarchy-launch-walker`, `walker`, `wofi` o `rofi`). Si falta algo, ofrece
   `sudo pacman -S --needed …`. Avisa (sin bloquear) si no están `memoseb` u `ollama`.
2. **Entorno Python.** Crea `~/.local/share/screenai/venv` con `--system-site-packages` (necesario para GTK) e instala
   `pip install "<repo>[claude,openai,tts]"`.
3. **Voz piper.** Descarga `es_ES-sharvard-medium` (`.onnx` y `.json`, unos 60 MB) a `~/.local/share/piper/voices/`.
   Si falla, queda `espeak-ng` como respaldo.
4. **Comandos.** Copia los scripts y `prompts.txt`/`wofi.css` a `~/.local/share/screenai/` y crea los enlaces en
   `~/.local/bin/`.
5. **Configuración.** Si no existe `config.toml`, lo crea desde `config.toml.example` con permisos `600`; si existe,
   lo conserva y ejecuta `screenai config validate`. Reemplaza `system_prompt.txt` (la versión previa, si difiere, queda
   en `system_prompt.txt.bak`) y ejecuta `screenai remind sync`.
6. **Atajos.** Crea `~/.config/hypr/conf.d/screenai.conf` **desactivado**, o conserva el estado existente, y añade
   `source = …` a `bindings.conf` (o `hyprland.conf`) si no está.

## CLI `screenai` (`src/screenai/cli.py` y módulos de comandos)

```text
screenai [--config CONFIG] [--version] <comando> ...
```

| Comando | Subcomandos y flags |
|---------|---------------------|
| `ask` | `[text ...]` (`-` lee stdin), `--screen`, `--audio AUDIO`, `--speak`, `--notify`, `--json`, `--confirm {auto,panel,notify,zenity,terminal}`, `-v/--verbose` |
| `config` | `{path,show,get,set,unset,validate,migrate,init} [key] [value] [--force]` |
| `model` | `{show,list,set,mode,provider,fallback} [values ...] [--provider {gemini,claude,openai,ollama}]` |
| `provider` | `{key,show} [name] [--stdin]` |
| `actions` | `{list,set} [tool] [policy]` |
| `site` | `{list,add,rm} [name] [url]` |
| `doctor` | (sin opciones) |
| `remind` | `add TIME TEXT… [--days DAYS \| --date DATE] [--no-speak]`, `list`, `rm ID`, `enable ID`, `disable ID`, `fire ID`, `sync` |
| `memory` | `recall QUERY [--limit N]`, `list`, `forget ID`, `export [file]`, `stats`, `path` |
| `stt` | `show`, `set ENGINE` (`auto`, `gemini`, `openai`, `whisper`), `enable-whisper [--yes/-y]` |
| `chat` | `[--hidden]` |
| `panel` | `{show,hide,toggle,quit,ask} [text ...] [--screen]` |
| `status` | (sin opciones; imprime JSON para Waybar) |
| `waybar` | `{snippet,install} [--yes/-y]` |
| `setup` | (sin opciones; TUI con `gum`) |

Notas de comportamiento verificadas en código:

- `ask` sin texto ni `--audio` falla con «escribe una pregunta o pasa --audio». El código de salida es `1` ante error.
- `ask --json` imprime `{"text", "model", "escalated", "actions"}`.
- `config set` rechaza las claves `api_key`; usa `screenai provider key`.
- `config migrate` reescribe el archivo en formato v2 y deja `config.toml.bak`.
- `config init` crea `models.mode = "auto"` y `models.provider = "gemini"`; sin `--force` no sobrescribe un archivo existente.
- `model set fast|deep|vision_model <modelo> [--provider X]` escribe `models.<X>.<nivel>`.
- `model mode fixed <proveedor:modelo>` exige el formato `proveedor:modelo`.
- `model fallback` sin argumentos borra la lista.
- `provider key gemini|claude|openai` pide la clave con `getpass` o la lee de stdin con `--stdin`. `ollama` no tiene clave.
- `site add` exige `http(s)://` y `{q}` en la plantilla; `site rm` restaura el sitio por defecto si existe.
- `doctor` devuelve `1` solo cuando hay problemas de configuración; las claves que faltan se muestran con ✘ pero no cambian el código de salida.
- `remind add` rechaza `--days` y `--date` juntos y fechas pasadas.
- `stt enable-whisper` instala `faster-whisper` con `pip` en el intérprete actual y pone `stt.engine = whisper`.

## Herramientas del asistente (`src/screenai/tools/`)

Cada módulo expone `tools(config)`; si un módulo falla al cargar, se registra un aviso y el resto sigue.

| Herramienta | Módulo | Política por defecto | Qué hace |
|-------------|--------|----------------------|----------|
| `capture_screen` | `screen.py` | `allow` | `grim` a pantalla completa (JPEG o PNG según `capture.format`) |
| `open_site` | `web.py` | `ask` | Abre `[sites]` con `xdg-open`; con `query` aplica la plantilla `{q}`. Solo existe si hay sitios configurados |
| `open_url` | `web.py` | `ask` | Abre una URL `http`/`https` válida (sin espacios, sin credenciales, dominio ASCII) |
| `launch_app` | `apps.py` | `ask` | Busca en los `.desktop` instalados y delega el lanzamiento en `uwsm-app`, `gtk-launch` o `gio launch` (en ese orden). ScreenAI no lee ni ejecuta `Exec=` por sí mismo |
| `remember` | `memory.py` | `ask` | Guarda un dato en memoseb. `kind`: `preferencia`, `dato` (por defecto), `rutina` o `persona` |
| `recall` | `memory.py` | `allow` | Busca en memoseb (`limit` 1–10, por defecto 5) |
| `set_reminder` | `reminders.py` | `ask` | Crea un recordatorio (`time`, `text`, `date` o `days`). Solo si hay `systemctl` |
| `list_reminders` | `reminders.py` | `allow` | Lista recordatorios. Solo si hay `systemctl` |
| `cancel_reminder` | `reminders.py` | `ask` | Cancela un recordatorio por `id`. Solo si hay `systemctl` |
| `escalate_to_deep` | `agent.py` | — | Pasa la petición al modelo `deep` (solo en modo `auto`) |

Los nombres de las herramientas son las claves de `[actions]` en la configuración.

### Análisis de `launch_app`

El índice se construye desde `$XDG_DATA_HOME/applications`, `$XDG_DATA_DIRS`, Flatpak y se cachea en memoria. Se omiten
las entradas con `Type` distinto de `Application`, `NoDisplay=true`, `Hidden=true` o tamaño mayor de 1 MB.
La coincidencia tiene niveles: exacta, prefijo, subcadena y palabra clave. Si varias apps empatan en el mejor nivel, la
herramienta devuelve la lista de candidatos y el modelo debe preguntar.

## Proveedores (`src/screenai/providers/`)

| Proveedor | Clave | Audio nativo | Visión | Notas |
|-----------|-------|--------------|--------|-------|
| `gemini` | `providers.gemini.api_key`, `GEMINI_API_KEY` o `GOOGLE_API_KEY` | Sí | Sí | Transcripción STT vía `stt.gemini_model` |
| `claude` | `providers.claude.api_key` o `ANTHROPIC_API_KEY` | No | Sí | Con `refusal_fallback = true` (por defecto) envía el parámetro `fallbacks` de la API (beta) en cada petición; si la API lo rechaza, reintenta sin él. Respuestas con `stop_reason = refusal` se muestran como error |
| `openai` | `providers.openai.api_key` o `OPENAI_API_KEY` | No | Sí | Con `base_url` (p. ej. LM Studio) se usa `not-needed` si no hay clave y se omiten los parámetros de razonamiento |
| `ollama` | No necesita | No | Según `/api/show` (`capabilities`) | `host`, `keep_alive`; si el modelo no ve, `vision_model` describe la captura |

Los defaults de cada proveedor están en [CONFIGURATION.md](CONFIGURATION.md#modelos).

## Voz (`stt.py`, `tts.py`)

- **STT** (`stt.engine`): si es `auto`, usa Gemini si hay clave; si no, OpenAI si hay clave y no hay `base_url`;
  si no, Whisper local si `faster-whisper` está instalado; si no, error con la indicación de configurar una clave o
  `screenai stt enable-whisper`. Whisper transcribe en español (`language="es"`) con `stt.whisper_model`.
- **TTS** (`tts.engine`): `piper` usa la voz `tts.voice` desde `~/.local/share/piper/voices/<voz>.onnx`; si falla,
  `espeak-ng -v es -s <tts.speed>`. `espeak` va directo a espeak-ng. `none` desactiva la voz.
  La reproducción prueba `pw-play`, `aplay`, `paplay` y `mpv` en ese orden.

## Chat y Waybar (`src/screenai/daemon/`)

| Módulo | Responsabilidad |
|--------|-----------------|
| `panel.py` | Ventana GTK4 (`python -m screenai.daemon.panel [--hidden] [--config RUTA]`). Usa `SCREENAI_LOG` para el nivel de log y `SCREENAI_NO_LAYER_SHELL` para desactivar layer-shell |
| `ipc.py` | Cliente y servidor del socket Unix. Comandos: `ping`, `status`, `toggle`, `show`, `hide`, `quit`, `ask`, `reminder`, `confirm` |
| `cli.py` | Comandos `chat`, `panel`, `status`, `waybar` |
| `waybar.py` | Genera el módulo `custom/screenai` (`exec: screenai status`, `signal: 12`, `interval: 10`, clic izquierdo `screenai chat`, clic derecho `screenai panel quit`) e inserta el módulo en `modules-right` de `config.jsonc` |

`screenai waybar install` modifica `~/.config/waybar/config.jsonc` (o `SCREENAI_WAYBAR_CONFIG`). Muestra el diff, pide
confirmación salvo con `--yes`, guarda una copia `*.bak-screenai` y recarga Waybar con `SIGUSR2`.

## Memoria (`tools/memory.py`)

Cliente de `memoseb` con `--db <memory.db>`, `--project <memory.project>` y `--json`. Los subcomandos `context`,
`remember`, `recall` y `forget` se llaman con timeout de 15 s. Si `memoseb` no está, `memory.enabled = false` o la
base aún no existe, el briefing está vacío y las herramientas devuelven un error legible.

## Configuración (`config.py`, `setup_tui.py`)

- `config.py`: defaults v2, migración desde `[api]` de v0.1, validación, persistencia con permisos `600` y avisos de claves desconocidas.
- `setup_tui.py`: TUI con `gum` (`choose`, `input`, `confirm`). Cada acción llama a la CLI correspondiente, así que
  la validación es la misma que la de los comandos.

## Pruebas y calidad

- `tests/`: pruebas con pytest (`.venv/bin/python -m pytest -q`; 425 pasaron al redactar esta versión).
- Lint: `ruff check` con `line-length = 110` y `target-version = "py311"` (configurado en `pyproject.toml`).
