#!/usr/bin/env bash
# ScreenAI — enable/disable the Hyprland shortcuts (Super+Alt+V).
# Disabled by default so Super+V keeps working as paste.
#   screenai-toggle [on|off|status|toggle]
set -euo pipefail

HYPR_CONF="$HOME/.config/hypr/conf.d/screenai.conf"
BIN="$HOME/.local/bin"
TMP="${XDG_RUNTIME_DIR:-/tmp/screenai-$(id -u)}"; [[ -n "${XDG_RUNTIME_DIR:-}" ]] && TMP="$TMP/screenai"
PID_FILE="$TMP/recording.pid"

is_enabled() {
    grep -q "^bindd = SUPER, V," "$HYPR_CONF" 2>/dev/null
}

write_config() {
    mkdir -p "$(dirname "$HYPR_CONF")"
    if [[ "$1" == "on" ]]; then
        cat >"$HYPR_CONF" <<EOF
# ScreenAI — Hyprland (ESTADO: ACTIVADO) — generado por screenai-toggle
bindd = SUPER ALT, V, ScreenAI (Activar/Desactivar), exec, $BIN/screenai-toggle
unbind = SUPER, V
unbind = SUPER SHIFT, S
bindd = SUPER SHIFT, S, ScreenAI (Menú), exec, $BIN/screenai-menu
bindd = SUPER SHIFT, V, ScreenAI (Voz), exec, $BIN/screenai-voice
bindd = SUPER, V, ScreenAI (Voz Rápida), exec, $BIN/screenai-voice
unbind = SUPER SHIFT, A
bindd = SUPER SHIFT, A, ScreenAI (Chat), exec, $BIN/screenai chat
# Chat panel: floating window, movable with Super+drag
windowrule = float on, match:class ^(dev\.seb\.screenai)$
windowrule = size 420 560, match:class ^(dev\.seb\.screenai)$
windowrule = move (monitor_w-window_w-20) (monitor_h*0.05), match:class ^(dev\.seb\.screenai)$
EOF
    else
        cat >"$HYPR_CONF" <<EOF
# ScreenAI — Hyprland (ESTADO: DESACTIVADO) — generado por screenai-toggle
# Super+V sigue funcionando para pegar. Activa con Super+Alt+V o: screenai-toggle on
bindd = SUPER ALT, V, ScreenAI (Activar/Desactivar), exec, $BIN/screenai-toggle
# Chat panel: floating window, movable with Super+drag
windowrule = float on, match:class ^(dev\.seb\.screenai)$
windowrule = size 420 560, match:class ^(dev\.seb\.screenai)$
windowrule = move (monitor_w-window_w-20) (monitor_h*0.05), match:class ^(dev\.seb\.screenai)$
EOF
    fi
}

stop_activity() {
    if [[ -f "$PID_FILE" ]]; then
        REC_PID=$(cat "$PID_FILE" 2>/dev/null || echo "")
        rm -f "$PID_FILE"
        [[ -n "$REC_PID" ]] && kill -INT "$REC_PID" 2>/dev/null || true
    fi
    if [[ -f "$TMP/tts.pid" ]]; then
        TTS_PID=$(cat "$TMP/tts.pid" 2>/dev/null || echo "")
        case "$(cat "/proc/$TTS_PID/comm" 2>/dev/null)" in
            pw-play | aplay | paplay | mpv | espeak-ng) kill -TERM "$TTS_PID" 2>/dev/null || true ;;
        esac
    fi
}

enable() {
    write_config on
    hyprctl reload >/dev/null 2>&1 || true
    notify-send "ScreenAI 🟢" "Activado: Super+V voz · Super+Shift+S menú · Super+Shift+A chat" -t 4000 -u low || true
    echo "ScreenAI: ACTIVADO"
}

disable() {
    stop_activity
    write_config off
    hyprctl reload >/dev/null 2>&1 || true
    notify-send "ScreenAI 🔴" "Desactivado (Super+V vuelve a pegar)" -t 4000 -u low || true
    echo "ScreenAI: DESACTIVADO"
}

case "${1:-toggle}" in
    on | enable | start | 1) enable ;;
    off | disable | stop | 0) disable ;;
    status)
        if is_enabled; then echo "ScreenAI está ACTIVADO"; else echo "ScreenAI está DESACTIVADO"; fi ;;
    *)
        if is_enabled; then disable; else enable; fi ;;
esac
