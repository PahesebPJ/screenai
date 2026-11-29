# Diagnóstico y solución de problemas

Empieza siempre por el diagnóstico general:

```bash
screenai doctor                 # dependencias, configuración y modelos resueltos
screenai config validate        # errores (✘) y avisos (⚠) de config.toml
screenai model show            # modo, proveedor y modelos fast/deep
screenai ask -v "prueba"       # muestra los eventos del bucle de herramientas
```

Los errores que genera ScreenAI están en español y empiezan por el proveedor y el modelo (`[gemini:gemini-3.5-flash] …`).
Cada uno incluye una pista de solución cuando la hay.

## Atajos y Hyprland

| Síntoma | Causa | Solución |
|---------|-------|----------|
| `Super+V` pega texto y no graba | Los atajos vienen desactivados tras instalar (diseño intencionado) | `screenai-toggle on` o `Super+Alt+V` |
| Ningún atajo de ScreenAI responde | Atajos desactivados o Hyprland sin recargar | `screenai-toggle status`; luego `hyprctl reload` |
| `screenai-toggle` no cambia nada | Falta el `source` en Hyprland | Comprueba que `bindings.conf` o `hyprland.conf` contiene `source = ~/.config/hypr/conf.d/screenai.conf` |
| La voz sigue grabando tras desactivar | Quedó un PID en `$XDG_RUNTIME_DIR/screenai/recording.pid` | `screenai-toggle off` la detiene; si no, `rm "$XDG_RUNTIME_DIR/screenai/recording.pid"` |

## Voz

| Síntoma | Causa | Solución |
|---------|-------|----------|
| «Grabación demasiado corta» | Audio de menos de 4000 bytes | Habla unos segundos antes de volver a pulsar |
| «no hay motor de voz a texto disponible» | Modelo sin audio nativo y sin STT | Configura una clave de Gemini u OpenAI, o `screenai stt enable-whisper` |
| «no se entendió el audio» | Transcripción vacía | Repite la frase; comprueba el micrófono con `pw-record` |
| No suena la respuesta | `tts.enabled = false` o motor sin reproductor | `screenai config get tts.enabled`; prueba `espeak-ng -v es "prueba"` |
| Piper no se usa | Falta el modelo `.onnx` de la voz | Comprueba `~/.local/share/piper/voices/es_ES-sharvard-medium.onnx`; sin él se usa espeak-ng |

Para comprobar los reproductores: `pw-play`, `aplay`, `paplay` o `mpv` deben estar instalados.

## Modelos y proveedores

| Mensaje | Causa | Solución |
|---------|-------|----------|
| `falta la API key de Gemini (providers.gemini.api_key)` | Clave vacía y sin variable de entorno | `screenai provider key gemini` o exporta `GEMINI_API_KEY` |
| `… — Revisa la API key` (`auth`) | Clave rechazada | Regenera la clave y ejecuta `screenai provider key …`. Los errores de auth **no** se reintentan con otro modelo |
| `… — Cuota agotada o demasiadas peticiones` (`rate_limit`) | 429 | Espera, o añade `models.fallback` |
| `… — El modelo no existe o no tienes acceso` (`not_found`) | Nombre de modelo incorrecto | `screenai model list --provider <proveedor>` y `screenai model set …` |
| `… — La petición tardó demasiado` (`timeout`) | Red lenta o modelo local cargando | Reintenta; con Ollama, revisa que el modelo esté cargado |
| `Ollama no responde en …` | `ollama serve` no está en marcha o `providers.ollama.host` es incorrecto | Arranca Ollama o corrige `host` |
| `Claude rechazó la petición (…)` | Respuesta con `stop_reason = refusal` | Reformula la petición; no es un fallo de ScreenAI |
| `no hay modelo configurado para el nivel 'deep'` | `deep` vacío (p. ej. `openai` sin modelos) | `screenai model set deep <modelo> --provider openai` |
| `El modelo actual no puede ver imágenes y no hay vision_model configurado` | Modelo de texto sin visión y sin `vision_model` | `screenai model set vision_model <modelo> --provider ollama` |
| `Me detuve: la petición necesitó demasiados pasos` | Se alcanzó `models.max_steps` | Pide la tarea en pasos más pequeños o sube `models.max_steps` |

Reintentos: solo ante `rate_limit` (429), `unavailable` (5xx) y `timeout` (408/504). Primero reintenta el mismo modelo
tras 1.5 s; después prueba cada entrada de `models.fallback`.

## Confirmaciones y permisos

| Síntoma | Causa | Solución |
|---------|-------|----------|
| «El usuario rechazó la acción.» | Se rechazó (o se agotó el tiempo) en la confirmación | Pide la acción de nuevo y aprueba |
| «Esta acción está desactivada en la configuración del usuario.» | Política `deny` | `screenai actions set <herramienta> ask` |
| La acción se rechaza sin que aparezca nada | Ningún backend disponible (fail-closed) | Comprueba `screenai ask --confirm terminal "…"`, notificaciones con botones y zenity (ver abajo) |
| No aparecen botones en la notificación | El servidor de notificaciones no anuncia `actions` | Usa mako/dunst/swaync con soporte de acciones, o confía en el panel |

Comprobar cada backend:

```bash
gdbus call --session --dest org.freedesktop.Notifications \
  --object-path /org/freedesktop/Notifications \
  --method org.freedesktop.Notifications.GetCapabilities   # debe incluir 'actions'
screenai panel show                                         # panel de chat
screenai ask --confirm terminal "abre YouTube"              # requiere una terminal interactiva
```

## Acciones de escritorio

| Síntoma | Causa | Solución |
|---------|-------|----------|
| «xdg-open no está instalado» | Falta `xdg-utils` | `sudo pacman -S xdg-utils` |
| «No hay lanzador de aplicaciones» | Falta `gtk-launch` / `gio` | `sudo pacman -S gtk3 glib2` |
| «no encontré ninguna aplicación instalada llamada …» | El nombre no coincide con ningún `.desktop` | Prueba el nombre del `.desktop` o revisa `~/.local/share/applications` |
| «… es ambiguo; podría ser: …» | Varias apps empatan | Indica cuál quieres |
| «sitio desconocido …» | El nombre no está en `[sites]` | `screenai site list` y `screenai site add` |
| «solo se permiten URLs http o https» | `open_url` con otro esquema | Usa `https://…` |

## Lanzadores de menú

`screenai-menu` prueba en orden `omarchy-launch-walker --dmenu`, `walker --dmenu`, `wofi`, `rofi -dmenu`.
Si ninguno está, verás la notificación «No se encontró lanzador (walker, wofi o rofi)». Instala uno: `sudo pacman -S wofi`.

## Captura de pantalla

| Síntoma | Causa | Solución |
|---------|-------|----------|
| «grim no está instalado» | Falta `grim` | `sudo pacman -S grim` |
| «no se pudo capturar la pantalla (…)» | `grim` falla o tarda más de 10 s | Prueba `grim /tmp/test.jpg` desde la sesión Wayland |
| La captura no se envía | El modelo no llamó a `capture_screen` | Di «mira la pantalla» o usa `--screen` / 📷 en el menú |

La captura se guarda como `screenshot.jpg` (o `screenshot.png` con `capture.format = "png"`) en `capture.dir`.

## Recordatorios

| Síntoma | Causa | Solución |
|---------|-------|----------|
| El recordatorio no sonó | El PC estaba apagado a esa hora (`Persistent=false`, diseño intencionado) | Usa recordatorios con el PC encendido |
| «ya pasaron» / «ya existe» | Fecha pasada o id repetido | Usa otra fecha |
| «día desconocido …» | Nombre de día no válido | Usa `lun, mar, mie, jue, vie, sab, dom`, `diario`, `laborables` o `fines` |
| Timers huérfanos o desincronizados | Edición manual de `reminders.toml` | `screenai remind sync` |

```bash
screenai remind list
systemctl --user list-timers 'screenai-reminder-*'
```

## Memoria

| Síntoma | Causa | Solución |
|---------|-------|----------|
| «memoseb no está instalado, no puedo usar la memoria.» | Falta el binario | `npm i -g memoseb` |
| «La memoria está desactivada en la configuración.» | `memory.enabled = false` | `screenai config set memory.enabled true` |
| `memoseb falló: …` | Error de la bóveda | `screenai memory path` y `screenai memory stats` |
| «no guardo contraseñas, claves ni tokens» | El contenido parece un secreto | Es intencionado; reformula sin el dato sensible |

## Panel y Waybar

| Síntoma | Causa | Solución |
|---------|-------|----------|
| «no se pudo iniciar el panel (¿hay una sesión Wayland activa?)» | Sin sesión Wayland o el proceso no arranca | Comprueba `$WAYLAND_DISPLAY`. Para ver errores, ejecuta `~/.local/share/screenai/venv/bin/python -m screenai.daemon.panel` (el arranque en segundo plano descarta stderr) |
| El panel aparece como ventana normal | gtk4-layer-shell no disponible | Instala `gtk4-layer-shell`; es opcional |
| `screenai status` muestra `stopped` | El panel no está en marcha | Normal si no lo has abierto; `screenai chat` |
| `no se encontró "modules-right"` | `config.jsonc` de Waybar sin ese bloque | Añade `modules-right` o usa `screenai waybar snippet` a mano |
| El icono no se actualiza | Waybar no recibe la señal | `pkill -RTMIN+12 waybar` |

## Configuración

| Síntoma | Causa | Solución |
|---------|-------|----------|
| `config.toml inválido (…)` | Error de sintaxis TOML | Corrige la línea indicada; `screenai config validate` |
| `clave desconocida: …` | Clave que no existe en el esquema | Revisa el nombre en [CONFIGURATION.md](CONFIGURATION.md) |
| `la config usa el formato v0.1` | Tabla `[api]` antigua | `screenai config migrate` |
| `models.mode='fixed' requiere models.fixed` | Modo fijo sin modelo | `screenai model mode fixed <proveedor:modelo>` |
| `sites.<nombre> debe contener {q}` | Plantilla sin `{q}` | Corrige la URL con `screenai site add` |
| `doctor` muestra `✘ … (falta API key)` pero la petición funciona | Con `openai` + `base_url` (LM Studio) no hace falta clave, pero `doctor` lo marca | Falso positivo conocido; comprueba con `screenai ask "prueba"` |

## Instalador

| Síntoma | Causa | Solución |
|---------|-------|----------|
| `pacman no pudo instalar todo` | Paquetes faltantes o conflictos | Revisa la salida; instala a mano con `sudo pacman -S --needed …` |
| `no se pudo descargar la voz; se usará espeak-ng` | Sin red o Hugging Face no accesible | Vuelve a ejecutar `bash install.sh` cuando haya red |
| `<ruta>/.local/bin no está en tu PATH` | PATH incompleto | Añade `~/.local/bin` a tu `PATH` |
| `venv antiguo sin acceso a GTK del sistema: se recrea` | Venv de una instalación previa | Aviso normal; el instalador lo recrea |

## Recoger información para un informe

```bash
screenai --version
screenai doctor
screenai config show          # claves enmascaradas
screenai ask -v "…" 2>&1 | tail -50
```

Para logs del panel, arranca el proceso a mano con `SCREENAI_LOG=DEBUG` (la variable solo afecta al panel).

No incluyas claves de API en el informe; `config show` ya las enmascara.
