# Arquitectura de ScreenAI v0.2

## Propósito

ScreenAI es un asistente de escritorio para Hyprland. Recibe una petición por voz, menú o chat, la envía a un modelo
de lenguaje y, si el modelo lo pide, ejecuta herramientas: captura la pantalla, abre sitios o apps, consulta o guarda
memoria y crea recordatorios. El núcleo es **proveedor-neutral**: el mismo bucle sirve a Gemini, Claude, OpenAI
(o cualquier servidor compatible) y Ollama.

## Componentes

```mermaid
flowchart LR
    subgraph Entradas
        V[screenai-voice<br/>Super+V / Super+Shift+V]
        M[screenai-menu<br/>Super+Shift+S]
        C[Panel GTK4 / screenai chat<br/>Super+Shift+A]
        CLI[screenai CLI]
    end
    subgraph Núcleo ["src/screenai (Python)"]
        AG[agent.py<br/>bucle de herramientas]
        RT[router.py<br/>selección y reintentos]
        PR[providers/*<br/>gemini · claude · openai · ollama]
        TB[tools/*<br/>toolbox]
        CF[confirm.py<br/>cadena de confirmación]
        CFG[config.py<br/>config v2]
    end
    subgraph Externos
        API[(APIs de modelos<br/>o Ollama local)]
        HY[grim · xdg-open · gtk-launch<br/>notify-send · zenity]
        MS[memoseb<br/>bóveda propia]
        SD[systemd --user<br/>timers]
        TTS[piper / espeak-ng<br/>+ reproductor]
    end
    V --> CLI
    M --> CLI
    C -->|IPC Unix socket| CLI
    CLI --> AG
    AG --> RT --> PR --> API
    AG --> TB
    TB --> HY
    TB --> MS
    TB --> SD
    AG --> CF
    CF -->|IPC| C
    CLI --> TTS
    AG --> CFG
```

| Capa | Módulos | Responsabilidad |
|------|---------|-----------------|
| Entradas | `scripts/*.sh`, `daemon/panel.py`, `cli.py` | Captar la petición y mostrar la respuesta |
| Orquestación | `agent.py`, `router.py` | Prompt, bucle de herramientas, política de modelos y reintentos |
| Proveedores | `providers/` | Traducir mensajes y herramientas a cada API y clasificar errores |
| Herramientas | `tools/` | Validar argumentos, describir la acción y ejecutarla |
| Seguridad | `confirm.py`, `tools/web.py`, `tools/apps.py` | Permisos, confirmación fail-closed y validación de URLs |
| Estado | `config.py`, `scheduler.py`, `tools/memory.py` | Configuración, recordatorios (TOML + units de systemd) y memoria |

## Bucle de herramientas

Cada petición pasa por `Agent.ask()` → `Agent._loop()`. El modelo puede responder con texto o pedir herramientas;
en ese caso, el resultado vuelve al modelo y el bucle continúa hasta `models.max_steps` (por defecto 8).

```mermaid
flowchart TD
    A[Petición: texto, --audio o --screen] --> B{¿Hay audio?}
    B -- "sí, el proveedor lo acepta" --> E
    B -- "sí, no lo acepta" --> S[stt.transcribe] --> E
    B -- no --> E
    E["router.call(fast)<br/>reintenta 429/5xx/timeout"] --> F{¿Llamadas a herramientas?}
    F -- no --> R[Respuesta final]
    F -- "escalate_to_deep" --> D["Nuevo bucle con modelo deep<br/>(sin volver a escalar)"]
    D --> R
    F -- sí --> P{Política de cada herramienta}
    P -- deny --> X["Error al modelo:<br/>desactivada en la configuración"]
    P -- ask --> Q{"Confirmer<br/>panel → notify → zenity → terminal"}
    Q -- aprobada --> T[tool.run]
    Q -- "rechazada o sin backend" --> X
    P -- allow --> T
    T --> V{¿Trae imagen y el modelo no ve?}
    V -- sí --> DS["vision_model describe la captura<br/>(modelo sin visión, p. ej. Ollama)"]
    V -- no --> RES[Resultados como mensaje tool]
    DS --> RES
    X --> RES
    RES --> N{¿Quedan pasos?}
    N -- sí --> E
    N -- no --> ST["«Me detuve: demasiados pasos»"]
```

Reglas del bucle, según el código:

- El modelo **solo recibe** la herramienta `escalate_to_deep` si `models.mode = auto` y el modelo `deep` es distinto del `fast`.
  Si la llama, el bucle se reinicia con el modelo `deep` y ya no puede volver a escalar; las demás llamadas de ese turno se descartan.
- Cada llamada se registra en `actions` (herramienta, argumentos, descripción, política y estado) y se emite como evento.
- Las capturas devueltas por `capture_screen` se adjuntan en un mensaje `user` posterior a los resultados.
- Los argumentos inválidos y las excepciones de herramientas se devuelven al modelo como `is_error`; no detienen el bucle.

## Selección de modelo y reintentos

`router.py` resuelve la especificación `proveedor:modelo` de cada nivel:

| Modo | Comportamiento |
|------|----------------|
| `auto` | Empieza en `fast` del proveedor activo; puede escalar a `deep` con `escalate_to_deep` |
| `fixed` | Usa siempre `models.fixed`; sin escalado |

Cada nivel acepta `modelo` (del proveedor de su tabla) o `proveedor:modelo` para mezclar local y nube.

Política de reintentos (`router.call`):

1. Primer intento con el modelo elegido.
2. Solo para `rate_limit` (429), `unavailable` (5xx) y `timeout` (408/504): un segundo intento tras 1.5 s.
3. Después, cada entrada de `models.fallback`, en orden.
4. Los errores de `auth`, `bad_request`, `not_found`, `config` y `unknown` se muestran de inmediato; nunca se rota de modelo.

## Confirmación de acciones

`default_confirmer()` construye una cadena. Cada backend devuelve `True`, `False` o `None` (no disponible). El primero
con respuesta definida decide; si ninguno está disponible, la acción se **rechaza**.

| Orden | Backend | Cuándo está disponible | Espera |
|-------|---------|------------------------|--------|
| 1 | Panel (IPC) | Solo si `ui.panel = true` y el panel responde | 60 s |
| 2 | Notificación con botones (`notify-send --wait`) | Si el servidor de notificaciones anuncia `actions` | 30 s |
| 3 | zenity | Si hay `WAYLAND_DISPLAY` o `DISPLAY` | 30 s |
| 4 | Terminal | Solo si stdin y stdout son TTY | Entrada interactiva |

`--confirm panel|notify|zenity|terminal` fuerza un único backend.

## Captura de pantalla

`tools/screen.py` ejecuta `grim` sobre toda la pantalla. Con `capture.format = "jpeg"` (por defecto) escribe
`screenshot.jpg` con calidad `capture.quality` (acotada entre 10 y 100); con `png`, `screenshot.png`. La captura se toma
**solo** cuando el modelo llama a `capture_screen` o cuando se pasa `--screen` / el prefijo 📷 del menú.

## Recordatorios

```mermaid
flowchart LR
    T[Herramienta set_reminder<br/>o screenai remind add] --> R[(reminders.toml<br/>fuente de verdad)]
    R --> U["units systemd --user<br/>screenai-reminder-ID.service/.timer"]
    U -->|OnCalendar, Persistent=false| F[screenai remind fire ID]
    F --> N[notify-send crítico]
    F --> S[TTS si speak = true]
    F --> P[Empuje al panel]
```

`Scheduler.sync()` regenera los units desde `reminders.toml` y elimina los huérfanos. Los recordatorios de una sola
vez se desactivan tras dispararse.

## Memoria

`tools/memory.py` invoca `memoseb` siempre con `--db`, `--project` y `--json`. La bóveda es la del asistente
(`memory.db` de la sección `[memory]`), nunca la de desarrollo. Antes de guardar, `looks_like_secret()` rechaza
contraseñas, claves y tokens.

Al iniciar cada petición, `Agent.system_prompt()` añade un resumen (`memoseb context --max-tokens`) limitado a
`memory.briefing_tokens` (por defecto 400), además de la fecha y hora locales.

## Panel de chat e IPC

```mermaid
sequenceDiagram
    participant CLI as screenai (CLI / Waybar / confirm)
    participant SOCK as Unix socket<br/>$XDG_RUNTIME_DIR/screenai.sock
    participant PANEL as daemon/panel.py (GTK4)
    CLI->>SOCK: {"cmd": "ping"}
    alt el panel no existe
        CLI->>PANEL: arranca en segundo plano
    end
    CLI->>SOCK: {"cmd": "ask", "text": "...", "screen": false}
    SOCK->>PANEL: handler
    PANEL-->>CLI: {"ok": true, ...}
    CLI->>SOCK: {"cmd": "confirm", "title": "...", "detail": "..."}
    PANEL-->>CLI: {"ok": true, "approved": true|false}
```

- Protocolo: JSON por línea. Comandos: `ping`, `status`, `toggle`, `show`, `hide`, `quit`, `ask`, `reminder`, `confirm`.
- Ruta del socket: `SCREENAI_SOCKET` si existe; si no, `$XDG_RUNTIME_DIR/screenai.sock`; si no, `/tmp/screenai-<uid>/screenai.sock`.
- El servidor comprueba el UID del peer con `SO_PEERCRED`.
- El panel usa `gtk4-layer-shell` si la librería está disponible (se re-ejecuta con `LD_PRELOAD`); si no, una ventana normal.
- `status` devuelve el estado para Waybar (`stopped`, `hidden`, `shown` o `busy`). `waybar.refresh()` envía a Waybar la señal `RTMIN+12` para repintar el módulo.

## Rutas de datos

| Ruta | Contenido | Permisos |
|------|-----------|----------|
| `~/.config/screenai/config.toml` | Configuración (puede contener API keys) | `600` |
| `~/.config/screenai/system_prompt.txt` | Instrucciones base del asistente | `644` |
| `~/.config/screenai/reminders.toml` | Recordatorios (fuente de verdad) | `600` |
| `~/.config/systemd/user/screenai-reminder-*.{service,timer}` | Units de recordatorios | — |
| `~/.local/share/screenai/` | Venv, scripts instalados, `prompts.txt`, `wofi.css`, `memory.sqlite` | — |
| `~/.local/share/piper/voices/` | Voz piper (`.onnx` y `.json`) | — |
| `$XDG_RUNTIME_DIR/screenai` (`capture.dir`; sin `XDG_RUNTIME_DIR`: `/tmp/screenai-<uid>`) | Audio, `response.txt`, `error.txt`, `recording.pid`, `tts.pid` (la captura se borra tras leerla) | `700`; se rechaza si es symlink o de otro usuario |
| `~/.config/hypr/conf.d/screenai.conf` | Atajos generados por `screenai-toggle` | — |

Las variables `SCREENAI_CONFIG_DIR` y `SCREENAI_DATA_DIR` cambian las dos primeras raíces; ver
[CONFIGURATION.md](CONFIGURATION.md#variables-de-entorno).

## Decisiones de diseño

- **Captura bajo demanda:** evita enviar imágenes en cada petición y reduce coste y latencia.
- **Política fuera de la herramienta:** `policy_for()` decide `ask|allow|deny` desde `[actions]`; cada herramienta
  solo describe y ejecuta su acción.
- **Herramientas sin shell:** todas usan argv; las URLs se reconstruyen y validan antes de mostrarse y de abrirse.
- **Módulos opcionales:** si falta un módulo (p. ej. `memoseb` o `systemctl`), sus herramientas no aparecen y el núcleo sigue funcionando.
- **Fail-closed:** cualquier error de confirmación equivale a «no».
