"""GTK4 chat panel (layer-shell overlay on Hyprland) driven over IPC.

Run with `python -m screenai.daemon.panel [--hidden]`. gtk4-layer-shell only works when its library is
loaded before libwayland, so the process re-execs itself once with LD_PRELOAD (see
`ensure_layer_shell_preload`); without the library it falls back to a normal window titled "ScreenAI".
"""
from __future__ import annotations

import argparse
import glob
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .. import config as cfgmod
from ..errors import ProviderError, ScreenAIError
from ..providers.base import Message
from . import ipc, waybar

log = logging.getLogger("screenai.panel")

APP_ID = "dev.seb.screenai"
NAMESPACE = "screenai"
LAYER_LIB_GLOBS = ("/usr/lib/libgtk4-layer-shell.so*", "/usr/lib64/libgtk4-layer-shell.so*",
                   "/usr/lib/*/libgtk4-layer-shell.so*")
ENV_ORIG_PRELOAD = "SCREENAI_ORIG_LD_PRELOAD"
ENV_NO_LAYER = "SCREENAI_NO_LAYER_SHELL"
MAX_HISTORY = 20
CONFIRM_TIMEOUT = 60.0
CAPTURE_SETTLE_SECONDS = 0.3
MAX_ASK_CHARS = 8000
WIDTH, HEIGHT = 420, 560


def _find_layer_shell_lib() -> str | None:
    for pattern in LAYER_LIB_GLOBS:
        matches = sorted(glob.glob(pattern), key=len)
        if matches:
            return matches[0]
    return None


def _wants_overlay() -> bool:
    """ui.panel_style: "window" (default) is a normal floating window the compositor can move with
    Super+drag; "overlay" pins a layer-shell surface to the top-right corner, which cannot be moved."""
    try:
        from .. import config as cfgmod

        return cfgmod.load().get("ui.panel_style") == "overlay"
    except Exception:  # noqa: BLE001 - a broken config must not stop the panel from starting
        return False


def ensure_layer_shell_preload(argv: list[str] | None = None) -> bool:
    """Re-exec with LD_PRELOAD=libgtk4-layer-shell when needed. Returns False if no re-exec is required."""
    current = os.environ.get("LD_PRELOAD", "")
    if "libgtk4-layer-shell" in current or os.environ.get(ENV_NO_LAYER) or not _wants_overlay():
        return False
    lib = _find_layer_shell_lib()
    if not lib:
        return False
    env = dict(os.environ)
    env[ENV_ORIG_PRELOAD] = current
    env["LD_PRELOAD"] = f"{lib}:{current}" if current else lib
    args = sys.argv[1:] if argv is None else argv
    os.execve(sys.executable, [sys.executable, "-P", "-m", "screenai.daemon.panel", *args], env)
    return True


def _restore_ld_preload() -> None:
    """Children (players, launched apps) must not inherit the layer-shell preload."""
    if ENV_ORIG_PRELOAD not in os.environ:
        return
    original = os.environ.pop(ENV_ORIG_PRELOAD)
    if original:
        os.environ["LD_PRELOAD"] = original
    else:
        os.environ.pop("LD_PRELOAD", None)


if __name__ == "__main__":
    ensure_layer_shell_preload()

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

try:
    gi.require_version("GLibUnix", "2.0")
    from gi.repository import GLibUnix
except (ValueError, ImportError):
    GLibUnix = None

LayerShell: Any = None
if "libgtk4-layer-shell" in os.environ.get("LD_PRELOAD", "") and not os.environ.get(ENV_NO_LAYER):
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell as LayerShell
    except (ValueError, ImportError):
        LayerShell = None


CSS = """
window.screenai { background: transparent; }
.sai-root { background-color: alpha(@theme_bg_color, 0.94); color: @theme_fg_color; border-radius: 14px;
  border: 1px solid alpha(@theme_fg_color, 0.18); padding: 10px; }
.sai-title { font-weight: bold; }
.sai-dim { opacity: 0.6; font-size: 0.85em; }
.sai-status { opacity: 0.7; font-size: 0.85em; min-height: 18px; }
.sai-bubble { padding: 7px 11px; border-radius: 12px; }
.sai-user { background-color: alpha(@theme_selected_bg_color, 0.85); color: @theme_selected_fg_color; }
.sai-assistant { background-color: alpha(@theme_fg_color, 0.10); }
.sai-system { opacity: 0.65; font-size: 0.9em; padding: 2px 8px; }
.sai-reminder { background-color: alpha(@theme_selected_bg_color, 0.18); border-radius: 12px; opacity: 0.9;
  padding: 6px 10px; }
.sai-error { color: #e5484d; opacity: 1; }
.sai-card { border: 1px solid alpha(@theme_fg_color, 0.25); background-color: alpha(@theme_fg_color, 0.06);
  border-radius: 10px; padding: 8px; }
.sai-input { min-height: 30px; }
"""


# ── pure helpers (no GTK) ────────────────────────────────────────────────────
def trim_history(messages: list[Message], limit: int = MAX_HISTORY) -> list[Message]:
    """Keep the last `limit` messages starting at a user turn, and only the newest image-bearing message."""
    out = list(messages)
    if len(out) > limit:
        out = out[-limit:]
        start = next((i for i, m in enumerate(out) if m.role == "user"), None)
        out = out[start:] if start is not None else []
    newest = max((i for i, m in enumerate(out) if m.images or m.audio), default=-1)
    for i, m in enumerate(out):
        if i != newest:
            m.images = []
            m.audio = []
    return out


def describe_error(exc: BaseException, redact: Callable[[str], str]) -> str:
    if isinstance(exc, ProviderError):
        return redact(exc.user_message())
    if isinstance(exc, ScreenAIError):
        return redact(str(exc))
    return redact(f"Error inesperado ({type(exc).__name__}): {exc}")[:300]


class ConfirmRequest:
    """One pending Permitir/Cancelar decision, settled exactly once from any thread."""

    def __init__(self, title: str, detail: str) -> None:
        self.title = title
        self.detail = detail
        self.event = threading.Event()
        self.outcome: str | None = None  # approved | denied | timeout | cancelled
        self._lock = threading.Lock()
        self.ui: dict[str, Any] = {}

    def settle(self, outcome: str) -> bool:
        with self._lock:
            if self.outcome is not None:
                return False
            self.outcome = outcome
        self.event.set()
        return True

    @property
    def approved(self) -> bool:
        return self.outcome == "approved"


@dataclass
class PanelConfirmer:
    """Confirmer for the panel's own Agent: blocks the worker thread on the inline card."""
    request: Callable[[str, str, float], bool]
    timeout: float = CONFIRM_TIMEOUT
    calls: list[tuple[str, str]] = field(default_factory=list)

    def confirm(self, title: str, detail: str) -> bool:
        self.calls.append((title, detail))
        return self.request(title, detail, self.timeout)


def _idle(fn: Callable[..., Any], *args: Any) -> None:
    def run() -> bool:
        try:
            fn(*args)
        except Exception:
            log.exception("UI callback failed")
        return GLib.SOURCE_REMOVE

    GLib.idle_add(run)


# ── panel ────────────────────────────────────────────────────────────────────
class ChatPanel:
    def __init__(self, app: Gtk.Application, config_path: str | None = None) -> None:
        self.app = app
        self.config_path = config_path
        self.config = cfgmod.load(config_path)
        self.history: list[Message] = []
        self.pending: set[ConfirmRequest] = set()
        self._visible = False
        self._busy = False
        self._ghost_hidden = False
        self.server: ipc.IPCServer | None = None
        self._build()

    # ── construction ─────────────────────────────────────────────────────────
    def _build(self) -> None:
        win = Gtk.ApplicationWindow(application=self.app, title="ScreenAI")
        win.set_default_size(WIDTH, HEIGHT)
        win.add_css_class("screenai")
        self.window = win
        self.layered = bool(LayerShell is not None and LayerShell.is_supported())
        if self.layered:
            LayerShell.init_for_window(win)
            LayerShell.set_namespace(win, NAMESPACE)
            LayerShell.set_layer(win, LayerShell.Layer.TOP)
            LayerShell.set_anchor(win, LayerShell.Edge.TOP, True)
            LayerShell.set_anchor(win, LayerShell.Edge.RIGHT, True)
            LayerShell.set_margin(win, LayerShell.Edge.TOP, 8)
            LayerShell.set_margin(win, LayerShell.Edge.RIGHT, 12)
            LayerShell.set_keyboard_mode(win, LayerShell.KeyboardMode.ON_DEMAND)
            win.set_decorated(False)
        else:
            log.info("layer-shell unavailable; using a regular window")

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.add_css_class("sai-root")
        root.append(self._build_header())

        self.messages = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_child(self.messages)
        self.scroller.get_vadjustment().connect("notify::upper", self._on_scroll_extent)
        root.append(self.scroller)

        self.status_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.status_label.add_css_class("sai-status")
        root.append(self.status_label)
        root.append(self._build_input())
        win.set_child(root)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        win.add_controller(keys)
        win.connect("close-request", self._on_close_request)
        self._greet()

    def _build_header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(label="ScreenAI")
        title.add_css_class("sai-title")
        self.model_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, hexpand=True)
        self.model_label.add_css_class("sai-dim")
        self._set_model(self._configured_model())
        self.voice_button = Gtk.ToggleButton(label="🔊", tooltip_text="Leer las respuestas en voz alta")
        self.voice_button.set_active(bool(self.config.get("tts.enabled", True)))
        self.voice_button.connect("toggled", self._on_voice_toggled)
        stop_button = Gtk.Button(label="⏹", tooltip_text="Detener la voz")
        stop_button.connect("clicked", lambda _b: threading.Thread(target=self._stop_speech, daemon=True).start())
        self.clear_button = Gtk.Button(label="🗑", tooltip_text="Nueva conversación")
        self.clear_button.connect("clicked", lambda _b: self.clear())
        close_button = Gtk.Button(label="✕", tooltip_text="Ocultar (Esc)")
        close_button.connect("clicked", lambda _b: self.set_visible(False))
        header.append(title)
        header.append(self.model_label)
        for button in (self.voice_button, stop_button, self.clear_button, close_button):
            button.add_css_class("flat")
            header.append(button)
        return header

    def _build_input(self) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry = Gtk.Entry(hexpand=True, placeholder_text="Escribe un mensaje…")
        self.entry.add_css_class("sai-input")
        self.entry.connect("activate", lambda _e: self._send_from_entry())
        self.shot_button = Gtk.ToggleButton(label="📷", tooltip_text="Adjuntar una captura de pantalla")
        self.send_button = Gtk.Button(label="Enviar")
        self.send_button.add_css_class("suggested-action")
        self.send_button.connect("clicked", lambda _b: self._send_from_entry())
        for widget in (self.entry, self.shot_button, self.send_button):
            row.append(widget)
        return row

    def _greet(self) -> None:
        self.add_message("system", "Escribe tu pregunta. Usa 📷 para adjuntar una captura de pantalla.")

    # ── visibility ───────────────────────────────────────────────────────────
    @property
    def visible(self) -> bool:
        return self._visible

    @property
    def busy(self) -> bool:
        return self._busy

    def set_visible(self, visible: bool) -> None:
        if visible:
            self._present()
        else:
            self.window.set_visible(False)
        if visible != self._visible:
            self._visible = visible
            self._refresh_waybar()

    def toggle(self) -> bool:
        self.set_visible(not self._visible)
        return self._visible

    def _present(self) -> None:
        if self.layered:
            LayerShell.set_keyboard_mode(self.window, LayerShell.KeyboardMode.EXCLUSIVE)
            GLib.timeout_add(300, self._release_exclusive)
        self.window.present()
        GLib.idle_add(self._focus_entry)

    def _release_exclusive(self) -> bool:
        if self.layered:
            LayerShell.set_keyboard_mode(self.window, LayerShell.KeyboardMode.ON_DEMAND)
        return GLib.SOURCE_REMOVE

    def _focus_entry(self) -> bool:
        if self.entry.get_sensitive():
            self.entry.grab_focus()
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _refresh_waybar() -> None:
        threading.Thread(target=waybar.refresh, daemon=True).start()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self.set_visible(False)
        return True

    def _on_key(self, _ctrl: Gtk.EventControllerKey, keyval: int, _code: int, _state: Any) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.set_visible(False)
            return True
        return False

    # ── messages ─────────────────────────────────────────────────────────────
    def add_message(self, role: str, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, selectable=True,
                          max_width_chars=44)
        classes = {"user": ("sai-bubble", "sai-user"), "assistant": ("sai-bubble", "sai-assistant"),
                   "reminder": ("sai-reminder",), "error": ("sai-system", "sai-error"),
                   "tool": ("sai-system",), "system": ("sai-system",)}[role]
        for css in classes:
            label.add_css_class(css)
        label.set_halign({"user": Gtk.Align.END, "assistant": Gtk.Align.START}.get(role, Gtk.Align.CENTER))
        if role in ("system", "tool", "error", "reminder"):
            label.set_justify(Gtk.Justification.CENTER)
        self.messages.append(label)
        return label

    def _on_scroll_extent(self, adjustment: Gtk.Adjustment, _pspec: Any) -> None:
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())

    def set_status(self, text: str) -> None:
        self.status_label.set_label(text)

    def clear(self) -> None:
        if self._busy:
            return
        for req in list(self.pending):
            req.settle("cancelled")
            self.pending.discard(req)
        child = self.messages.get_first_child()
        while child is not None:
            self.messages.remove(child)
            child = self.messages.get_first_child()
        self.history = []
        self._greet()
        self.set_status("")

    # ── confirmation cards ───────────────────────────────────────────────────
    def ask_confirmation(self, title: str, detail: str, timeout: float) -> bool:
        """Show an inline Permitir/Cancelar card and block the calling (non-GTK) thread until settled."""
        req = ConfirmRequest(title, detail)
        _idle(self._show_card, req)
        if not req.event.wait(timeout):
            req.settle("timeout")
        _idle(self._finish_card, req)
        return req.approved

    def _show_card(self, req: ConfirmRequest) -> None:
        self.pending.add(req)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("sai-card")
        heading = Gtk.Label(label=req.title, xalign=0, wrap=True, selectable=True)
        heading.add_css_class("sai-title")
        detail = Gtk.Label(label=req.detail, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                           selectable=True, max_width_chars=48)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        allow = Gtk.Button(label="Permitir")
        allow.add_css_class("suggested-action")
        deny = Gtk.Button(label="Cancelar")
        allow.connect("clicked", lambda _b: self._decide(req, "approved"))
        deny.connect("clicked", lambda _b: self._decide(req, "denied"))
        buttons.append(allow)
        buttons.append(deny)
        for widget in (heading, detail, buttons):
            card.append(widget)
        card.set_halign(Gtk.Align.FILL)
        self.messages.append(card)
        req.ui = {"buttons": buttons, "card": card}
        self.set_visible(True)
        if req.outcome is not None:
            self._finish_card(req)

    def _decide(self, req: ConfirmRequest, outcome: str) -> None:
        req.settle(outcome)
        self._finish_card(req)

    def _finish_card(self, req: ConfirmRequest) -> None:
        self.pending.discard(req)
        buttons = req.ui.pop("buttons", None)
        if buttons is None:
            return
        card = req.ui["card"]
        card.remove(buttons)
        text = {"approved": "✔ Permitido", "denied": "✘ Cancelado", "timeout": "⏱ Tiempo agotado: cancelado",
                "cancelled": "✘ Cancelado"}.get(req.outcome or "", "")
        result = Gtk.Label(label=text, xalign=0)
        result.add_css_class("sai-dim")
        card.append(result)

    # ── asking ───────────────────────────────────────────────────────────────
    def _send_from_entry(self) -> None:
        text = self.entry.get_text()
        if self.submit(text, screen=self.shot_button.get_active()):
            self.entry.set_text("")
            self.shot_button.set_active(False)

    def submit(self, text: str, *, screen: bool = False) -> bool:
        text = text.strip()[:MAX_ASK_CHARS]
        if not text or self._busy:
            return False
        self._set_busy(True)
        self.add_message("user", ("📷 " if screen else "") + text)
        self.set_status("Pensando…")
        self.set_visible(True)
        threading.Thread(target=self._worker, args=(text, screen, list(self.history)), daemon=True,
                         name="screenai-ask").start()
        return True

    def _set_busy(self, busy: bool) -> None:
        changed = busy != self._busy
        self._busy = busy
        for widget in (self.entry, self.send_button, self.shot_button, self.clear_button):
            widget.set_sensitive(not busy)
        if not busy:
            GLib.idle_add(self._focus_entry)
        if changed:
            self._refresh_waybar()

    def _worker(self, text: str, screen: bool, history: list[Message]) -> None:
        from ..providers.base import Media
        from ..tools.screen import capture

        try:
            config = cfgmod.load(self.config_path)
            self.config = config
            images: list[Media] = []
            if screen:
                try:
                    images.append(self._while_hidden(lambda: capture(config)))
                except RuntimeError as e:
                    _idle(self._on_error, str(e))
                    return
            result = self._make_agent(config).ask(text, images=images, history=history)
        except Exception as e:
            if not isinstance(e, ScreenAIError):
                log.exception("ask failed")
            _idle(self._on_error, describe_error(e, self.config.redact))
            return
        _idle(self._on_result, result)

    def _make_agent(self, config: cfgmod.Config) -> Any:
        from ..agent import Agent
        from ..tools import build_toolbox

        toolbox = build_toolbox(config)
        tool = toolbox.get("capture_screen")
        if tool is not None:
            original = tool.run
            tool.run = lambda args, ctx: self._while_hidden(lambda: original(args, ctx))
        confirmer = PanelConfirmer(self.ask_confirmation)
        return Agent(config, confirmer=confirmer, on_event=self._on_event, toolbox=toolbox)

    def _while_hidden(self, fn: Callable[[], Any]) -> Any:
        """Run `fn` (a screen capture) with the panel out of the way; called from the worker thread."""
        if not self._visible:
            return fn()
        hidden = threading.Event()

        def hide() -> None:
            self._ghost_hidden = True
            self.window.set_visible(False)
            hidden.set()

        _idle(hide)
        hidden.wait(2)
        time.sleep(CAPTURE_SETTLE_SECONDS)
        try:
            return fn()
        finally:
            _idle(self._restore_ghost)

    def _restore_ghost(self) -> None:
        if self._ghost_hidden:
            self._ghost_hidden = False
            if self._visible:
                self._present()

    def _on_event(self, kind: str, data: dict[str, Any]) -> None:
        _idle(self._handle_event, kind, dict(data))

    def _handle_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "thinking":
            self.set_status(f"Pensando con {data.get('model', '')}…")
            self._set_model(str(data.get("model", "")))
        elif kind == "switch":
            self.set_status(f"Cambiando a {data.get('to', '')} ({data.get('error', '')})…")
        elif kind == "escalate":
            self.set_status(f"Escalando a {data.get('to', '')}…")
        elif kind == "confirm":
            self.set_status("Esperando tu permiso…")
        elif kind == "tool":
            description = str(data.get("description", ""))
            self.set_status(f"{description}…")
            self.add_message("tool", f"🔧 {description}")
        elif kind == "status":
            self.set_status(str(data.get("text", "")))
        elif kind == "vision":
            self.set_status(f"Analizando la pantalla con {data.get('model', '')}…")

    def _on_error(self, message: str) -> None:
        self.add_message("error", message)
        self.set_status("")
        self._set_busy(False)

    def _on_result(self, result: Any) -> None:
        self.history = trim_history(result.history)
        self.add_message("assistant", result.text)
        self._set_model(str(result.spec))
        self.set_status("")
        self._set_busy(False)
        if self.voice_button.get_active():
            threading.Thread(target=self._speak, args=(result.text,), daemon=True).start()

    # ── voice ────────────────────────────────────────────────────────────────
    def _on_voice_toggled(self, button: Gtk.ToggleButton) -> None:
        if button.get_active() and not self.config.get("tts.enabled", True):
            self.set_status("La voz está desactivada en la configuración (tts.enabled)")
        elif not button.get_active():
            threading.Thread(target=self._stop_speech, daemon=True).start()

    def _speak(self, text: str) -> None:
        from .. import tts

        tts.stop()
        tts.speak(text, self.config)

    @staticmethod
    def _stop_speech() -> None:
        from .. import tts

        tts.stop()

    # ── model label ──────────────────────────────────────────────────────────
    def _configured_model(self) -> str:
        from .. import router

        try:
            return str(router.resolve(self.config, "fast"))
        except ScreenAIError:
            return "sin modelo"

    def _set_model(self, text: str) -> None:
        self.model_label.set_label(text)
        self.model_label.set_tooltip_text(text)

    # ── IPC ──────────────────────────────────────────────────────────────────
    def _on_main(self, fn: Callable[[], Any], timeout: float = 3.0) -> tuple[bool, Any]:
        done = threading.Event()
        box: list[Any] = []

        def run() -> None:
            try:
                box.append(fn())
            finally:
                done.set()

        _idle(run)
        if not done.wait(timeout) or not box:
            return False, None
        return True, box[0]

    def handle_ipc(self, request: dict[str, Any]) -> dict[str, Any]:
        cmd = request["cmd"]
        if cmd == "status":
            return {"ok": True, "visible": self._visible, "busy": self._busy, "pid": os.getpid()}
        if cmd == "confirm":
            return self._ipc_confirm(request)
        if cmd == "quit":
            GLib.timeout_add(150, lambda: (self.app.quit(), GLib.SOURCE_REMOVE)[1])
            return {"ok": True}
        handlers: dict[str, Callable[[], Any]] = {
            "toggle": self.toggle,
            "show": lambda: (self.set_visible(True), True)[1],
            "hide": lambda: (self.set_visible(False), False)[1],
        }
        if cmd in handlers:
            ok, visible = self._on_main(handlers[cmd])
            return {"ok": True, "visible": visible} if ok else {"ok": False, "error": "panel busy"}
        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "missing 'text'"}
        if cmd == "reminder":
            def remind() -> bool:
                self.add_message("reminder", f"⏰ {text.strip()[:MAX_ASK_CHARS]}")
                self.set_visible(True)
                return True

            ok, _ = self._on_main(remind)
            return {"ok": ok}
        if cmd == "ask":
            ok, accepted = self._on_main(lambda: self.submit(text, screen=bool(request.get("screen"))))
            if ok and accepted:
                return {"ok": True}
            return {"ok": False, "error": "panel busy" if ok else "panel unresponsive"}
        return {"ok": False, "error": f"unsupported command: {cmd}"}

    def _ipc_confirm(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            timeout = min(max(float(request.get("timeout", CONFIRM_TIMEOUT)), 1.0), 300.0)
        except (TypeError, ValueError):
            timeout = CONFIRM_TIMEOUT
        title = str(request.get("title") or "ScreenAI quiere hacer esto")[:200]
        detail = str(request.get("detail") or "")[:2000]
        return {"ok": True, "approved": self.ask_confirmation(title, detail, timeout)}

    def shutdown(self) -> None:
        for req in list(self.pending):
            req.settle("cancelled")


# ── application ──────────────────────────────────────────────────────────────
def _load_css() -> None:
    provider = Gtk.CssProvider()
    provider.connect("parsing-error", lambda _p, section, err: log.warning("CSS: %s (line %s)", err.message,
                                                                           section.get_start_location().lines))
    provider.load_from_string(CSS)
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def run_app(hidden: bool, config_path: str | None) -> int:
    _restore_ld_preload()
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    state: dict[str, Any] = {"panel": None, "server": None, "code": 0}

    def on_activate(_app: Gtk.Application) -> None:
        if state["panel"] is not None:
            return
        _load_css()
        try:
            panel = ChatPanel(app, config_path)
        except ScreenAIError as e:
            print(f"screenai: {e}", file=sys.stderr)
            state["code"] = 1
            app.quit()
            return
        server = ipc.IPCServer(panel.handle_ipc)
        try:
            server.start()
        except ipc.AlreadyRunning:
            if not hidden:
                ipc.send({"cmd": "toggle"})
            app.quit()
            return
        except OSError as e:
            print(f"screenai: no se pudo abrir el socket IPC: {e}", file=sys.stderr)
            state["code"] = 1
            app.quit()
            return
        app.hold()
        state.update(panel=panel, server=server)
        panel.server = server
        if hidden:
            panel._refresh_waybar()
        else:
            panel.set_visible(True)

    def on_shutdown(_app: Gtk.Application) -> None:
        if state["panel"] is not None:
            state["panel"].shutdown()
        if state["server"] is not None:
            state["server"].stop()
            waybar.refresh()

    def stop(*_a: Any) -> bool:
        app.quit()
        return GLib.SOURCE_REMOVE

    add_signal = GLibUnix.signal_add if GLibUnix is not None else GLib.unix_signal_add
    for sig in (signal.SIGTERM, signal.SIGINT):
        add_signal(GLib.PRIORITY_HIGH, sig, stop)
    app.connect("activate", on_activate)
    app.connect("shutdown", on_shutdown)
    app.run([sys.argv[0]])
    return int(state["code"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="screenai-panel", description="Panel de chat de ScreenAI")
    parser.add_argument("--hidden", action="store_true", help="iniciar sin mostrar el panel")
    parser.add_argument("--config", help="ruta alternativa a config.toml")
    args = parser.parse_args(argv)
    if ipc.is_running():
        if not args.hidden:
            ipc.send({"cmd": "toggle"})
        return 0
    ensure_layer_shell_preload(argv)
    # Only our logger follows SCREENAI_LOG: SDK debug logs would include screenshots and memory payloads.
    logging.basicConfig(level="WARNING", format="%(asctime)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("screenai").setLevel(os.environ.get("SCREENAI_LOG", "WARNING").upper())
    return run_app(args.hidden, args.config)


if __name__ == "__main__":
    sys.exit(main())
