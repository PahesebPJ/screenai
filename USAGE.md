# Guía de uso de ScreenAI v0.2

Esta guía explica cómo usar ScreenAI día a día. Para la arquitectura ver [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md);
para cada clave de configuración, [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## 1. Activar los atajos

Tras `bash install.sh`, el archivo `~/.config/hypr/conf.d/screenai.conf` arranca **desactivado**: `Super+V` sigue pegando.

```bash
screenai-toggle on        # activa los atajos (o pulsa Super+Alt+V)
screenai-toggle status    # ScreenAI está ACTIVADO / DESACTIVADO
screenai-toggle off       # desactiva y devuelve Super+V a "pegar"
```

Al activar, `screenai-toggle` regenera el conf y ejecuta `hyprctl reload`. Los atajos activos son:

| Atajo | Qué hace |
|-------|----------|
| `Super+V` / `Super+Shift+V` | Voz: la primera pulsación empieza a grabar; la segunda envía el audio |
| `Super+Shift+S` | Menú de prompts (walker, wofi o rofi) |
| `Super+Shift+A` | Abre / oculta el chat (`screenai chat`) |

Mientras ScreenAI está activado, `Super+V`, `Super+Shift+S` y `Super+Shift+A` dejan de hacer lo que tuvieran asignado
antes (pegar, la captura de Omarchy, la webapp de ChatGPT, etc.). `screenai-toggle off` se lo devuelve.

## 2. Modo voz

1. Pulsa `Super+V` o `Super+Shift+V`. Suena un aviso y aparece «Escuchando…».
2. Haz tu pregunta. Las grabaciones de menos de 4000 bytes se descartan («Grabación demasiado corta»).
3. Pulsa el atajo otra vez. El audio se envía con `screenai ask --audio … --notify --speak`.

La voz **no** adjunta captura: el modelo decide si necesita mirar la pantalla. Por ejemplo, «¿qué pone este error?»
provoca una captura; «pon música lofi en YouTube» no.

## 3. Modo menú

`Super+Shift+S` abre el lanzador con los prompts de `~/.local/share/screenai/prompts.txt`:

- Un prompt que **empieza por 📷** adjunta una captura desde el principio (`ask --screen`).
- Cualquier otro texto se envía tal cual; el modelo decide si necesita la pantalla.
- Escribir texto libre en el buscador envía ese texto como prompt.

El lanzador se elige en este orden: `omarchy-launch-walker --dmenu`, `walker --dmenu`, `wofi`, `rofi -dmenu`.
Si no hay ninguno, aparece la notificación «No se encontró lanzador».

## 4. Línea de comandos

```bash
screenai ask "¿qué hora es en Tokio?"            # texto
screenai ask --screen "¿qué es esto?"             # adjunta captura desde el inicio
echo "resume este texto" | screenai ask -         # lee la petición de stdin
screenai ask --speak --notify "buenos días"       # responde en voz y con notificación
screenai ask --json "¿qué modelo eres?"          # salida JSON: text, model, escalated, actions
screenai ask -v "abre GitHub"                     # muestra los eventos del bucle (-v)
screenai ask --confirm terminal "abre Firefox"    # fuerza un backend de confirmación
```

`--confirm` acepta `auto` (por defecto), `panel`, `notify`, `zenity` o `terminal`.
Cada respuesta se guarda también en `response.txt`, y cada error en `error.txt`, dentro de `capture.dir` (por defecto `$XDG_RUNTIME_DIR/screenai`, privado 0700).

## 5. Acciones: abrir sitios, URLs y apps

Las acciones tienen permiso `ask` por defecto. Cuando el modelo quiere ejecutar una, aparece una confirmación
con la descripción exacta (incluida la URL):

```text
ScreenAI quiere hacer esto
Abrir YouTube y buscar «música lofi»
https://www.youtube.com/results?search_query=m%C3%BAsica+lofi
```

La confirmación aparece en el panel, o en una notificación con botones, zenity o la terminal, según disponibilidad.

Ejemplos de peticiones:

| Petición | Herramienta que usa el modelo |
|----------|-------------------------------|
| «abre YouTube y busca música lofi» | `open_site` con `site=youtube`, `query=música lofi` |
| «abre https://example.com» | `open_url` (solo `http`/`https`) |
| «abre Spotify» | `launch_app` (busca en los `.desktop` instalados) |

Si `launch_app` encuentra varias apps posibles, el modelo te preguntará cuál quieres.

Sitios disponibles por defecto: `youtube`, `crunchyroll`, `google`, `spotify`, `netflix`, `wikipedia`.

```bash
screenai site list
screenai site add github "https://github.com/search?q={q}"   # la URL debe ser http(s) y contener {q}
screenai site rm github
```

Permisos por herramienta:

```bash
screenai actions list                  # nombre y política de cada herramienta
screenai actions set open_site allow   # sin preguntar
screenai actions set launch_app deny  # desactivada
```

Si ninguna vía de confirmación está disponible, la acción **se rechaza** (fail-closed). La cadena de confirmación se
describe en [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#confirmación-de-acciones).

## 6. Memoria

Cuando pides algo como «recuerda que no tomo azúcar», el modelo usa `remember` (política `ask` por defecto: te pregunta antes de guardar, porque lo guardado se reinyecta en cada sesión).
Después puede consultarla con `recall`, y un resumen de la memoria se inyecta en el prompt. Requiere `memoseb` en el `PATH`.

```bash
screenai memory recall "azúcar" --limit 3
screenai memory list
screenai memory stats
screenai memory forget <id>
screenai memory export memoria.json
screenai memory path
```

La memoria del asistente es una bóveda memoseb propia (por defecto `~/.local/share/screenai/memory.sqlite`, proyecto
`screenai-assistant`), separada de tu memoria de desarrollo. ScreenAI rechaza guardar contraseñas, claves o tokens.

## 7. Recordatorios

Los recordatorios son timers de `systemd --user`. **Solo suenan si el PC está encendido a esa hora** (`Persistent=false`).

```bash
screenai remind add 08:00 "tomar la medicación" --days laborables
screenai remind add 18:30 "llamar a mamá" --date 2026-12-24
screenai remind add 09:00 "revisar correo" --days lun,mie,vie --no-speak
screenai remind list
screenai remind disable <id>      # enable / disable / rm <id>
screenai remind sync              # regenera los timers desde reminders.toml
```

- `--days` acepta `lun, mar, mie, jue, vie, sab, dom` (también con tilde o en inglés), `diario`, `laborables` y `fines`.
- `--days` y `--date` no se pueden combinar. Sin ninguno, el recordatorio se repite todos los días.
- Desde el chat también puedes decir «recuérdame mañana a las 8 …»; el modelo usa `set_reminder` (política `ask`).

## 8. Chat (panel GTK4)

```bash
screenai chat              # abre el panel, o lo oculta/muestra si ya está en marcha
screenai chat --hidden     # arranca el panel sin mostrarlo
screenai panel show|hide|toggle|quit
screenai panel ask "resume la pantalla" --screen
screenai status            # JSON de estado (lo usa Waybar)
```

El panel usa `gtk4-layer-shell` cuando la librería está disponible; si no, se abre como ventana normal titulada «ScreenAI».
Desactívalo con `ui.panel = false` (en ese caso la confirmación salta a notificaciones, zenity o terminal).

### Icono en Waybar (opcional)

```bash
screenai waybar snippet    # muestra el bloque JSON del módulo custom/screenai
screenai waybar install    # muestra el diff, pide confirmación y hace copia de seguridad (.bak-screenai)
screenai waybar install --yes
```

## 9. Voz de salida y de entrada

```bash
screenai stt show                  # motor de voz a texto activo
screenai stt set auto              # auto | gemini | openai | whisper
screenai stt enable-whisper        # instala faster-whisper (≈500 MB de disco, ≈1 GB de RAM al transcribir)
screenai config set tts.enabled false
```

## 10. Cambiar de modelo

```bash
screenai model show                          # modo, proveedor y modelos fast/deep resueltos
screenai model list --provider ollama        # modelos disponibles en el proveedor
screenai model set deep claude:claude-opus-5-5
screenai model mode auto                     # o: screenai model mode fixed gemini:gemini-3.5-flash
screenai model fallback claude:claude-sonnet-5-5
screenai provider show                       # estado de cada proveedor (clave enmascarada)
```

Y la configuración interactiva con `screenai setup`.

## 11. Diagnóstico

```bash
screenai doctor
screenai config validate
screenai config show
```

Si algo falla, consulta [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).
