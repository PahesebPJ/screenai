#!/usr/bin/env bash
# ScreenAI — menu mode (Super+Shift+S).
# Prompts starting with "📷" attach a screenshot up front; anything typed freely is sent as-is
# and the model decides whether it needs to look at the screen.
set -euo pipefail

SCREENAI_HOME="${SCREENAI_HOME:-$HOME/.local/share/screenai}"
SCREENAI_BIN="${SCREENAI_BIN:-$SCREENAI_HOME/venv/bin/screenai}"
PROMPTS="$SCREENAI_HOME/prompts.txt"
TITLE="ScreenAI ✨"

pick() {
    if command -v omarchy-launch-walker &>/dev/null; then
        omarchy-launch-walker --dmenu -p "$TITLE" <"$PROMPTS" 2>/dev/null
    elif command -v walker &>/dev/null; then
        walker --dmenu -p "$TITLE" <"$PROMPTS" 2>/dev/null
    elif command -v wofi &>/dev/null; then
        wofi --dmenu --prompt "$TITLE" --width 580 --lines 10 --insensitive \
            --style "$SCREENAI_HOME/wofi.css" <"$PROMPTS" 2>/dev/null
    elif command -v rofi &>/dev/null; then
        rofi -dmenu -p "$TITLE" <"$PROMPTS" 2>/dev/null
    else
        notify-send "ScreenAI" "❌ No se encontró lanzador (walker, wofi o rofi)" -u critical -t 8000
        return 1
    fi
}

PROMPT=$(pick) || exit 0
[[ -z "${PROMPT// /}" ]] && exit 0

ARGS=(ask --notify --speak)
if [[ "$PROMPT" == "📷"* ]]; then
    ARGS+=(--screen)
    PROMPT="${PROMPT#📷}"
    PROMPT="${PROMPT# }"
    [[ -z "${PROMPT// /}" ]] && PROMPT="¿Qué hay en esta pantalla?"
fi

notify-send "ScreenAI" "🤖 Pensando..." -t 15000 -u low
exec "$SCREENAI_BIN" "${ARGS[@]}" -- "$PROMPT"
