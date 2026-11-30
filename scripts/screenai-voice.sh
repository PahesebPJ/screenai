#!/usr/bin/env bash
# ScreenAI — voice mode (Super+V / Super+Shift+V), press to start recording, press again to send.
# No screenshot is taken here: the model captures the screen only if the request needs it.
set -euo pipefail

SCREENAI_HOME="${SCREENAI_HOME:-$HOME/.local/share/screenai}"
SCREENAI_BIN="${SCREENAI_BIN:-$SCREENAI_HOME/venv/bin/screenai}"
TMP="${XDG_RUNTIME_DIR:-/tmp/screenai-$(id -u)}"; [[ -n "${XDG_RUNTIME_DIR:-}" ]] && TMP="$TMP/screenai"
mkdir -p -m 700 "$TMP"
chmod 700 "$TMP" 2>/dev/null || true

PID_FILE="$TMP/recording.pid"
AUDIO_FILE="$TMP/voice_prompt.wav"
LOCK_FILE="$TMP/voice.lock"
REC_LOG="$TMP/recording.log"

# Debounce: ignore presses closer than 500 ms (key repeat / double triggers).
NOW=$(date +%s%3N)
LAST=$(cat "$LOCK_FILE" 2>/dev/null || echo 0)
DIFF=$((NOW - LAST))
if [[ $DIFF -ge 0 && $DIFF -lt 500 ]]; then
    exit 0
fi
echo "$NOW" >"$LOCK_FILE"

if [[ -f "$PID_FILE" ]]; then
    REC_PID=$(cat "$PID_FILE" 2>/dev/null || echo "")
    rm -f "$PID_FILE"
    [[ -n "$REC_PID" ]] && kill -INT "$REC_PID" 2>/dev/null || true
    sleep 0.2
    canberra-gtk-play -i audio-volume-change 2>/dev/null || true

    SIZE=$(stat -c%s "$AUDIO_FILE" 2>/dev/null || echo 0)
    if [[ "$SIZE" -lt 4000 ]]; then
        if grep -q "no target node" "$REC_LOG" 2>/dev/null; then
            notify-send "ScreenAI" "🎙️ No hay micrófono disponible. Conéctalo o elige uno: wpctl status / wpctl set-default <id>" -u critical -t 10000
        elif [[ -s "$REC_LOG" ]]; then
            notify-send "ScreenAI" "🎙️ Error al grabar: $(head -c 200 "$REC_LOG")" -u critical -t 10000
        else
            notify-send "ScreenAI" "⚠️ Grabación demasiado corta" -u low -t 3000
        fi
        rm -f "$AUDIO_FILE"
        exit 0
    fi

    notify-send "ScreenAI 🤖" "Procesando tu voz..." -t 15000 -u low
    exec "$SCREENAI_BIN" ask --audio "$AUDIO_FILE" --notify --speak
fi

rm -f "$AUDIO_FILE"
# Without a default source pw-record fails with "no target node available"; fall back to the
# first real (non-monitor) input instead of silently writing an empty WAV.
TARGET=()
if command -v wpctl &>/dev/null && command -v pactl &>/dev/null \
    && ! wpctl inspect @DEFAULT_AUDIO_SOURCE@ &>/dev/null; then
    SRC=$(pactl list short sources 2>/dev/null | awk '$2 !~ /\.monitor$/ {print $2; exit}' || true)
    [[ -n "$SRC" ]] && TARGET=(--target "$SRC")
fi
pw-record "${TARGET[@]}" --rate 16000 --channels 1 "$AUDIO_FILE" 2>"$REC_LOG" &
echo $! >"$PID_FILE"
canberra-gtk-play -i audio-volume-change 2>/dev/null || true
notify-send "ScreenAI 🎙️" "Escuchando... pulsa el atajo otra vez para enviar." -t 15000 -u normal
