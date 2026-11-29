"""Reminders backed by systemd user timers.

`config_dir()/reminders.toml` is the source of truth; unit files are derived from it by `sync()`. Timers use
`Persistent=false`, so a reminder only fires if the machine is on at that moment. All systemctl calls go
through an injectable runner so tests never touch the real user manager.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tomllib
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import tts
from .config import Config, config_dir
from .errors import ScreenAIError
from .notify import notify

log = logging.getLogger(__name__)

UNIT_PREFIX = "screenai-reminder-"
MAX_TEXT = 300
MAX_ID = 40
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_ES = {"mon": "lun", "tue": "mar", "wed": "mié", "thu": "jue", "fri": "vie", "sat": "sáb", "sun": "dom"}
_DAY_ALIASES = {
    "mon": "mon", "monday": "mon", "lun": "mon", "lunes": "mon",
    "tue": "tue", "tues": "tue", "tuesday": "tue", "mar": "tue", "martes": "tue",
    "wed": "wed", "wednesday": "wed", "mie": "wed", "miercoles": "wed",
    "thu": "thu", "thur": "thu", "thurs": "thu", "thursday": "thu", "jue": "thu", "jueves": "thu",
    "fri": "fri", "friday": "fri", "vie": "fri", "viernes": "fri",
    "sat": "sat", "saturday": "sat", "sab": "sat", "sabado": "sat",
    "sun": "sun", "sunday": "sun", "dom": "sun", "domingo": "sun",
}
_DAY_GROUPS = {
    "diario": WEEKDAYS, "daily": WEEKDAYS, "todos": WEEKDAYS, "todoslosdias": WEEKDAYS,
    "laborables": WEEKDAYS[:5], "weekdays": WEEKDAYS[:5],
    "fines": WEEKDAYS[5:], "finesdesemana": WEEKDAYS[5:], "weekends": WEEKDAYS[5:],
}
_ID_RE = re.compile(r"^[a-z0-9-]+$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_SAFE_EXEC_ARG = re.compile(r"^[A-Za-z0-9_./:=+@-]+$")

Runner = Callable[[list[str]], tuple[int, str]]


class SchedulerError(ScreenAIError, ValueError):
    """Invalid reminder data or a systemd failure; message is user-safe (Spanish)."""


@dataclass
class Reminder:
    id: str
    time: str
    text: str
    date: str | None = None
    days: list[str] = field(default_factory=list)
    speak: bool = True
    enabled: bool = True
    created: str = ""

    @property
    def one_shot(self) -> bool:
        return self.date is not None

    @property
    def unit(self) -> str:
        return f"{UNIT_PREFIX}{self.id}"


@dataclass
class ReminderInfo:
    reminder: Reminder
    next_run: datetime | None


@dataclass
class SyncResult:
    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


# ── validation ───────────────────────────────────────────────────────────────
def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def parse_time(value: str) -> str:
    match = _TIME_RE.match(str(value).strip())
    if not match:
        raise SchedulerError(f"hora inválida '{value}' (usa HH:MM en 24 horas)")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def parse_date(value: str) -> str:
    try:
        return Date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise SchedulerError(f"fecha inválida '{value}' (usa AAAA-MM-DD)") from None


def parse_days(value: str | list[str] | None) -> list[str]:
    """Normalize day names/shortcuts to an ordered list of mon..sun; every day yields []. """
    if value is None:
        return []
    items = re.split(r"[,\s]+", value) if isinstance(value, str) else [str(v) for v in value]
    days: set[str] = set()
    for raw in items:
        token = _fold(raw).replace("-", "").replace("_", "")
        if not token:
            continue
        if token in _DAY_GROUPS:
            days.update(_DAY_GROUPS[token])
        elif token in _DAY_ALIASES:
            days.add(_DAY_ALIASES[token])
        else:
            raise SchedulerError(f"día desconocido '{raw}' (usa lun, mar, mie, jue, vie, sab, dom, "
                                 "diario, laborables o fines)")
    return [] if len(days) == len(WEEKDAYS) else [d for d in WEEKDAYS if d in days]


def clean_text(value: str) -> str:
    text = str(value).strip()
    if not text:
        raise SchedulerError("el texto del recordatorio está vacío")
    if len(text) > MAX_TEXT:
        raise SchedulerError(f"el texto es demasiado largo (máx. {MAX_TEXT} caracteres)")
    if any(unicodedata.category(c) == "Cc" for c in text):
        raise SchedulerError("el texto contiene caracteres de control")
    return text


def validate_id(value: str) -> str:
    if not value or len(value) > MAX_ID or not _ID_RE.match(value):
        raise SchedulerError(f"id inválido '{value}' (solo a-z, 0-9 y guiones)")
    return value


def on_calendar(reminder: Reminder) -> str:
    hh_mm = f"{reminder.time}:00"
    if reminder.date:
        return f"{reminder.date} {hh_mm}"
    prefix = ",".join(d.capitalize() for d in reminder.days) + " " if reminder.days else ""
    return f"{prefix}*-*-* {hh_mm}"


def describe_when(reminder: Reminder) -> str:
    if reminder.date:
        return f"el {reminder.date} a las {reminder.time}"
    days = reminder.days
    if not days:
        label = "todos los días"
    elif days == list(WEEKDAYS[:5]):
        label = "todos los días laborables"
    elif days == list(WEEKDAYS[5:]):
        label = "los fines de semana"
    else:
        label = "los " + ", ".join(WEEKDAY_ES[d] for d in days)
    return f"{label} a las {reminder.time}"


def next_occurrence(reminder: Reminder, now: datetime) -> datetime | None:
    hour, minute = (int(p) for p in reminder.time.split(":"))
    if reminder.date:
        target = datetime.combine(Date.fromisoformat(reminder.date), datetime.min.time()).replace(
            hour=hour, minute=minute)
        return target if target > now else None
    allowed = set(reminder.days) or set(WEEKDAYS)
    for offset in range(8):
        day = (now + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if day > now and WEEKDAYS[day.weekday()] in allowed:
            return day
    return None


# ── store ────────────────────────────────────────────────────────────────────
def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _dumps(reminders: list[Reminder]) -> str:
    lines = ["# ScreenAI — recordatorios (fuente de verdad; `screenai remind sync` regenera los timers)", ""]
    for r in reminders:
        lines += ["[[reminder]]", f"id = {_toml_str(r.id)}", f"time = {_toml_str(r.time)}"]
        if r.date:
            lines.append(f"date = {_toml_str(r.date)}")
        if r.days:
            lines.append("days = [" + ", ".join(_toml_str(d) for d in r.days) + "]")
        lines += [f"text = {_toml_str(r.text)}", f"speak = {str(r.speak).lower()}",
                  f"enabled = {str(r.enabled).lower()}", f"created = {_toml_str(r.created)}", ""]
    return "\n".join(lines)


def _from_raw(raw: dict[str, Any]) -> Reminder:
    date = raw.get("date")
    return Reminder(
        id=validate_id(str(raw.get("id", ""))),
        time=parse_time(raw.get("time", "")),
        text=clean_text(raw.get("text", "")),
        date=parse_date(date) if date else None,
        days=parse_days(raw.get("days")),
        speak=bool(raw.get("speak", True)),
        enabled=bool(raw.get("enabled", True)),
        created=str(raw.get("created", "")),
    )


def default_systemd_dir() -> Path:
    override = os.environ.get("SCREENAI_SYSTEMD_DIR")
    return Path(override) if override else Path.home() / ".config/systemd/user"


def _quote_exec(arg: str) -> str:
    if _SAFE_EXEC_ARG.match(arg):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def systemctl_runner(args: list[str]) -> tuple[int, str]:
    exe = shutil.which("systemctl")
    if not exe:
        return 127, "systemctl no está instalado"
    try:
        proc = subprocess.run([exe, "--user", *args], capture_output=True, text=True, timeout=15, check=False)
    except (subprocess.TimeoutExpired, OSError) as e:
        return 1, type(e).__name__
    return proc.returncode, proc.stdout if proc.returncode == 0 else (proc.stderr or proc.stdout)


class Scheduler:
    def __init__(self, *, store: Path | None = None, systemd_dir: Path | None = None,
                 runner: Runner | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self.store = store or config_dir() / "reminders.toml"
        self.systemd_dir = systemd_dir or default_systemd_dir()
        self.runner = runner or systemctl_runner
        self.clock = clock or datetime.now

    # persistence
    def load(self) -> list[Reminder]:
        if not self.store.exists():
            return []
        try:
            with open(self.store, "rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise SchedulerError(f"reminders.toml inválido ({self.store}): {e}") from e
        items: list[Reminder] = []
        for raw in data.get("reminder", []):
            try:
                items.append(_from_raw(raw))
            except SchedulerError as e:
                log.warning("skipping invalid reminder %r: %s", raw.get("id"), e)
        return items

    def _save(self, reminders: list[Reminder]) -> None:
        self.store.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store.with_suffix(".toml.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_dumps(reminders))
        os.replace(tmp, self.store)
        os.chmod(self.store, 0o600)

    def get(self, reminder_id: str) -> Reminder:
        for r in self.load():
            if r.id == reminder_id:
                return r
        raise SchedulerError(f"no existe el recordatorio '{reminder_id}'")

    # unit files
    def _unit_paths(self, reminder_id: str) -> tuple[Path, Path]:
        name = f"{UNIT_PREFIX}{validate_id(reminder_id)}"
        return self.systemd_dir / f"{name}.service", self.systemd_dir / f"{name}.timer"

    def service_text(self, reminder: Reminder) -> str:
        exec_line = " ".join(_quote_exec(a) for a in (sys.executable, "-P", "-m", "screenai.cli", "remind", "fire",
                                                      reminder.id))
        env = [f"Environment={_quote_exec(f'{k}={os.environ[k]}')}" for k in ("SCREENAI_CONFIG_DIR",
               "SCREENAI_DATA_DIR") if os.environ.get(k)]
        return "\n".join(["[Unit]", f"Description=ScreenAI reminder {reminder.id}", "",
                          "[Service]", "Type=oneshot", *env, f"ExecStart={exec_line}", ""])

    def timer_text(self, reminder: Reminder) -> str:
        return "\n".join(["[Unit]", f"Description=ScreenAI reminder {reminder.id} timer", "",
                          "[Timer]", f"OnCalendar={on_calendar(reminder)}", "Persistent=false",
                          "AccuracySec=30s", f"Unit={reminder.unit}.service", "",
                          "[Install]", "WantedBy=timers.target", ""])

    def _write_units(self, reminder: Reminder) -> None:
        service, timer = self._unit_paths(reminder.id)
        self.systemd_dir.mkdir(parents=True, exist_ok=True)
        service.write_text(self.service_text(reminder), encoding="utf-8")
        timer.write_text(self.timer_text(reminder), encoding="utf-8")

    def _remove_units(self, reminder_id: str) -> bool:
        removed = False
        for path in self._unit_paths(reminder_id):
            if path.exists():
                path.unlink()
                removed = True
        return removed

    def _systemctl(self, *args: str, check: bool = True) -> None:
        code, output = self.runner(list(args))
        if code != 0 and check:
            detail = " ".join(output.split())[:200]
            raise SchedulerError(f"systemctl --user {' '.join(args[:2])} falló: {detail or code}")

    def _activate(self, reminder: Reminder) -> None:
        self._write_units(reminder)
        self._systemctl("daemon-reload")
        self._systemctl("enable", "--now", f"{reminder.unit}.timer")

    def _deactivate(self, reminder_id: str, *, remove_files: bool = True) -> None:
        timer = f"{UNIT_PREFIX}{validate_id(reminder_id)}.timer"
        self._systemctl("disable", "--now", timer, check=False)
        if remove_files and self._remove_units(reminder_id):
            self._systemctl("daemon-reload", check=False)

    # operations
    def add(self, time: str, text: str, *, date: str | None = None, days: str | list[str] | None = None,
            speak: bool = True, reminder_id: str | None = None) -> Reminder:
        reminder = self.build(time, text, date=date, days=days, speak=speak, reminder_id=reminder_id)
        reminders = self.load()
        taken = {r.id for r in reminders}
        if reminder_id and reminder_id in taken:
            raise SchedulerError(f"ya existe el recordatorio '{reminder_id}'")
        while reminder.id in taken:
            reminder.id = secrets.token_hex(3)
        self._save([*reminders, reminder])
        try:
            self._activate(reminder)
        except SchedulerError:
            self._save(reminders)
            self._deactivate(reminder.id)
            raise
        return reminder

    def build(self, time: str, text: str, *, date: str | None = None, days: str | list[str] | None = None,
              speak: bool = True, reminder_id: str | None = None) -> Reminder:
        """Validate and normalize a new reminder without persisting it."""
        parsed_days = parse_days(days)
        if date and parsed_days:
            raise SchedulerError("usa una fecha o días de la semana, no ambos")
        reminder = Reminder(
            id=validate_id(reminder_id) if reminder_id else secrets.token_hex(3),
            time=parse_time(time), text=clean_text(text),
            date=parse_date(date) if date else None, days=parsed_days, speak=bool(speak),
            created=self.clock().replace(microsecond=0).isoformat())
        if reminder.date and next_occurrence(reminder, self.clock()) is None:
            raise SchedulerError(f"la fecha y hora {reminder.date} {reminder.time} ya pasaron")
        return reminder

    def remove(self, reminder_id: str) -> Reminder:
        reminders = self.load()
        target = next((r for r in reminders if r.id == reminder_id), None)
        if target is None:
            raise SchedulerError(f"no existe el recordatorio '{reminder_id}'")
        self._save([r for r in reminders if r.id != reminder_id])
        self._deactivate(reminder_id)
        return target

    def set_enabled(self, reminder_id: str, enabled: bool) -> Reminder:
        reminders = self.load()
        target = next((r for r in reminders if r.id == reminder_id), None)
        if target is None:
            raise SchedulerError(f"no existe el recordatorio '{reminder_id}'")
        if enabled and target.date and next_occurrence(target, self.clock()) is None:
            raise SchedulerError("ese recordatorio de una sola vez ya pasó")
        target.enabled = enabled
        self._save(reminders)
        if enabled:
            self._activate(target)
        else:
            self._deactivate(reminder_id)
        return target

    def list(self) -> list[ReminderInfo]:
        now = self.clock()
        scheduled = self._timer_schedule()
        infos = []
        for r in self.load():
            nxt = None
            if r.enabled:
                nxt = scheduled.get(f"{r.unit}.timer") or next_occurrence(r, now)
            infos.append(ReminderInfo(r, nxt))
        return infos

    def _timer_schedule(self) -> dict[str, datetime]:
        code, output = self.runner(["list-timers", "--all", "--output=json"])
        if code != 0:
            return {}
        try:
            rows = json.loads(output)
        except ValueError:
            return {}
        result: dict[str, datetime] = {}
        for row in rows if isinstance(rows, list) else []:
            unit, usec = row.get("unit"), row.get("next")
            if isinstance(unit, str) and unit.startswith(UNIT_PREFIX) and isinstance(usec, int) and usec > 0:
                result[unit] = datetime.fromtimestamp(usec / 1_000_000)
        return result

    def sync(self) -> SyncResult:
        result = SyncResult()
        reminders = self.load()
        now = self.clock()
        changed = False
        for r in reminders:
            if r.enabled and r.date and next_occurrence(r, now) is None:
                r.enabled, changed = False, True
        if changed:
            self._save(reminders)
        wanted = {r.id for r in reminders if r.enabled}
        for path in sorted(self.systemd_dir.glob(f"{UNIT_PREFIX}*.timer")) if self.systemd_dir.exists() else []:
            reminder_id = path.name[len(UNIT_PREFIX):-len(".timer")]
            if reminder_id not in wanted and _ID_RE.match(reminder_id):
                self._deactivate(reminder_id)
                result.removed.append(reminder_id)
        for path in sorted(self.systemd_dir.glob(f"{UNIT_PREFIX}*.service")) if self.systemd_dir.exists() else []:
            reminder_id = path.name[len(UNIT_PREFIX):-len(".service")]
            if reminder_id not in wanted and _ID_RE.match(reminder_id):
                self._remove_units(reminder_id)
                if reminder_id not in result.removed:
                    result.removed.append(reminder_id)
        for r in reminders:
            if r.id in wanted:
                self._write_units(r)
                result.written.append(r.id)
        self._systemctl("daemon-reload", check=False)
        for reminder_id in result.written:
            timer = f"{UNIT_PREFIX}{reminder_id}.timer"
            self._systemctl("enable", "--now", timer)
            self._systemctl("restart", timer, check=False)
        return result

    def fire(self, reminder_id: str, config: Config) -> Reminder:
        reminder = self.get(reminder_id)
        notify("⏰ Recordatorio", reminder.text, urgency="critical", timeout_ms=0)
        if reminder.speak:
            tts.speak(f"Recordatorio: {reminder.text}", config)
        self._push_to_panel(reminder.text)
        if reminder.one_shot:
            reminders = self.load()
            for r in reminders:
                if r.id == reminder_id:
                    r.enabled = False
            self._save(reminders)
            self._deactivate(reminder_id, remove_files=False)
        return reminder

    @staticmethod
    def _push_to_panel(text: str) -> None:
        try:
            from .daemon import ipc
            ipc.send({"cmd": "reminder", "text": text}, timeout=2)
        except ImportError:
            return
        except Exception as e:  # noqa: BLE001 - the panel push is best-effort
            log.debug("panel push failed: %s", e)


# ── CLI ──────────────────────────────────────────────────────────────────────
def _fmt_info(info: ReminderInfo) -> str:
    r = info.reminder
    state = "activo" if r.enabled else "desactivado"
    nxt = info.next_run.strftime("%Y-%m-%d %H:%M") if info.next_run else "-"
    voice = "" if r.speak else " (sin voz)"
    return f"{r.id}  [{state}]  {describe_when(r)}  «{r.text}»{voice}  próximo: {nxt}"


def _guarded(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return fn(args)
        except SchedulerError as e:
            print(f"screenai: {e}", file=sys.stderr)
            return 1
    return wrapper


@_guarded
def _cmd_add(args: argparse.Namespace) -> int:
    reminder = Scheduler().add(args.time, " ".join(args.text), date=args.date, days=args.days,
                               speak=not args.no_speak)
    print(f"Recordatorio {reminder.id}: «{reminder.text}» {describe_when(reminder)}")
    return 0


@_guarded
def _cmd_list(args: argparse.Namespace) -> int:
    infos = Scheduler().list()
    if not infos:
        print("No hay recordatorios.")
    for info in infos:
        print(_fmt_info(info))
    return 0


@_guarded
def _cmd_rm(args: argparse.Namespace) -> int:
    Scheduler().remove(args.id)
    print(f"Recordatorio {args.id} eliminado.")
    return 0


@_guarded
def _cmd_enable(args: argparse.Namespace) -> int:
    Scheduler().set_enabled(args.id, True)
    print(f"Recordatorio {args.id} activado.")
    return 0


@_guarded
def _cmd_disable(args: argparse.Namespace) -> int:
    Scheduler().set_enabled(args.id, False)
    print(f"Recordatorio {args.id} desactivado.")
    return 0


@_guarded
def _cmd_fire(args: argparse.Namespace) -> int:
    from . import config as cfgmod

    Scheduler().fire(args.id, cfgmod.load(getattr(args, "config", None)))
    return 0


@_guarded
def _cmd_sync(args: argparse.Namespace) -> int:
    result = Scheduler().sync()
    print(f"Sincronizado: {len(result.written)} activos, {len(result.removed)} huérfanos eliminados.")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    remind = subparsers.add_parser("remind", help="recordatorios (timers de systemd --user)")
    sub = remind.add_subparsers(dest="remind_cmd", required=True)
    a = sub.add_parser("add", help="crear un recordatorio")
    a.add_argument("time", help="hora HH:MM (24 h)")
    a.add_argument("text", nargs="+", help="texto del recordatorio")
    when = a.add_mutually_exclusive_group()
    when.add_argument("--days", help="p. ej. lun,mie o diario|laborables|fines")
    when.add_argument("--date", help="fecha AAAA-MM-DD (una sola vez)")
    a.add_argument("--no-speak", action="store_true", help="no leerlo en voz alta")
    a.set_defaults(func=_cmd_add)
    sub.add_parser("list", help="listar recordatorios").set_defaults(func=_cmd_list)
    for name, func, helptext in (("rm", _cmd_rm, "eliminar"), ("enable", _cmd_enable, "activar"),
                                 ("disable", _cmd_disable, "desactivar"),
                                 ("fire", _cmd_fire, "disparar ahora (lo usa el timer)")):
        p = sub.add_parser(name, help=f"{helptext} un recordatorio")
        p.add_argument("id")
        p.set_defaults(func=func)
    sub.add_parser("sync", help="regenerar timers desde reminders.toml").set_defaults(func=_cmd_sync)
