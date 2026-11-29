"""Text-to-speech: piper (local neural voice) with espeak-ng fallback."""
from __future__ import annotations

import logging
import shutil
import subprocess
import wave
from pathlib import Path

from .config import Config

log = logging.getLogger(__name__)

PLAYERS = (
    ["pw-play"],
    ["aplay", "-q"],
    ["paplay"],
    ["mpv", "--no-video", "--really-quiet"],
)


def _play(wav: Path) -> bool:
    for cmd in PLAYERS:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run([*cmd, str(wav)], check=True, capture_output=True, timeout=300)
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            continue
    log.warning("no audio player found (pw-play/aplay/paplay/mpv)")
    return False


def speak_piper(text: str, voice: str, out_dir: Path) -> bool:
    model = Path.home() / ".local/share/piper/voices" / f"{voice}.onnx"
    if not model.exists():
        log.warning("piper voice not found: %s", model)
        return False
    wav = out_dir / "response.wav"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        from piper.voice import PiperVoice  # type: ignore
    except ImportError:
        if not shutil.which("piper"):
            return False
        proc = subprocess.run(["piper", "--model", str(model), "--output_file", str(wav)],
                              input=text.encode(), capture_output=True, timeout=120, check=False)
        return proc.returncode == 0 and _play(wav)
    try:
        piper_voice = PiperVoice.load(str(model))
        with wave.open(str(wav), "w") as wav_file:
            piper_voice.synthesize_wav(text, wav_file)
    except Exception as e:  # noqa: BLE001 - piper raises arbitrary runtime errors
        log.warning("piper failed: %s", e)
        return False
    return _play(wav)


def speak_espeak(text: str, speed: int) -> bool:
    if not shutil.which("espeak-ng"):
        return False
    try:
        subprocess.run(["espeak-ng", "-v", "es", "-s", str(speed), "-a", "85", "--", text],
                       check=True, timeout=300, capture_output=True)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def speak(text: str, config: Config) -> bool:
    text = text.strip()
    if not text or not config.get("tts.enabled", True):
        return False
    engine = config.get("tts.engine", "piper")
    if engine == "none":
        return False
    speed = int(config.get("tts.speed", 145))
    out_dir = Path(config.get("capture.dir", "/tmp/screenai"))
    if engine == "piper" and speak_piper(text, config.get("tts.voice", "es_ES-sharvard-medium"), out_dir):
        return True
    return speak_espeak(text, speed)


def stop() -> None:
    """Interrupt any ongoing speech (used by toggle off / panel stop button)."""
    for pattern in ("pw-play .*response.wav", "aplay -q .*response.wav", "espeak-ng -v es"):
        subprocess.run(["pkill", "-f", pattern], check=False, capture_output=True)
