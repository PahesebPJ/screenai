from __future__ import annotations

from datetime import datetime

import pytest

from screenai import scheduler
from screenai.tools import reminders
from screenai.tools.base import ToolArgumentError, ToolContext

NOW = datetime(2026, 11, 29, 10, 0, 0)


class Recorder:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, args):
        self.calls.append(list(args))
        return (1, "") if args[0] == "list-timers" else (0, "")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENAI_SYSTEMD_DIR", str(tmp_path / "units"))
    rec = Recorder()
    monkeypatch.setattr(reminders, "_scheduler", lambda: scheduler.Scheduler(runner=rec, clock=lambda: NOW))
    monkeypatch.setattr(reminders.shutil, "which", lambda name: "/usr/bin/systemctl")
    return rec


@pytest.fixture
def toolset(env, make_config):
    config = make_config()
    return {t.name: t for t in reminders.tools(config)}, ToolContext(config=config)


def test_tools_and_policies(toolset):
    tools, _ = toolset
    assert set(tools) == {"set_reminder", "list_reminders", "cancel_reminder"}
    assert tools["set_reminder"].default_policy == "ask"
    assert tools["list_reminders"].default_policy == "allow"
    assert tools["cancel_reminder"].default_policy == "ask"
    assert "mañana a las 8" in tools["set_reminder"].spec.description


def test_unavailable_without_systemctl(make_config, monkeypatch):
    monkeypatch.setattr(reminders.shutil, "which", lambda name: None)
    assert reminders.tools(make_config()) == []


def test_describe_set(toolset):
    tools, _ = toolset
    describe = tools["set_reminder"].describe
    assert describe({"time": "08:00", "text": "tomar agua", "days": "laborables"}) == \
        "Crear recordatorio «tomar agua» todos los días laborables a las 08:00"
    assert describe({"time": "8:00", "text": "cita", "date": "2026-11-30"}) == \
        "Crear recordatorio «cita» el 2026-11-30 a las 08:00"
    assert describe({"time": "07:15", "text": "estirar"}) == \
        "Crear recordatorio «estirar» todos los días a las 07:15"


@pytest.mark.parametrize("args", [
    {"text": "x"},
    {"time": "08:00"},
    {"time": "25:00", "text": "x"},
    {"time": "08:00", "text": "x", "date": "ayer"},
    {"time": "08:00", "text": "x", "date": "2026-11-28"},
    {"time": "08:00", "text": "x", "days": "funday"},
    {"time": "08:00", "text": "x", "days": 5},
    {"time": "08:00", "text": "x", "date": "2026-12-01", "days": "lun"},
    {"time": "08:00", "text": "x" * 301},
    {"time": "08:00", "text": "a\nb"},
])
def test_describe_set_rejects_invalid(toolset, args):
    tools, _ = toolset
    with pytest.raises(ToolArgumentError):
        tools["set_reminder"].describe(args)


def test_set_list_cancel_flow(toolset, env):
    tools, ctx = toolset
    out = tools["set_reminder"].run({"time": "08:00", "text": "tomar agua", "days": ["lun", "mie"]}, ctx)
    assert not out.is_error
    assert "los lun, mié a las 08:00" in out.text
    created = scheduler.Scheduler(runner=env, clock=lambda: NOW).load()
    assert len(created) == 1 and created[0].days == ["mon", "wed"]
    assert ["enable", "--now", f"screenai-reminder-{created[0].id}.timer"] in env.calls

    listing = tools["list_reminders"].run({}, ctx)
    assert created[0].id in listing.text
    assert "«tomar agua»" in listing.text
    assert "próximo: 2026-11-30 08:00" in listing.text

    assert tools["cancel_reminder"].describe({"id": created[0].id}) == \
        f"Cancelar recordatorio {created[0].id} «tomar agua» (los lun, mié a las 08:00)"
    assert not tools["cancel_reminder"].run({"id": created[0].id}, ctx).is_error
    assert tools["list_reminders"].run({}, ctx).text == "No hay recordatorios."


def test_cancel_unknown_id(toolset):
    tools, _ = toolset
    with pytest.raises(ToolArgumentError, match="no existe"):
        tools["cancel_reminder"].describe({"id": "nope"})
    with pytest.raises(ToolArgumentError):
        tools["cancel_reminder"].describe({})


def test_set_reports_systemctl_failure(toolset, monkeypatch):
    tools, ctx = toolset

    def failing(args):
        return (1, "bus down") if args[0] == "enable" else (0, "")

    monkeypatch.setattr(reminders, "_scheduler",
                        lambda: scheduler.Scheduler(runner=failing, clock=lambda: NOW))
    out = tools["set_reminder"].run({"time": "08:00", "text": "x"}, ctx)
    assert out.is_error and "bus down" in out.text
    assert tools["list_reminders"].run({}, ctx).text == "No hay recordatorios."
