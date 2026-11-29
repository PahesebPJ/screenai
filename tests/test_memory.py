from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from screenai.tools import memory
from screenai.tools.base import ToolArgumentError, ToolContext


@pytest.fixture
def cfg(make_config, tmp_path):
    return make_config({"memory": {"db": str(tmp_path / "vault" / "mem.sqlite"), "project": "proj-x",
                                   "briefing_tokens": 100}})


def envelope(payload=None, *, status="success", action="x", fault=None):
    body = {"protocol": "hubseb/v1", "status": status, "action": action}
    if payload is not None:
        body["payload"] = payload
    if fault:
        body["fault"] = fault
    return json.dumps(body)


class FakeRun:
    def __init__(self, stdout="", returncode=0, stderr="", exc=None):
        self.stdout, self.returncode, self.stderr, self.exc = stdout, returncode, stderr, exc
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        assert kwargs.get("timeout")
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def fake_memoseb(monkeypatch):
    monkeypatch.setattr(memory.shutil, "which", lambda name: "/usr/bin/memoseb")

    def install(**kw):
        fake = FakeRun(**kw)
        monkeypatch.setattr(memory.subprocess, "run", fake)
        return fake
    return install


def mem(title, content, id_="id1"):
    return {"id": id_, "title": title, "content": content}


def test_run_always_passes_db_project_json(cfg, fake_memoseb, tmp_path):
    fake = fake_memoseb(stdout=envelope({"memories": []}))
    memory.run(cfg, "recall", "algo")
    cmd = fake.calls[0]
    assert cmd[0] == "/usr/bin/memoseb"
    assert cmd[1:3] == ["recall", "algo"]
    # The enforced flags go last so memoseb's last-occurrence-wins can't be overridden by arguments.
    assert cmd[-5:] == ["--json", "--project", "proj-x", "--db", str(tmp_path / "vault" / "mem.sqlite")]
    assert (tmp_path / "vault").stat().st_mode & 0o777 == 0o700


def test_db_path_expands_user(make_config, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert memory.db_path(make_config({"memory": {"db": "~/m.sqlite"}})) == tmp_path / "m.sqlite"


def test_error_envelope_raises(cfg, fake_memoseb):
    fake_memoseb(stdout=envelope(status="error", fault={"code": "X", "reason": "Invalid category"}),
                 returncode=2)
    with pytest.raises(memory.MemoryClientError, match="Invalid category"):
        memory.run(cfg, "remember", "x")


def test_garbage_output_raises(cfg, fake_memoseb):
    fake_memoseb(stdout="not json", returncode=1, stderr="boom")
    with pytest.raises(memory.MemoryClientError, match="inválida"):
        memory.run(cfg, "stats")


def test_timeout_raises(cfg, fake_memoseb):
    fake_memoseb(exc=subprocess.TimeoutExpired("memoseb", 15))
    with pytest.raises(memory.MemoryClientError, match="tardó"):
        memory.run(cfg, "stats")


def test_missing_binary(cfg, monkeypatch):
    monkeypatch.setattr(memory.shutil, "which", lambda name: None)
    with pytest.raises(memory.MemoryClientError, match="no está instalado"):
        memory.run(cfg, "stats")
    assert memory.briefing(cfg) == ""
    assert memory.tools(cfg) == []


def test_disabled_memory(make_config, fake_memoseb):
    cfg = make_config({"memory": {"enabled": False}})
    fake = fake_memoseb(stdout=envelope({"memories": []}))
    assert memory.briefing(cfg) == ""
    assert memory.tools(cfg) == []
    assert fake.calls == []


def test_briefing_fast_path_when_db_missing(cfg, fake_memoseb):
    fake = fake_memoseb(stdout=envelope({"memories": [mem("a", "b")]}))
    assert memory.briefing(cfg) == ""
    assert fake.calls == []


def test_briefing_format(cfg, fake_memoseb):
    db = memory.db_path(cfg)
    db.parent.mkdir(parents=True)
    db.touch()
    fake = fake_memoseb(stdout=envelope({"memories": [mem("Café", "Sin azúcar\ny sin leche"),
                                                      mem("Ana", "Hermana")]}))
    assert memory.briefing(cfg) == "- Café: Sin azúcar y sin leche\n- Ana: Hermana"
    assert fake.calls[0][:-5][-3:] == ["context", "--max-tokens", "100"]


def test_briefing_respects_budget(cfg, fake_memoseb):
    db = memory.db_path(cfg)
    db.parent.mkdir(parents=True)
    db.touch()
    fake_memoseb(stdout=envelope({"memories": [mem(f"t{i}", "x" * 150, f"i{i}") for i in range(20)]}))
    out = memory.briefing(cfg)
    assert 0 < len(out) // 4 <= 100
    assert len(out.splitlines()) < 20


def test_briefing_swallows_failures(cfg, fake_memoseb):
    db = memory.db_path(cfg)
    db.parent.mkdir(parents=True)
    db.touch()
    fake_memoseb(stdout="garbage", returncode=1)
    assert memory.briefing(cfg) == ""


@pytest.mark.parametrize("text", [
    "mi contraseña es hunter2",
    "my Password: abc",
    "la API key de openai",
    "sk-ant-api03-abcdefghijklmnop",
    "token AKIAIOSFODNN7EXAMPLE1234567890ab",
    "ghp_abcdefghijklmnopqrstuvwxyz0123",
    "-----BEGIN PRIVATE KEY-----",
])
def test_secret_detection_positive(text):
    assert memory.looks_like_secret(text)


@pytest.mark.parametrize("text", [
    "Prefiere el café sin azúcar",
    "Su hermana se llama Ana y cumple años el 3 de mayo",
    "Trabaja en electroencefalografía pediátrica",
    "Vive en la calle 12 número 345",
])
def test_secret_detection_negative(text):
    assert not memory.looks_like_secret(text)


def test_remember_tool_rejects_secrets_and_bad_args(cfg, fake_memoseb):
    fake = fake_memoseb(stdout=envelope({"memory": {}}))
    remember = next(t for t in memory.tools(cfg) if t.name == "remember")
    with pytest.raises(ToolArgumentError, match="secreto"):
        remember.describe({"content": "mi contraseña es 1234"})
    with pytest.raises(ToolArgumentError):
        remember.describe({"content": "x" * 1001})
    with pytest.raises(ToolArgumentError):
        remember.describe({})
    with pytest.raises(ToolArgumentError, match="kind"):
        remember.describe({"content": "ok", "kind": "otro"})
    with pytest.raises(ToolArgumentError, match="secreto"):
        remember.run({"content": "clave", "title": "password"}, ToolContext(config=cfg))
    assert fake.calls == []


def test_remember_tool_maps_kind_and_tags(cfg, fake_memoseb):
    fake = fake_memoseb(stdout=envelope({"memory": {"id": "1"}}))
    remember = next(t for t in memory.tools(cfg) if t.name == "remember")
    out = remember.run({"content": "-Toma el café sin azúcar", "kind": "preferencia"}, ToolContext(config=cfg))
    assert not out.is_error
    cmd = fake.calls[0]
    assert cmd[cmd.index("remember") + 1] == "Toma el café sin azúcar"
    assert cmd[cmd.index("--category") + 1] == "convention"
    assert cmd[cmd.index("--tags") + 1] == "preferencia"
    assert cmd[cmd.index("--title") + 1] == "Toma el café sin azúcar"
    assert remember.default_policy == "ask"  # memories are re-injected every session


@pytest.mark.parametrize(("kind", "category"), [("preferencia", "convention"), ("dato", "domain"),
                                                ("rutina", "decision"), ("persona", "domain")])
def test_kind_mapping(cfg, fake_memoseb, kind, category):
    fake = fake_memoseb(stdout=envelope({"memory": {}}))
    memory.remember_memory(cfg, "algo", "T", kind)
    cmd = fake.calls[0]
    assert cmd[cmd.index("--category") + 1] == category
    assert cmd[cmd.index("--tags") + 1] == kind


def test_remember_tool_reports_memoseb_failure(cfg, fake_memoseb):
    fake_memoseb(stdout=envelope(status="error", fault={"reason": "locked"}), returncode=2)
    remember = next(t for t in memory.tools(cfg) if t.name == "remember")
    out = remember.run({"content": "dato válido"}, ToolContext(config=cfg))
    assert out.is_error
    assert "locked" in out.text


def test_recall_tool(cfg, fake_memoseb):
    fake = fake_memoseb(stdout=envelope({"memories": [mem("Café", "Sin azúcar"), mem("Ana", "Hermana")]}))
    recall = next(t for t in memory.tools(cfg) if t.name == "recall")
    out = recall.run({"query": "café", "limit": 99}, ToolContext(config=cfg))
    assert out.text == "- Café: Sin azúcar\n- Ana: Hermana"
    assert fake.calls[0][:-5][-2:] == ["--limit", "10"]


def test_recall_tool_empty_and_invalid(cfg, fake_memoseb):
    fake_memoseb(stdout=envelope({"memories": []}))
    recall = next(t for t in memory.tools(cfg) if t.name == "recall")
    assert "nada" in recall.run({"query": "x"}, ToolContext(config=cfg)).text
    with pytest.raises(ToolArgumentError):
        recall.describe({"query": "x", "limit": "mucho"})
    with pytest.raises(ToolArgumentError):
        recall.describe({})


def test_forget_missing_id_is_not_an_error(cfg, fake_memoseb):
    fake_memoseb(stdout=envelope({"id": "zz", "deleted": False}), returncode=1)
    assert memory.forget_memory(cfg, "zz") is False


def test_cli_path_forget_list(cfg, fake_memoseb, capsys):
    from screenai import cli

    assert cli.main(["--config", str(cfg.path), "memory", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(memory.db_path(cfg))
    fake_memoseb(stdout=envelope({"id": "zz", "deleted": False}), returncode=1)
    assert cli.main(["--config", str(cfg.path), "memory", "forget", "zz"]) == 1
    assert "no existe" in capsys.readouterr().err
    fake_memoseb(stdout=envelope({"memories": [{"id": "i1", "title": "T", "content": "C"}]}))
    assert cli.main(["--config", str(cfg.path), "memory", "list"]) == 0
    assert capsys.readouterr().out.strip() == "i1  T: C"


@pytest.mark.skipif(shutil.which("memoseb") is None, reason="memoseb not installed")
def test_integration_real_memoseb(cfg):
    memory.remember_memory(cfg, "Prefiere el café sin azúcar", "Café", "preferencia")
    memory.remember_memory(cfg, "Su hermana se llama Ana", "Hermana", "persona")
    found = memory.recall_memories(cfg, "café", 3)
    assert any("café" in m["content"] for m in found)
    briefing = memory.briefing(cfg)
    assert "- Café: Prefiere el café sin azúcar" in briefing
    assert len(briefing) // 4 <= 100
    listed = memory.list_memories(cfg)
    assert len(listed) == 2
    assert memory.forget_memory(cfg, listed[0]["id"]) is True
    assert memory.forget_memory(cfg, "no-such-id") is False
    assert len(memory.list_memories(cfg)) == 1
