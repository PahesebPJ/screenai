"""Text-to-speech: piper (local neural voice) with espeak-ng fallback.

The running player's PID is written to `<runtime>/tts.pid` so `stop()` (panel ⏹, screenai-toggle off)
can interrupt it from another process; an interrupted player counts as "stopped", never as a failure,
so we don't fall through to the next player/engine and keep talking.
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import wave
from pathlib import Path

from .config import Config, default_runtime_dir, runtime_dir

log = logging.getLogger(__name__)

PLAYERS = (
    ["pw-play"],
    ["aplay", "-q"],
    ["paplay"],
    ["mpv", "--no-video", "--really-quiet"],
)
PID_FILE = "tts.pid"


class Stopped(Exception):
    """The user interrupted playback."""


def _run_tracked(cmd: list[str], pid_dir: Path, timeout: float = 300) -> int:
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    pid_file = pid_dir / PID_FILE
    try:
        pid_file.write_text(str(proc.pid))
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return 1
    finally:
        pid_file.unlink(missing_ok=True)
    if code < 0:
        raise Stopped
    return code


def _play(wav: Path, pid_dir: Path) -> bool:
    for cmd in PLAYERS:
        if not shutil.which(cmd[0]):
            continue
        if _run_tracked([*cmd, str(wav)], pid_dir) == 0:
            return True
    log.warning("no audio player worked (pw-play/aplay/paplay/mpv)")
    return False


def speak_piper(text: str, voice: str, out_dir: Path) -> bool:
    model = Path.home() / ".local/share/piper/voices" / f"{voice}.onnx"
    if not model.exists():
        log.warning("piper voice not found: %s", model)
        return False
    wav = out_dir / "response.wav"
    try:
        from piper.voice import PiperVoice  # type: ignore
    except ImportError:
        if not shutil.which("piper"):
            return False
        proc = subprocess.run(["piper", "--model", str(model), "--output_file", str(wav)],
                              input=text.encode(), capture_output=True, timeout=120, check=False)
        return proc.returncode == 0 and _play(wav, out_dir)
    try:
        piper_voice = PiperVoice.load(str(model))
        with wave.open(str(wav), "w") as wav_file:
            piper_voice.synthesize_wav(text, wav_file)
    except Exception as e:  # noqa: BLE001 - piper raises arbitrary runtime errors
        log.warning("piper failed: %s", e)
        return False
    try:
        return _play(wav, out_dir)
    finally:
        wav.unlink(missing_ok=True)


def speak_espeak(text: str, speed: int, out_dir: Path) -> bool:
    if not shutil.which("espeak-ng"):
        return False
    return _run_tracked(["espeak-ng", "-v", "es", "-s", str(speed), "-a", "85", "--", text], out_dir) == 0


def speak(text: str, config: Config) -> bool:
    """Speak `text`; returns True if spoken or interrupted by the user. Never raises."""
    text = text.strip()
    if not text or not config.get("tts.enabled", True):
        return False
    engine = config.get("tts.engine", "piper")
    if engine == "none":
        return False
    try:
        out_dir = runtime_dir(config)
        if engine == "piper" and speak_piper(text, config.get("tts.voice", "es_ES-sharvard-medium"), out_dir):
            return True
        return speak_espeak(text, int(config.get("tts.speed", 145)), out_dir)
    except Stopped:
        return True
    except Exception as e:  # noqa: BLE001 - speech is best-effort; callers must not crash on it
        log.warning("tts failed: %s", e)
        return False


def stop(config: Config | None = None) -> None:
    """Interrupt ongoing speech started by any screenai process of this user."""
    try:
        pid_dir = runtime_dir(config) if config else default_runtime_dir()
        pid = int((pid_dir / PID_FILE).read_text().strip())
    except (OSError, ValueError):
        return
    try:
        comm = Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return
    if comm not in {cmd[0] for cmd in PLAYERS} | {"espeak-ng"}:
        return  # stale pid file: never signal an unrelated process
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
