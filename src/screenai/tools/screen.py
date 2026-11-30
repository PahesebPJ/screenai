from __future__ import annotations

import subprocess
from typing import Any

from ..config import Config, runtime_dir
from ..providers.base import Media, ToolSpec
from .base import Tool, ToolContext, ToolOutput


def capture(config: Config) -> Media:
    """Full-screen capture with grim. Raises RuntimeError with a user-safe message on failure."""
    out_dir = runtime_dir(config)
    out_dir.mkdir(parents=True, exist_ok=True)
    fmt = config.get("capture.format", "jpeg")
    if fmt == "png":
        path, cmd, mime = out_dir / "screenshot.png", ["grim", "-t", "png"], "image/png"
    else:
        quality = int(config.get("capture.quality", 80))
        quality = min(max(quality, 10), 100)
        path, cmd, mime = out_dir / "screenshot.jpg", ["grim", "-t", "jpeg", "-q", str(quality)], "image/jpeg"
    try:
        subprocess.run([*cmd, str(path)], check=True, capture_output=True, timeout=10)
    except FileNotFoundError:
        raise RuntimeError("grim no está instalado (sudo pacman -S grim)") from None
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"no se pudo capturar la pantalla ({type(e).__name__})") from None
    data = path.read_bytes()
    path.unlink(missing_ok=True)
    return Media(data=data, mime=mime)


def _run(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    try:
        image = capture(ctx.config)
    except RuntimeError as e:
        return ToolOutput(text=str(e), is_error=True)
    return ToolOutput(text="Captura tomada; la imagen se adjunta a continuación.", images=[image])


SPEC = ToolSpec(
    name="capture_screen",
    description=("Toma una captura de la pantalla actual del usuario. Úsala SOLO cuando la petición "
                 "requiera ver lo que hay en pantalla (p. ej. 'qué es esto', 'explica este error', "
                 "'lee esto'). No la uses para órdenes como abrir sitios o apps."),
    parameters={"type": "object", "properties": {}, "required": []},
)


def tools(config: Config) -> list[Tool]:
    return [Tool(spec=SPEC, run=_run, describe=lambda _a: "Tomar una captura de tu pantalla",
                 default_policy="allow")]
