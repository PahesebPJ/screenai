# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/). Versionado semántico.

## [0.2.0] — sin publicar (rama `feature/assistant-v2`)

Reescritura del asistente como paquete Python con bucle de herramientas. Sustituye a los scripts de la v0.1.

### Añadido

- Paquete `src/screenai/` con la CLI `screenai`: `ask`, `config`, `model`, `provider`, `actions`, `site`, `doctor`,
  `remind`, `memory`, `stt`, `chat`, `panel`, `status`, `waybar` y `setup`.
- Bucle de herramientas proveedor-neutral: `capture_screen`, `open_site`, `open_url`, `launch_app`, `remember`,
  `recall`, `set_reminder`, `list_reminders`, `cancel_reminder` y `escalate_to_deep` (solo en modo `auto`).
- Proveedores `gemini`, `claude`, `openai` (incluido cualquier servidor compatible con `base_url`) y `ollama`
  (con `vision_model` para describir capturas a modelos sin visión).
- Permisos por herramienta (`ask` / `allow` / `deny`) en `[actions]`, con confirmación fail-closed por panel,
  notificación con botones, zenity o terminal.
- Sitios configurables con plantillas `{q}` (`[sites]`, `screenai site add|rm|list`).
- Memoria a largo plazo en una bóveda memoseb propia (`memoseb` en el `PATH`), con resumen inyectado en el prompt.
- Recordatorios con timers de `systemd --user` (`screenai remind …`), que solo suenan si el PC está encendido.
- Voz a texto con `stt.engine` (`auto`, `gemini`, `openai`, `whisper`); Whisper local opt-in con
  `screenai stt enable-whisper`.
- Panel de chat GTK4 opcional con socket Unix (`screenai chat`), integración con Waybar (`screenai waybar snippet|install`)
  y atajo `Super+Shift+A`.
- `screenai setup`, una TUI con `gum` que usa los mismos comandos de la CLI.
- `screenai doctor`: comprueba dependencias, configuración y modelos resueltos.
- Configuración v2 con defaults fusionados, avisos de claves desconocidas, validación, migración desde `[api]` de v0.1
  (`screenai config migrate`) y escritura con permisos `600`.
- `screenai-toggle`: activa o desactiva los atajos de Hyprland (`Super+Alt+V`).
- Pruebas con pytest (`tests/`) y lint con `ruff`.

### Cambiado

- La captura de pantalla es **bajo demanda**: el modelo llama a `capture_screen` solo cuando la petición lo necesita.
  Formato por defecto JPEG calidad 80 (`capture.format`, `capture.quality`), en lugar de PNG a pantalla completa.
- `screenai-voice` ya no adjunta captura; `screenai-menu` adjunta una solo si el prompt empieza por 📷.
- Modelos por defecto: `gemini-4-hydrogen` (fast) y `gemini-3.5-flash` (deep; `gemini-4-neon` requiere facturación). Modo `auto` o `fixed`.
- Los atajos quedan **desactivados** tras `install.sh`, para que `Super+V` siga pegando. Se activan con `screenai-toggle on`.
- `Super+V` y `Super+Shift+V` pasan a grabar voz cuando los atajos están activos; `Super+Shift+A` abre el chat.
- Reintentos solo ante `rate_limit` (429), `unavailable` (5xx) y `timeout`, con un reintento al mismo modelo y después
  `models.fallback`. Los errores de autenticación y de petición se muestran sin rotar de modelo.
- `install.sh` comprueba las dependencias del sistema, indica qué paquete falta y ofrece instalarlo (`--yes` para no preguntar).
- Lanzadores de menú: `omarchy-launch-walker`, `walker`, `wofi` o `rofi`, en ese orden.

### Eliminado

- Scripts `screenai.sh`, `screenai_query.py` y `screenai_tts.py`. `install.sh` borra sus copias instaladas.
- Tabla `[api]` (migra a `[providers.*]` y `[models.*]`) y las claves `[capture].mode` y `[capture].output`.
- Rotación de seis modelos ante cualquier error.

### Seguridad

- Las API keys viven en `~/.config/screenai/config.toml` (permisos `600`) o en variables de entorno. `config show`,
  `config get` y `provider show` las enmascaran; los errores pasan por `redact()`.
- `config set` rechaza `api_key`; se guarda con `screenai provider key`.
- Las herramientas no ejecutan shell. `open_url` solo acepta `http` y `https` válidos; `launch_app` busca en las
  entradas `.desktop` instaladas.
- La memoria rechaza guardar contraseñas, claves y tokens; `remember` pide permiso por defecto y lo guardado se
  inyecta en el prompt marcado como datos, no como instrucciones.
- No se pide confirmación de nada que no quepa entero en el diálogo (más de 600 caracteres se rechaza); `open_url`
  limita las URL a 500 caracteres.
- Archivos temporales en `$XDG_RUNTIME_DIR/screenai` (0700, se rechaza si es symlink o ajeno); las capturas se
  borran en cuanto se leen. Respaldo y temporales de la config se crean directamente con permisos 600.
- `config get` enmascara claves también en tablas completas; `config set` rechaza tablas que contengan `api_key`.
- memoseb recibe `--db`/`--project` al final del argv, así ningún argumento puede apuntar a otra bóveda.
- Los subprocesos de Python se lanzan con `-P`, y el modo debug (`SCREENAI_LOG`) solo afecta al logger de screenai.

### Corregido

- Los errores reales (clave inválida, petición mal formada) ya no quedan ocultos tras la rotación de modelos.
  Un modelo sin cuota en tu plan (429 con `limit: 0`, `insufficient_quota`, crédito agotado) muestra «Este modelo
  requiere facturación» con el enlace de facturación del proveedor, sin reintentar ni cambiar de modelo.
  La migración desde v0.1 conserva una red de seguridad equivalente en `models.fallback`.
- Detener la voz (⏹ del panel, `screenai-toggle off`) ya no salta al siguiente reproductor ni a espeak.
- Escalar a `deep` solo se permite antes de ejecutar herramientas, para no repetir acciones.
- El audio se transcribe de antemano si algún modelo posible (deep o fallback) no acepta audio.
- Tipos inválidos en `config.toml` dan un error claro en lugar de un traceback.
- El instalador aborta sin romper nada si `pip` falla y restaura el venv anterior.
- La documentación de la v0.1 contradecía el código en la captura (`.png` frente a `.jpg`), los lanzadores soportados,
  el modelo por defecto y el estado inicial de los atajos. La v0.2 y su documentación coinciden ahora con el código.
