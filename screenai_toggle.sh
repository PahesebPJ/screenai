#!/usr/bin/env bash
# ============================================================
# ScreenAI — Toggle (Activar / Desactivar)
# Habilita o deshabilita los atajos de ScreenAI en Hyprland.
# Por defecto ScreenAI se mantiene desactivado.
#
# Uso:
#   screenai-toggle          # Alterna entre activado y desactivado
#   screenai-toggle on       # Activa ScreenAI
#   screenai-toggle off      # Desactiva ScreenAI
#   screenai-toggle status   # Muestra el estado actual
# ============================================================
set -euo pipefail

HYPR_CONF="$HOME/.config/hypr/conf.d/screenai.conf"
TMP="/tmp/screenai"
PID_FILE="$TMP/recording.pid"

is_enabled() {
    grep -q "^bindd = SUPER, V," "$HYPR_CONF" 2>/dev/null
}

write_config() {
    local mode="$1"
    mkdir -p "$(dirname "$HYPR_CONF")"

    if [[ "$mode" == "on" ]]; then
        cat > "$HYPR_CONF" << 'EOF'
# ScreenAI — Configuración de Hyprland (ESTADO: ACTIVADO)

# Comando para activar/desactivar ScreenAI rápidamente
bindd = SUPER ALT, V, ScreenAI (Activar/Desactivar), exec, /home/alan/.local/bin/screenai-toggle

# Liberar Super+V (pegar universal) mientras ScreenAI está activo
unbind = SUPER, V

# 1. Modo Menú Visual (Walker / Prompts predefinidos o texto)
bindd = SUPER SHIFT, S, ScreenAI (Menú), exec, /home/alan/.local/bin/screenai

# 2. Modo Voz Directo (Sin menú: captura, graba tu voz y responde al pulsar de nuevo)
bindd = SUPER SHIFT, V, ScreenAI (Voz), exec, /home/alan/.local/bin/screenai-voice
bindd = SUPER, V, ScreenAI (Voz Rápida), exec, /home/alan/.local/bin/screenai-voice
EOF
    else
        cat > "$HYPR_CONF" << 'EOF'
# ScreenAI — Configuración de Hyprland (ESTADO: DESACTIVADO)

# Comando para activar/desactivar ScreenAI rápidamente
bindd = SUPER ALT, V, ScreenAI (Activar/Desactivar), exec, /home/alan/.local/bin/screenai-toggle

# Atajos desactivados (Super + V funciona normalmente para pegar):
# bindd = SUPER SHIFT, S, ScreenAI (Menú), exec, /home/alan/.local/bin/screenai
# bindd = SUPER SHIFT, V, ScreenAI (Voz), exec, /home/alan/.local/bin/screenai-voice
# bindd = SUPER, V, ScreenAI (Voz Rápida), exec, /home/alan/.local/bin/screenai-voice
EOF
    fi
}

stop_active_recording() {
    if [[ -f "$PID_FILE" ]]; then
        REC_PID=$(cat "$PID_FILE" 2>/dev/null || echo "")
        rm -f "$PID_FILE"
        if [[ -n "$REC_PID" ]]; then
            kill -2 "$REC_PID" 2>/dev/null || true
        fi
    fi
    pkill -f "screenai_tts.py" 2>/dev/null || true
}

enable_screenai() {
    write_config "on"
    hyprctl reload >/dev/null 2>&1 || true
    notify-send "ScreenAI 🟢" "Activado (Super+V / Super+Shift+V / Super+Shift+S listos)" -t 4000 -u low
    echo "ScreenAI: ACTIVADO"
}

disable_screenai() {
    stop_active_recording
    write_config "off"
    hyprctl reload >/dev/null 2>&1 || true
    notify-send "ScreenAI 🔴" "Desactivado (Super+V restaurado a Pegar)" -t 4000 -u low
    echo "ScreenAI: DESACTIVADO"
}

ACTION="${1:-toggle}"

case "$ACTION" in
    on|enable|start|1)
        enable_screenai
        ;;
    off|disable|stop|0)
        disable_screenai
        ;;
    status)
        if is_enabled; then
            echo "ScreenAI está ACTIVADO"
        else
            echo "ScreenAI está DESACTIVADO"
        fi
        ;;
    toggle|*)
        if is_enabled; then
            disable_screenai
        else
            enable_screenai
        fi
        ;;
esac
