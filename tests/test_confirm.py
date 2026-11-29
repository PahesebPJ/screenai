import subprocess

import pytest

from screenai import confirm
from screenai.confirm import (
    ChainConfirmer,
    NotifyConfirmer,
    PanelConfirmer,
    TerminalConfirmer,
    ZenityConfirmer,
    default_confirmer,
)

CAPS_WITH_ACTIONS = "(['body', 'body-markup', 'actions', 'icon-static'],)\n"
CAPS_WITHOUT_ACTIONS = "(['body', 'icon-static'],)\n"


def done(stdout="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


class FakeRunner:
    """Routes by program name; values are CompletedProcess, an exception instance, or a callable."""

    def __init__(self, **by_program):
        self.by_program = by_program
        self.calls: list[tuple[list[str], float]] = []

    def __call__(self, cmd, *, timeout):
        self.calls.append((list(cmd), timeout))
        result = self.by_program[cmd[0]]
        if isinstance(result, BaseException):
            raise result
        return result(cmd) if callable(result) else result

    def cmd(self, program):
        return next(c for c, _t in self.calls if c[0] == program)


class Spy:
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def ask(self, title, detail):
        self.calls += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


# ── panel ────────────────────────────────────────────────────────────────────
def test_panel_passes_title_detail_timeout():
    seen = []

    def request(title, detail, timeout=60):
        seen.append((title, detail, timeout))
        return True

    assert PanelConfirmer(request, timeout=12).ask("t", "d") is True
    assert seen == [("t", "d", 12)]


@pytest.mark.parametrize(("answer", "expected"), [(True, True), (False, False), (None, None), ("yes", False)])
def test_panel_answers(answer, expected):
    assert PanelConfirmer(lambda *_a, **_k: answer).ask("t", "d") is expected


def test_panel_exception_is_unavailable():
    def request(*_a, **_k):
        raise ConnectionRefusedError

    panel = PanelConfirmer(request)
    assert panel.ask("t", "d") is None and panel.confirm("t", "d") is False


def test_panel_missing_ipc_module_is_unavailable(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "screenai.daemon.ipc", None)
    assert PanelConfirmer().ask("t", "d") is None


# ── notify ───────────────────────────────────────────────────────────────────
def test_notify_requires_actions_capability():
    runner = FakeRunner(gdbus=done(CAPS_WITHOUT_ACTIONS), **{"notify-send": done("allow\n")})
    n = NotifyConfirmer(runner)
    assert n.ask("t", "d") is None
    assert n.ask("t", "d") is None
    assert [c[0] for c, _ in runner.calls] == ["gdbus"]


def test_notify_capability_failure_is_unavailable():
    for result in (FileNotFoundError(), subprocess.TimeoutExpired("gdbus", 3), done("", 1)):
        runner = FakeRunner(gdbus=result, **{"notify-send": done("allow\n")})
        assert NotifyConfirmer(runner).ask("t", "d") is None


def test_notify_allow_and_command_shape():
    runner = FakeRunner(gdbus=done(CAPS_WITH_ACTIONS), **{"notify-send": done("allow\n")})
    n = NotifyConfirmer(runner)
    assert n.ask("Title", "Abrir <b>x</b> & más") is True
    cmd = runner.cmd("notify-send")
    assert cmd[cmd.index("--") + 1:] == ["Title", "Abrir &lt;b&gt;x&lt;/b&gt; &amp; más"]
    assert {"--wait", "-A", "allow=Permitir", "deny=Cancelar", "critical"} <= set(cmd)
    assert runner.calls[-1][1] == confirm.NOTIFY_WAIT_S
    assert runner.calls[0][0][0] == "gdbus" and runner.calls[0][0][-1].endswith("GetCapabilities")
    n.ask("t", "d")
    assert [c[0] for c, _ in runner.calls].count("gdbus") == 1


def test_notify_truncates_long_detail():
    runner = FakeRunner(gdbus=done(CAPS_WITH_ACTIONS), **{"notify-send": done("deny\n")})
    NotifyConfirmer(runner).ask("t", "x" * 5000)
    body = runner.cmd("notify-send")[-1]
    assert len(body) <= confirm.MAX_DETAIL


@pytest.mark.parametrize("result", [
    done("deny\n"), done(""), done("allow-ish\n"), done("allow\n", 1), done("2\n"),
    subprocess.TimeoutExpired("notify-send", 35), OSError("boom"),
])
def test_notify_fails_closed(result):
    runner = FakeRunner(gdbus=done(CAPS_WITH_ACTIONS), **{"notify-send": result})
    assert NotifyConfirmer(runner).ask("t", "d") is False


def test_notify_send_missing_is_unavailable():
    runner = FakeRunner(gdbus=done(CAPS_WITH_ACTIONS), **{"notify-send": FileNotFoundError()})
    assert NotifyConfirmer(runner).ask("t", "d") is None


# ── zenity ───────────────────────────────────────────────────────────────────
def test_zenity_command_and_exit_codes():
    env = {"WAYLAND_DISPLAY": "wayland-1"}
    runner = FakeRunner(zenity=done("", 0))
    assert ZenityConfirmer(runner, env).ask("T", "texto & <b>") is True
    cmd = runner.cmd("zenity")
    assert cmd[:2] == ["zenity", "--question"]
    assert "--title=T" in cmd and "--text=texto & <b>" in cmd and "--no-markup" in cmd
    assert "--ok-label=Permitir" in cmd and "--cancel-label=Cancelar" in cmd and "--timeout=30" in cmd
    for rc in (1, 5, 255):
        assert ZenityConfirmer(FakeRunner(zenity=done("", rc)), env).ask("t", "d") is False


def test_zenity_unavailable_cases():
    assert ZenityConfirmer(FakeRunner(zenity=done()), {}).ask("t", "d") is None
    assert ZenityConfirmer(FakeRunner(zenity=FileNotFoundError()), {"DISPLAY": ":0"}).ask("t", "d") is None


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("zenity", 35), OSError("x")])
def test_zenity_errors_fail_closed(exc):
    assert ZenityConfirmer(FakeRunner(zenity=exc), {"DISPLAY": ":0"}).ask("t", "d") is False


# ── terminal ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("typed", "expected"), [("s", True), ("Sí", True), (" si ", True), ("y", True),
                                                 ("", False), ("n", False), ("quizá", False), ("ss", False)])
def test_terminal_answers(typed, expected, capsys):
    t = TerminalConfirmer(lambda _p: typed, is_tty=lambda: True)
    assert t.ask("Título", "detalle") is expected
    assert "detalle" in capsys.readouterr().err


def test_terminal_requires_tty_and_survives_eof():
    assert TerminalConfirmer(lambda _p: "s", is_tty=lambda: False).ask("t", "d") is None

    def eof(_p):
        raise EOFError

    assert TerminalConfirmer(eof, is_tty=lambda: True).ask("t", "d") is False


# ── chain & factory ──────────────────────────────────────────────────────────
def test_chain_falls_through_unavailable_backends():
    a, b, c = Spy(None), Spy(None), Spy(True)
    assert ChainConfirmer([a, b, c]).confirm("t", "d") is True
    assert (a.calls, b.calls, c.calls) == (1, 1, 1)


def test_chain_stops_at_first_definite_answer():
    a, b = Spy(False), Spy(True)
    assert ChainConfirmer([a, b]).confirm("t", "d") is False
    assert b.calls == 0


def test_chain_all_unavailable_denies():
    assert ChainConfirmer([Spy(None), Spy(None)]).confirm("t", "d") is False
    assert ChainConfirmer([]).confirm("t", "d") is False


def test_chain_backend_crash_fails_closed_without_fallthrough():
    later = Spy(True)
    assert ChainConfirmer([Spy(RuntimeError("boom")), later]).confirm("t", "d") is False
    assert later.calls == 0


def test_default_auto_order(make_config):
    chain = default_confirmer(make_config())
    assert [type(b) for b in chain._backends] == [PanelConfirmer, NotifyConfirmer, ZenityConfirmer,
                                                  TerminalConfirmer]


def test_default_respects_panel_disabled(make_config):
    chain = default_confirmer(make_config({"ui": {"panel": False}}))
    assert PanelConfirmer not in [type(b) for b in chain._backends]


@pytest.mark.parametrize(("mode", "cls"), [("panel", PanelConfirmer), ("notify", NotifyConfirmer),
                                           ("zenity", ZenityConfirmer), ("terminal", TerminalConfirmer)])
def test_forced_modes(make_config, mode, cls):
    chain = default_confirmer(make_config(), mode=mode)
    assert [type(b) for b in chain._backends] == [cls]


def test_forced_unavailable_mode_denies(make_config, monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    assert default_confirmer(make_config(), mode="zenity").confirm("t", "d") is False


def test_unknown_mode_behaves_as_auto(make_config):
    assert len(default_confirmer(make_config(), mode="bogus")._backends) == 4


def test_run_command_uses_argv_and_timeout(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return done("ok")

    monkeypatch.setattr(confirm.subprocess, "run", fake_run)
    confirm.run_command(["echo", "a; b"], timeout=4)
    assert seen["cmd"] == ["echo", "a; b"] and seen["timeout"] == 4 and not seen.get("shell")
    assert seen["check"] is False
