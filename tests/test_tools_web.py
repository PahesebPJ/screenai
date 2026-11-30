from urllib.parse import parse_qs, urlsplit

import pytest

from screenai.agent import Agent
from screenai.providers.base import ToolCall, Turn
from screenai.tools import web
from screenai.tools.base import AllowAll, DenyAll, ToolArgumentError, ToolContext


@pytest.fixture
def launched(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr(web, "_launch", urls.append)
    return urls


@pytest.fixture
def toolbox(make_config):
    cfg = make_config()
    return cfg, {t.name: t for t in web.tools(cfg)}


def _site(toolbox, **args):
    cfg, box = toolbox
    return box["open_site"], ToolContext(config=cfg), args


def test_tools_expose_site_names_dynamically(make_config):
    cfg = make_config({"sites": {"anime": "https://anime.example/s?q={q}"}})
    spec = {t.name: t.spec for t in web.tools(cfg)}["open_site"]
    assert "anime" in spec.description and "youtube" in spec.description
    assert "anime" in spec.parameters["properties"]["site"]["enum"]


def test_no_sites_means_only_open_url(make_config):
    cfg = make_config()
    cfg.data["sites"] = {}
    assert [t.name for t in web.tools(cfg)] == ["open_url"]


def test_site_search_describe_and_run(toolbox, launched):
    tool, ctx, args = _site(toolbox, site="youtube", query="lofi")
    assert tool.describe(args) == ("Abrir YouTube y buscar «lofi»\n"
                                   "https://www.youtube.com/results?search_query=lofi")
    out = tool.run(args, ctx)
    assert not out.is_error
    assert launched == ["https://www.youtube.com/results?search_query=lofi"]


@pytest.mark.parametrize("query", ["a b", "x&y=1", "tag#frag", "ñandú 日本語", "100% real+plus",
                                   'x" ; rm -rf ~', "$(reboot)", "`id`", "a;b|c>d"])
def test_query_stays_in_query_param(toolbox, launched, query):
    tool, ctx, args = _site(toolbox, site="YouTube", query=query)
    tool.run(args, ctx)
    parts = urlsplit(launched[0])
    assert parts.netloc == "www.youtube.com" and parts.fragment == ""
    assert parse_qs(parts.query) == {"search_query": [query]}
    assert " " not in launched[0] and '"' not in launched[0]


def test_path_template_uses_percent_encoding(toolbox, launched):
    tool, ctx, args = _site(toolbox, site="spotify", query="a b/c?d")
    tool.run(args, ctx)
    assert launched == ["https://open.spotify.com/search/a%20b%2Fc%3Fd"]


def test_empty_query_opens_origin(toolbox, launched):
    tool, ctx, args = _site(toolbox, site="crunchyroll", query="")
    assert tool.describe(args) == "Abrir Crunchyroll\nhttps://www.crunchyroll.com/"
    tool.run(args, ctx)
    assert launched == ["https://www.crunchyroll.com/"]
    tool.run({"site": "netflix"}, ctx)
    assert launched[-1] == "https://www.netflix.com/"


@pytest.mark.parametrize("name", ["YOUTUBE", " you tube ", "Crunchyroll", "Wikipédia"])
def test_site_matching_is_forgiving(toolbox, name):
    tool, _ctx, _ = _site(toolbox)
    assert tool.describe({"site": name, "query": "x"}).startswith("Abrir ")


@pytest.mark.parametrize("args", [
    {"site": "evil.com", "query": "x"},
    {"site": "https://evil.com", "query": "x"},
    {"query": "x"},
    {"site": 5, "query": "x"},
    {"site": "youtube", "query": "x" * 201},
    {"site": "youtube", "query": "line1\nline2"},
    {"site": "youtube", "query": "bell\x07"},
    {"site": "youtube", "query": ["a"]},
])
def test_open_site_rejects_bad_args(toolbox, launched, args):
    tool, ctx, _ = _site(toolbox)
    with pytest.raises(ToolArgumentError):
        tool.describe(args)
    with pytest.raises(ToolArgumentError):
        tool.run(args, ctx)
    assert launched == []


def test_open_url_accepts_plain_urls(toolbox, launched):
    cfg, box = toolbox
    args = {"url": "https://example.com/a?b=c#d"}
    assert box["open_url"].describe(args) == "Abrir en el navegador\nhttps://example.com/a?b=c#d"
    box["open_url"].run(args, ToolContext(config=cfg))
    assert launched == ["https://example.com/a?b=c#d"]


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "file:///etc/passwd", "data:text/html,<script>1</script>",
    "ftp://example.com/x", "http://user:pw@example.com/", "https://user@example.com/",
    "https://", "http:///path", "example.com", "//example.com", "https://exa mple.com",
    "https://example.com/\nHost: evil", "https://example.com/\x00", "https://example.com\\@evil.com",
    "https://example.com/" + "a" * 2000, "https://exämple.com/", "http://[::1", "https://example.com:99999/",
    "--help", "xdg-open https://example.com; id",
])
def test_open_url_rejects(toolbox, launched, url):
    cfg, box = toolbox
    with pytest.raises(ToolArgumentError):
        box["open_url"].describe({"url": url})
    with pytest.raises(ToolArgumentError):
        box["open_url"].run({"url": url}, ToolContext(config=cfg))
    assert launched == []


def test_missing_xdg_open_reports_hint(toolbox, monkeypatch):
    def boom(_url):
        raise FileNotFoundError("xdg-open")

    monkeypatch.setattr(web, "_launch", boom)
    tool, ctx, args = _site(toolbox, site="google", query="x")
    out = tool.run(args, ctx)
    assert out.is_error and "xdg-utils" in out.text


def test_launch_uses_argv_without_shell(monkeypatch):
    calls = []

    class FakeProc:
        def wait(self):
            return 0

    def fake_popen(cmd, **kw):
        calls.append((cmd, kw))
        return FakeProc()

    monkeypatch.setattr(web.subprocess, "Popen", fake_popen)
    web._launch("https://example.com/?q=a b;rm")
    cmd, kw = calls[0]
    assert cmd == ["xdg-open", "https://example.com/?q=a b;rm"]
    assert kw["start_new_session"] is True and not kw.get("shell")


# ── agent end to end ─────────────────────────────────────────────────────────
def _agent(make_config, install_fake, confirmer):
    cfg = make_config()
    call = ToolCall("c1", "open_site", {"site": "youtube", "query": "lofi & chill"})
    install_fake(cfg, "gemini", [Turn("", tool_calls=[call]), Turn("hecho")])
    return Agent(cfg, confirmer=confirmer)


def test_agent_denied_never_launches(make_config, install_fake, launched):
    res = _agent(make_config, install_fake, DenyAll()).ask("abre youtube y busca lofi")
    assert launched == []
    assert res.actions[0]["status"] == "rejected"


def test_agent_allowed_launches_exact_url(make_config, install_fake, launched):
    seen = []

    class Recorder(AllowAll):
        def confirm(self, title, detail):
            seen.append(detail)
            return True

    res = _agent(make_config, install_fake, Recorder()).ask("abre youtube y busca lofi")
    expected = "https://www.youtube.com/results?search_query=lofi+%26+chill"
    assert launched == [expected]
    assert seen == [f"Abrir YouTube y buscar «lofi & chill»\n{expected}"]
    assert res.actions[0]["status"] == "ok"


def test_agent_invalid_url_never_asks_or_launches(make_config, install_fake, launched):
    cfg = make_config()
    call = ToolCall("c1", "open_url", {"url": "javascript:alert(1)"})
    install_fake(cfg, "gemini", [Turn("", tool_calls=[call]), Turn("no puedo")])

    class Boom:
        def confirm(self, title, detail):
            raise AssertionError("must not ask for an invalid action")

    Agent(cfg, confirmer=Boom()).ask("abre eso")
    assert launched == []
