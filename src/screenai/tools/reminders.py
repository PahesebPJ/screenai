from __future__ import annotations

import shutil
from typing import Any

from ..config import Config
from ..providers.base import ToolSpec
from ..scheduler import Scheduler, SchedulerError, describe_when
from .base import Tool, ToolArgumentError, ToolContext, ToolOutput, require_str


def _scheduler() -> Scheduler:
    return Scheduler()


def _parse_days(args: dict[str, Any]) -> str | list[str] | None:
    days = args.get("days")
    if days in (None, "", []):
        return None
    if isinstance(days, str) or (isinstance(days, list) and all(isinstance(d, str) for d in days)):
        return days
    raise ToolArgumentError("'days' debe ser texto (p. ej. 'lun,mie' o 'laborables')")


def _build(args: dict[str, Any]):
    time = require_str(args, "time", max_len=10)
    text = require_str(args, "text", max_len=300)
    date = require_str(args, "date", max_len=10, optional=True) or None
    try:
        return _scheduler().build(time, text, date=date, days=_parse_days(args))
    except SchedulerError as e:
        raise ToolArgumentError(str(e)) from None


def _describe_set(args: dict[str, Any]) -> str:
    reminder = _build(args)
    return f"Crear recordatorio «{reminder.text}» {describe_when(reminder)}"


def _run_set(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    reminder = _build(args)
    try:
        created = _scheduler().add(reminder.time, reminder.text, date=reminder.date, days=reminder.days)
    except SchedulerError as e:
        return ToolOutput(text=str(e), is_error=True)
    return ToolOutput(text=f"Recordatorio {created.id} creado: «{created.text}» {describe_when(created)}.")


def _run_list(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    try:
        infos = _scheduler().list()
    except SchedulerError as e:
        return ToolOutput(text=str(e), is_error=True)
    if not infos:
        return ToolOutput(text="No hay recordatorios.")
    lines = []
    for info in infos:
        r = info.reminder
        nxt = info.next_run.strftime("%Y-%m-%d %H:%M") if info.next_run else "-"
        state = "" if r.enabled else " [desactivado]"
        lines.append(f"{r.id}: «{r.text}» {describe_when(r)}{state}; próximo: {nxt}")
    return ToolOutput(text="\n".join(lines))


def _existing(args: dict[str, Any]):
    reminder_id = require_str(args, "id", max_len=40)
    try:
        return _scheduler().get(reminder_id)
    except SchedulerError as e:
        raise ToolArgumentError(str(e)) from None


def _describe_cancel(args: dict[str, Any]) -> str:
    reminder = _existing(args)
    return f"Cancelar recordatorio {reminder.id} «{reminder.text}» ({describe_when(reminder)})"


def _run_cancel(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    reminder = _existing(args)
    try:
        _scheduler().remove(reminder.id)
    except SchedulerError as e:
        return ToolOutput(text=str(e), is_error=True)
    return ToolOutput(text=f"Recordatorio {reminder.id} cancelado.")


SET_SPEC = ToolSpec(
    name="set_reminder",
    description=("Crea un recordatorio que avisará al usuario (notificación y voz) a la hora indicada, solo si "
                 "el PC está encendido entonces. Usa la fecha y hora local del contexto para convertir "
                 "peticiones como 'mañana a las 8' en date='AAAA-MM-DD' y time='08:00'. Sin date ni days se "
                 "repite todos los días. No inventes recordatorios que el usuario no pidió."),
    parameters={
        "type": "object",
        "properties": {
            "time": {"type": "string", "description": "Hora local HH:MM en 24 horas, p. ej. '08:30'."},
            "text": {"type": "string", "description": "Qué recordar, en pocas palabras (máx. 300)."},
            "date": {"type": "string", "description": "Fecha AAAA-MM-DD para un aviso de una sola vez."},
            "days": {"type": "string",
                     "description": "Días de repetición: 'lun,mie,vie', 'laborables', 'fines' o 'diario'."},
        },
        "required": ["time", "text"],
    },
)

LIST_SPEC = ToolSpec(
    name="list_reminders",
    description="Lista los recordatorios del usuario con su id y próxima activación.",
    parameters={"type": "object", "properties": {}, "required": []},
)

CANCEL_SPEC = ToolSpec(
    name="cancel_reminder",
    description="Cancela un recordatorio por su id (consúltalo antes con list_reminders si no lo sabes).",
    parameters={
        "type": "object",
        "properties": {"id": {"type": "string", "description": "Id del recordatorio."}},
        "required": ["id"],
    },
)


def tools(config: Config) -> list[Tool]:
    if not shutil.which("systemctl"):
        return []
    return [
        Tool(spec=SET_SPEC, run=_run_set, describe=_describe_set, default_policy="ask"),
        Tool(spec=LIST_SPEC, run=_run_list, describe=lambda _a: "Listar tus recordatorios",
             default_policy="allow"),
        Tool(spec=CANCEL_SPEC, run=_run_cancel, describe=_describe_cancel, default_policy="ask"),
    ]
