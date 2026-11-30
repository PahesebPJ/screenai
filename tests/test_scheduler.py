from __future__ import annotations

import json
import stat
import sys
from datetime import datetime

import pytest

from screenai import scheduler
from screenai.scheduler import Reminder, Scheduler, SchedulerError

NOW = datetime(2026, 11, 29, 10, 0, 0)  # a Sunday


class Recorder:
    def __init__(self, fail_on: str | None = None, timers: list | None = None):
        self.calls: list[list[str]] = []
        self.fail_on = fail_on
        self.timers = timers

    def __call__(self, args):
        self.calls.append(list(args))
        if args[0] == "list-timers":
            return (0, json.dumps(self.timers)) if self.timers is not None else (1, "")
        if self.fail_on and args[0] == self.fail_on:
            return 1, "Failed to connect to bus"
        return 0, ""


@pytest.fixture
def systemd_dir(tmp_path, monkeypatch):
    path = tmp_path / "units"
    monkeypatch.setenv("SCREENAI_SYSTEMD_DIR", str(path))
    return path


@pytest.fixture
def runner():
    return Recorder()


@pytest.fixture
def sched(systemd_dir, runner):
    return Scheduler(runner=runner, clock=lambda: NOW)


@pytest.mark.parametrize(("value", "expected"), [
    ("lun,mie", ["mon", "wed"]),
    ("Lunes Miércoles", ["mon", "wed"]),
    ("mié, sáb", ["wed", "sat"]),
    ("mon,fri", ["mon", "fri"]),
    (["Tue", "Thursday"], ["tue", "thu"]),
    ("diario", []),
    ("daily", []),
    ("laborables", ["mon", "tue", "wed", "thu", "fri"]),
    ("weekdays", ["mon", "tue", "wed", "thu", "fri"]),
    ("fines", ["sat", "sun"]),
    ("weekends", ["sat", "sun"]),
    ("lun,vie", ["mon", "fri"]),
    ("dom,lun", ["mon", "sun"]),
    ("laborables,sab,dom", []),
    (None, []),
    ("", []),
])
def test_parse_days(value, expected):
    assert scheduler.parse_days(value) == expected


def test_parse_days_rejects_unknown():
    with pytest.raises(SchedulerError, match="día desconocido"):
        scheduler.parse_days("lun,funday")


@pytest.mark.parametrize(("raw", "expected"), [("8:05", "08:05"), ("08:00", "08:00"), ("23:59", "23:59"),
                                               ("0:00", "00:00")])
def test_parse_time_ok(raw, expected):
    assert scheduler.parse_time(raw) == expected


@pytest.mark.parametrize("raw", ["24:00", "8", "08:60", "ocho", "", "8:5", "08:00:00"])
def test_parse_time_invalid(raw):
    with pytest.raises(SchedulerError, match="hora inválida"):
        scheduler.parse_time(raw)


def test_parse_date_invalid():
    with pytest.raises(SchedulerError, match="fecha inválida"):
        scheduler.parse_date("2026-13-40")
    with pytest.raises(SchedulerError):
        scheduler.parse_date("mañana")


@pytest.mark.parametrize("text", ["", "   ", "x" * 301, "línea\nnueva", "bell\x07"])
def test_clean_text_rejects(text):
    with pytest.raises(SchedulerError):
        scheduler.clean_text(text)


@pytest.mark.parametrize("bad", ["", "UP", "a b", "../x", "a/b", "é", "x" * 41, "a.service"])
def test_validate_id_rejects(bad):
    with pytest.raises(SchedulerError, match="id inválido"):
        scheduler.validate_id(bad)


def make(**kw) -> Reminder:
    base = {"id": "abc", "time": "08:00", "text": "tomar agua"}
    return Reminder(**{**base, **kw})


def test_on_calendar_expressions():
    assert scheduler.on_calendar(make()) == "*-*-* 08:00:00"
    assert scheduler.on_calendar(make(days=["mon", "tue"])) == "Mon,Tue *-*-* 08:00:00"
    assert scheduler.on_calendar(make(date="2026-12-01", time="07:30")) == "2026-12-01 07:30:00"


def test_describe_when():
    assert scheduler.describe_when(make()) == "todos los días a las 08:00"
    assert scheduler.describe_when(make(days=["mon", "tue", "wed", "thu", "fri"])) == \
        "todos los días laborables a las 08:00"
    assert scheduler.describe_when(make(days=["sat", "sun"])) == "los fines de semana a las 08:00"
    assert scheduler.describe_when(make(days=["mon", "wed"])) == "los lun, mié a las 08:00"
    assert scheduler.describe_when(make(date="2026-12-01")) == "el 2026-12-01 a las 08:00"


def test_next_occurrence():
    assert scheduler.next_occurrence(make(), NOW) == datetime(2026, 11, 30, 8, 0)
    assert scheduler.next_occurrence(make(time="11:00"), NOW) == datetime(2026, 11, 29, 11, 0)
    assert scheduler.next_occurrence(make(days=["wed"]), NOW) == datetime(2026, 12, 2, 8, 0)
    assert scheduler.next_occurrence(make(date="2026-11-29", time="09:00"), NOW) is None
    assert scheduler.next_occurrence(make(date="2026-12-01"), NOW) == datetime(2026, 12, 1, 8, 0)


def test_add_writes_store_and_units(sched, runner, systemd_dir, tmp_path):
    r = sched.add("8:00", "tomar agua", days="laborables")
    store = tmp_path / "config" / "reminders.toml"
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    loaded = sched.load()
    assert loaded == [r]
    assert loaded[0].days == ["mon", "tue", "wed", "thu", "fri"]
    assert loaded[0].speak is True and loaded[0].enabled is True

    timer = (systemd_dir / f"screenai-reminder-{r.id}.timer").read_text()
    assert "OnCalendar=Mon,Tue,Wed,Thu,Fri *-*-* 08:00:00" in timer
    assert "Persistent=false" in timer
    assert "AccuracySec=30s" in timer
    assert f"Unit=screenai-reminder-{r.id}.service" in timer
    assert "[Install]\nWantedBy=timers.target" in timer

    service = (systemd_dir / f"screenai-reminder-{r.id}.service").read_text()
    assert "Type=oneshot" in service
    assert f"ExecStart={sys.executable} -P -m screenai.cli remind fire {r.id}" in service
    assert "tomar agua" not in service

    assert runner.calls == [["daemon-reload"], ["enable", "--now", f"screenai-reminder-{r.id}.timer"]]


def test_exec_start_is_quoted_for_systemd(sched, systemd_dir, monkeypatch):
    monkeypatch.setattr(scheduler.sys, "executable", "/opt/my env/100%/bin/python")
    r = sched.add("08:00", "x")
    service = (systemd_dir / f"screenai-reminder-{r.id}.service").read_text()
    assert 'ExecStart="/opt/my env/100%%/bin/python" -P -m screenai.cli remind fire' in service


def test_service_forwards_isolation_env(sched, systemd_dir, monkeypatch, tmp_path):
    r = sched.add("08:00", "x")
    service = (systemd_dir / f"screenai-reminder-{r.id}.service").read_text()
    assert f"Environment=SCREENAI_CONFIG_DIR={tmp_path / 'config'}" in service


def test_text_with_quotes_and_unicode_roundtrips(sched):
    text = 'Llamar a "Mamá" \\ ñandú ⏰'
    r = sched.add("08:00", text)
    assert sched.get(r.id).text == text


def test_add_one_shot_and_rejections(sched):
    r = sched.add("09:00", "cita", date="2026-11-30")
    assert r.date == "2026-11-30" and r.one_shot
    with pytest.raises(SchedulerError, match="ya pasaron"):
        sched.add("09:00", "pasado", date="2026-11-29")
    with pytest.raises(SchedulerError, match="ya pasaron"):
        sched.add("09:00", "pasado", date="2025-01-01")
    with pytest.raises(SchedulerError, match="no ambos"):
        sched.add("09:00", "x", date="2026-12-01", days="lun")
    with pytest.raises(SchedulerError, match="hora"):
        sched.add("25:00", "x")
    assert len(sched.load()) == 1


def test_add_duplicate_explicit_id(sched):
    sched.add("08:00", "a", reminder_id="agua")
    with pytest.raises(SchedulerError, match="ya existe"):
        sched.add("09:00", "b", reminder_id="agua")


def test_add_rolls_back_when_systemctl_fails(systemd_dir):
    sched = Scheduler(runner=Recorder(fail_on="enable"), clock=lambda: NOW)
    with pytest.raises(SchedulerError, match="enable"):
        sched.add("08:00", "x")
    assert sched.load() == []
    assert list(systemd_dir.glob("*")) == []


def test_remove_deletes_units_and_entry(sched, runner, systemd_dir):
    r = sched.add("08:00", "x")
    runner.calls.clear()
    sched.remove(r.id)
    assert sched.load() == []
    assert list(systemd_dir.glob("*")) == []
    assert ["disable", "--now", f"screenai-reminder-{r.id}.timer"] in runner.calls
    with pytest.raises(SchedulerError, match="no existe"):
        sched.remove(r.id)


def test_enable_disable(sched, runner, systemd_dir):
    r = sched.add("08:00", "x")
    sched.set_enabled(r.id, False)
    assert sched.get(r.id).enabled is False
    assert list(systemd_dir.glob("*")) == []
    sched.set_enabled(r.id, True)
    assert sched.get(r.id).enabled is True
    assert (systemd_dir / f"screenai-reminder-{r.id}.timer").exists()


def test_cannot_enable_expired_one_shot(systemd_dir):
    sched = Scheduler(runner=Recorder(), clock=lambda: NOW)
    r = sched.add("11:00", "x", date="2026-11-29")
    later = Scheduler(runner=Recorder(), clock=lambda: datetime(2026, 11, 30))
    later.set_enabled(r.id, False)
    with pytest.raises(SchedulerError, match="ya pasó"):
        later.set_enabled(r.id, True)


def test_sync_removes_orphans_and_regenerates(sched, runner, systemd_dir):
    keep = sched.add("08:00", "keep", reminder_id="keep")
    (systemd_dir / "screenai-reminder-ghost.timer").write_text("x")
    (systemd_dir / "screenai-reminder-ghost.service").write_text("x")
    (systemd_dir / "screenai-reminder-lonely.service").write_text("x")
    (systemd_dir / "unrelated.timer").write_text("x")
    (systemd_dir / f"screenai-reminder-{keep.id}.timer").write_text("stale")
    runner.calls.clear()
    result = sched.sync()
    assert sorted(result.removed) == ["ghost", "lonely"]
    assert result.written == ["keep"]
    assert not (systemd_dir / "screenai-reminder-ghost.timer").exists()
    assert not (systemd_dir / "screenai-reminder-lonely.service").exists()
    assert (systemd_dir / "unrelated.timer").exists()
    assert "OnCalendar=*-*-* 08:00:00" in (systemd_dir / "screenai-reminder-keep.timer").read_text()
    assert ["disable", "--now", "screenai-reminder-ghost.timer"] in runner.calls
    assert ["enable", "--now", "screenai-reminder-keep.timer"] in runner.calls


def test_sync_disables_expired_one_shots(systemd_dir):
    sched = Scheduler(runner=Recorder(), clock=lambda: NOW)
    r = sched.add("11:00", "x", date="2026-11-29")
    later = Scheduler(runner=Recorder(), clock=lambda: datetime(2026, 11, 30))
    result = later.sync()
    assert result.written == [] and result.removed == [r.id]
    assert later.get(r.id).enabled is False


def test_sync_ignores_invalid_unit_names(sched, systemd_dir):
    systemd_dir.mkdir(parents=True, exist_ok=True)
    (systemd_dir / "screenai-reminder-Bad_Name.timer").write_text("x")
    assert sched.sync().removed == []


def test_list_uses_systemd_next_trigger(systemd_dir):
    usec = int(datetime(2026, 12, 5, 8, 0).timestamp() * 1_000_000)
    rec = Recorder()
    sched = Scheduler(runner=rec, clock=lambda: NOW)
    r = sched.add("08:00", "x")
    rec.timers = [{"unit": f"screenai-reminder-{r.id}.timer", "next": usec},
                  {"unit": "other.timer", "next": 1}]
    assert sched.list()[0].next_run == datetime(2026, 12, 5, 8, 0)


def test_list_falls_back_to_computed(sched):
    r = sched.add("08:00", "x")
    sched.add("09:00", "off", reminder_id="off")
    sched.set_enabled("off", False)
    infos = {i.reminder.id: i for i in sched.list()}
    assert infos[r.id].next_run == datetime(2026, 11, 30, 8, 0)
    assert infos["off"].next_run is None


@pytest.fixture
def effects(monkeypatch):
    log: dict[str, list] = {"notify": [], "speak": [], "ipc": []}
    monkeypatch.setattr(scheduler, "notify", lambda *a, **k: log["notify"].append((a, k)))
    monkeypatch.setattr(scheduler.tts, "speak", lambda text, config: log["speak"].append(text))
    return log


@pytest.fixture
def fake_ipc(monkeypatch):
    import types

    calls: list = []
    module = types.ModuleType("screenai.daemon.ipc")
    module.send = lambda message, timeout=5: calls.append((message, timeout))
    daemon = types.ModuleType("screenai.daemon")
    daemon.ipc = module
    monkeypatch.setitem(sys.modules, "screenai.daemon", daemon)
    monkeypatch.setitem(sys.modules, "screenai.daemon.ipc", module)
    return calls


def test_fire_recurring(sched, runner, effects, fake_ipc, make_config):
    r = sched.add("08:00", "tomar agua", days="lun")
    runner.calls.clear()
    sched.fire(r.id, make_config())
    assert effects["notify"] == [(("⏰ Recordatorio", "tomar agua"),
                                  {"urgency": "critical", "timeout_ms": 0})]
    assert effects["speak"] == ["Recordatorio: tomar agua"]
    assert fake_ipc == [({"cmd": "reminder", "text": "tomar agua"}, 2)]
    assert sched.get(r.id).enabled is True
    assert runner.calls == []


def test_fire_one_shot_disables_itself(sched, runner, effects, fake_ipc, make_config):
    r = sched.add("11:00", "cita", date="2026-11-29")
    runner.calls.clear()
    sched.fire(r.id, make_config())
    assert sched.get(r.id).enabled is False
    assert ["disable", "--now", f"screenai-reminder-{r.id}.timer"] in runner.calls


def test_fire_no_speak(sched, effects, fake_ipc, make_config):
    r = sched.add("08:00", "silencio", speak=False)
    sched.fire(r.id, make_config())
    assert effects["speak"] == []
    assert len(effects["notify"]) == 1


def test_fire_survives_ipc_errors_and_missing_daemon_module(sched, effects, make_config, monkeypatch):
    r = sched.add("08:00", "x")
    monkeypatch.setitem(sys.modules, "screenai.daemon", None)
    sched.fire(r.id, make_config())
    assert len(effects["notify"]) == 1

    import types

    def boom(message, timeout=5):
        raise OSError("socket gone")

    module = types.ModuleType("screenai.daemon.ipc")
    module.send = boom
    daemon = types.ModuleType("screenai.daemon")
    daemon.ipc = module
    monkeypatch.setitem(sys.modules, "screenai.daemon", daemon)
    monkeypatch.setitem(sys.modules, "screenai.daemon.ipc", module)
    sched.fire(r.id, make_config())
    assert len(effects["notify"]) == 2


def test_fire_unknown_id(sched, effects, make_config):
    with pytest.raises(SchedulerError, match="no existe"):
        sched.fire("nope", make_config())


def test_load_skips_invalid_entries(sched, tmp_path):
    store = tmp_path / "config" / "reminders.toml"
    store.parent.mkdir(parents=True)
    store.write_text('[[reminder]]\nid = "ok"\ntime = "08:00"\ntext = "a"\n\n'
                     '[[reminder]]\nid = "BAD ID"\ntime = "08:00"\ntext = "b"\n')
    assert [r.id for r in sched.load()] == ["ok"]
    store.write_text("not = [valid")
    with pytest.raises(SchedulerError, match="inválido"):
        sched.load()


def test_cli_add_list_rm(systemd_dir, monkeypatch, capsys):
    from screenai import cli

    rec = Recorder()
    monkeypatch.setattr(scheduler, "systemctl_runner", rec)
    assert cli.main(["remind", "add", "08:30", "tomar", "agua", "--days", "lun,mie", "--no-speak"]) == 0
    out = capsys.readouterr().out
    assert "«tomar agua»" in out and "los lun, mié a las 08:30" in out
    assert cli.main(["remind", "list"]) == 0
    assert "(sin voz)" in capsys.readouterr().out
    reminder_id = Scheduler().load()[0].id
    assert cli.main(["remind", "rm", reminder_id]) == 0
    assert cli.main(["remind", "rm", reminder_id]) == 1
    assert "no existe" in capsys.readouterr().err
    assert cli.main(["remind", "add", "99:99", "x"]) == 1
