#!/usr/bin/env bash
# ScreenAI — installer / updater (safe to re-run; never overwrites your config or shortcut state).
#   bash install.sh [--yes]     --yes: install missing pacman packages without asking
set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; BOLD='\033[1m'; NC='\033[0m'
ok()   { echo -e "  ${GREEN}✔${NC} $1"; }
warn() { echo -e "  ${YELLOW}⚠${NC}  $1"; }
err()  { echo -e "  ${RED}✘${NC} $1"; }
step() { echo -e "\n${BLUE}${BOLD}→ $1${NC}"; }

ASSUME_YES=false
[[ "${1:-}" == "--yes" ]] && ASSUME_YES=true

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$HOME/.local/share/screenai"
VENV_DIR="$INSTALL_DIR/venv"
CONF_DIR="$HOME/.config/screenai"
BIN_DIR="$HOME/.local/bin"
VOICES_DIR="$HOME/.local/share/piper/voices"
HYPR_CONF="$HOME/.config/hypr/conf.d/screenai.conf"
HYPR_MAIN="$HOME/.config/hypr/hyprland.conf"
HYPR_BINDINGS="$HOME/.config/hypr/bindings.conf"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$SCRIPT_DIR/pyproject.toml")"

echo -e "\n${BOLD}🤖 ScreenAI ${VERSION} — instalador${NC}"

# ── 1. System dependencies ───────────────────────────────────────────────────
step "Comprobando dependencias del sistema"
# binary:package:purpose
DEPS=(
    "grim:grim:captura de pantalla"
    "pw-record:pipewire:grabar voz"
    "notify-send:libnotify:notificaciones"
    "espeak-ng:espeak-ng:voz de respaldo"
    "xdg-open:xdg-utils:abrir sitios"
    "gtk-launch:gtk3:lanzar apps"
    "canberra-gtk-play:libcanberra:sonidos"
    "python3:python:intérprete"
    "gum:gum:TUI de configuración"
)
MISSING_PKGS=()
for dep in "${DEPS[@]}"; do
    IFS=: read -r bin pkg purpose <<<"$dep"
    if command -v "$bin" &>/dev/null; then
        ok "$bin ($purpose)"
    else
        err "$bin ($purpose) → paquete $pkg"
        MISSING_PKGS+=("$pkg")
    fi
done
for lib in gtk4 gtk4-layer-shell python-gobject; do
    if pacman -Q "$lib" &>/dev/null; then ok "$lib (panel de chat)"; else err "$lib (panel de chat)"; MISSING_PKGS+=("$lib"); fi
done
if ! command -v omarchy-launch-walker &>/dev/null && ! command -v walker &>/dev/null \
    && ! command -v wofi &>/dev/null && ! command -v rofi &>/dev/null; then
    err "lanzador de menú (walker, wofi o rofi)"
    MISSING_PKGS+=("wofi")
fi
command -v memoseb &>/dev/null && ok "memoseb (memoria)" || warn "memoseb no encontrado: la memoria quedará desactivada (npm i -g memoseb)"
command -v ollama &>/dev/null && ok "ollama (modelos locales, opcional)" || warn "ollama no encontrado (opcional, para modelos locales)"

if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
    echo "  Faltan: ${MISSING_PKGS[*]}"
    if $ASSUME_YES || { read -rp "  ¿Instalarlos con 'sudo pacman -S --needed'? [s/N] " r && [[ "$r" =~ ^[sSyY]$ ]]; }; then
        sudo pacman -S --needed "${MISSING_PKGS[@]}" || warn "pacman no pudo instalar todo; revisa los mensajes"
    else
        warn "Continuando sin instalarlos (algunas funciones no estarán disponibles)"
    fi
fi

# ── 2. Python environment ────────────────────────────────────────────────────
step "Entorno de Python"
mkdir -p "$INSTALL_DIR" "$CONF_DIR" "$BIN_DIR" "$VOICES_DIR"
chmod 700 "$CONF_DIR"
NEEDS_NEW_VENV=false
if [[ ! -x "$VENV_DIR/bin/python3" ]] || ! "$VENV_DIR/bin/python3" -c "" 2>/dev/null \
    || ! grep -q "include-system-site-packages = true" "$VENV_DIR/pyvenv.cfg" 2>/dev/null; then
    NEEDS_NEW_VENV=true
fi
OLD_VENV="$VENV_DIR.old"
if $NEEDS_NEW_VENV; then
    # Venvs can't be moved (shebangs embed their path): park the old one and restore it on failure.
    rm -rf "$OLD_VENV"
    [[ -d "$VENV_DIR" ]] && mv "$VENV_DIR" "$OLD_VENV"
    python3 -m venv --system-site-packages "$VENV_DIR"
fi
if ! "$VENV_DIR/bin/python3" -m pip install --quiet --upgrade pip \
    || ! "$VENV_DIR/bin/python3" -m pip install --quiet "$SCRIPT_DIR[claude,openai,tts]"; then
    err "pip no pudo instalar screenai; no se cambió nada más (revisa la red o los mensajes de pip)"
    if $NEEDS_NEW_VENV; then
        rm -rf "$VENV_DIR"
        [[ -d "$OLD_VENV" ]] && mv "$OLD_VENV" "$VENV_DIR"
    fi
    exit 1
fi
rm -rf "$OLD_VENV"
$NEEDS_NEW_VENV && ok "venv creado en $VENV_DIR (con acceso a GTK del sistema)"
ok "screenai $VERSION instalado en el venv"

# ── 3. Piper voice ───────────────────────────────────────────────────────────
step "Voz en español (piper)"
VOICE_NAME="es_ES-sharvard-medium"
VOICE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/es/es_ES/sharvard/medium"
if [[ ! -f "$VOICES_DIR/$VOICE_NAME.onnx" ]]; then
    if wget -q --show-progress -O "$VOICES_DIR/$VOICE_NAME.onnx" "$VOICE_URL/$VOICE_NAME.onnx" \
        && wget -q -O "$VOICES_DIR/$VOICE_NAME.onnx.json" "$VOICE_URL/$VOICE_NAME.onnx.json"; then
        ok "voz descargada (~60 MB)"
    else
        rm -f "$VOICES_DIR/$VOICE_NAME.onnx" "$VOICES_DIR/$VOICE_NAME.onnx.json"
        warn "no se pudo descargar la voz; se usará espeak-ng"
    fi
else
    ok "voz ya instalada"
fi

# ── 4. Scripts and commands ──────────────────────────────────────────────────
step "Comandos"
rm -f "$INSTALL_DIR"/screenai.sh "$INSTALL_DIR"/screenai_voice.sh "$INSTALL_DIR"/screenai_toggle.sh \
      "$INSTALL_DIR"/screenai_query.py "$INSTALL_DIR"/screenai_tts.py
for s in screenai-menu screenai-voice screenai-toggle; do
    install -m 755 "$SCRIPT_DIR/scripts/$s.sh" "$INSTALL_DIR/$s.sh"
    ln -sf "$INSTALL_DIR/$s.sh" "$BIN_DIR/$s"
done
install -m 644 "$SCRIPT_DIR/prompts.txt" "$SCRIPT_DIR/wofi.css" "$INSTALL_DIR/"
ln -sf "$VENV_DIR/bin/screenai" "$BIN_DIR/screenai"
ok "screenai, screenai-menu, screenai-voice y screenai-toggle en $BIN_DIR"
[[ ":$PATH:" == *":$BIN_DIR:"* ]] || warn "$BIN_DIR no está en tu PATH"

# ── 5. Configuration ─────────────────────────────────────────────────────────
step "Configuración"
if [[ ! -f "$CONF_DIR/config.toml" ]]; then
    install -m 600 "$SCRIPT_DIR/config.toml.example" "$CONF_DIR/config.toml"
    ok "config.toml creado — añade tu API key con: screenai provider key gemini"
else
    chmod 600 "$CONF_DIR/config.toml"
    ok "config.toml existente conservado"
    "$VENV_DIR/bin/screenai" config validate || true
fi
if [[ -f "$CONF_DIR/system_prompt.txt" ]] && ! cmp -s "$SCRIPT_DIR/system_prompt.txt" "$CONF_DIR/system_prompt.txt"; then
    cp "$CONF_DIR/system_prompt.txt" "$CONF_DIR/system_prompt.txt.bak"
    warn "system_prompt.txt actualizado (tu versión anterior quedó en system_prompt.txt.bak)"
fi
install -m 644 "$SCRIPT_DIR/system_prompt.txt" "$CONF_DIR/system_prompt.txt"
"$VENV_DIR/bin/screenai" remind sync >/dev/null 2>&1 && ok "recordatorios sincronizados" || true

# ── 6. Hyprland shortcuts ────────────────────────────────────────────────────
step "Atajos de Hyprland"
mkdir -p "$(dirname "$HYPR_CONF")"
if [[ ! -f "$HYPR_CONF" ]]; then
    cp "$SCRIPT_DIR/hypr_screenai.conf" "$HYPR_CONF"
    ok "creado $HYPR_CONF (atajos DESACTIVADOS por defecto)"
else
    ok "$HYPR_CONF conservado ($("$BIN_DIR/screenai-toggle" status))"
    # Regenerate with the current command names, keeping the enabled/disabled state.
    if grep -q "^bindd = SUPER, V," "$HYPR_CONF"; then "$BIN_DIR/screenai-toggle" on >/dev/null; \
    else "$BIN_DIR/screenai-toggle" off >/dev/null; fi
fi
SOURCE_LINE="source = $HYPR_CONF"
if ! grep -qsF "screenai.conf" "$HYPR_BINDINGS" "$HYPR_MAIN"; then
    TARGET="$HYPR_BINDINGS"; [[ -f "$TARGET" ]] || TARGET="$HYPR_MAIN"
    if [[ -f "$TARGET" ]]; then
        printf '\n# ScreenAI\n%s\n' "$SOURCE_LINE" >>"$TARGET"
        ok "source agregado a $TARGET"
    else
        warn "agrega manualmente a tu config de Hyprland: $SOURCE_LINE"
    fi
fi

# ── Summary ──────────────────────────────────────────────────────────────────
echo -e "\n${GREEN}${BOLD}✅ ScreenAI ${VERSION} instalado${NC}\n"
cat <<EOF
Próximos pasos:
  1. Configura modelos, keys, permisos y recordatorios:   screenai setup
  2. Activa los atajos (Super+V pega hasta que lo hagas):  screenai-toggle on   (o Super+Alt+V)
       Super+V / Super+Shift+V  voz    Super+Shift+S  menú    Super+Shift+A  chat
  3. Ícono del chat en Waybar (opcional, pregunta antes):  screenai waybar install
  4. Diagnóstico:                                          screenai doctor
EOF
