"""Bash scripts: syntax check plus behavioural runs with stubbed commands.

The voice/toggle scripts keep state under $XDG_RUNTIME_DIR/screenai (fallback /tmp/screenai-UID), so they run
inside a bubblewrap sandbox with a private tmpfs over /tmp and XDG_RUNTIME_DIR pointed at a temp dir. Tests are skipped when bwrap is unavailable.
"""
from __future__ import annotations

import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
BWRAP = shutil.which("bwrap")
BASH = shutil.which("bash")

needs_bwrap = pytest.mark.skipif(BWRAP is None, reason="bubblewrap not available")


@pytest.mark.parametrize("name", ["screenai-menu.sh", "screenai-toggle.sh", "screenai-voice.sh"])
def test_bash_syntax_and_shebang(name):
    path = SCRIPTS / name
    assert subprocess.run([BASH, "-n", str(path)], capture_output=True, check=False).returncode == 0
    assert path.read_text().startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in path.read_text()


def install_sh_exists():
    return (ROOT / "install.sh").exists()


def test_install_sh_syntax():
    if not install_sh_exists():
        pytest.skip("no install.sh")
    assert subprocess.run([BASH, "-n", str(ROOT / "install.sh")], capture_output=True, check=False).returncode == 0


def stub(dir_: Path, name: str, body: str) -> Path:
    p = dir_ / name
    p.write_text(f"#!{BASH}\n" + body)
    p.chmod(0o755)
    return p


@pytest.fixture
def box(tmp_path):
    bindir = tmp_path / "stubs"
    bindir.mkdir()
    (tmp_path / "home").mkdir()
    log = tmp_path / "calls.log"
    log.touch()
    return type("Box", (), {"root": tmp_path, "bin": bindir, "home": tmp_path / "home", "log": log})


def clean_env(box, path: str) -> dict[str, str]:
    return {"PATH": path, "HOME": str(box.home), "LANG": "C.UTF-8"}


# -- menu --------------------------------------------------------------------
@pytest.fixture
def menu(box):
    home = box.root / "sa_home"
    home.mkdir()
    (home / "prompts.txt").write_text("📷 Explica este error\n")
    stub(box.bin, "screenai-fake", f'printf "%s\\0" "$@" >> {box.log}; printf "\\n--END--\\0" >> {box.log}\n')
    stub(box.bin, "notify-send", f'echo "notify-send $*" >> {box.log.parent / "notify.log"}\n')

    def run(choice: str, launcher: str | None = "walker"):
        for n in ("walker", "omarchy-launch-walker", "wofi", "rofi"):
            (box.bin / n).unlink(missing_ok=True)
        if launcher:
            stub(box.bin, launcher, 'cat > /dev/null\nprintf "%s" "$MENU_CHOICE"\n[ -n "$MENU_CHOICE" ] || exit 1\n')
        env = clean_env(box, str(box.bin))
        env.update(SCREENAI_HOME=str(home), SCREENAI_BIN=str(box.bin / "screenai-fake"), MENU_CHOICE=choice)
        box.log.write_text("")
        r = subprocess.run([BASH, str(SCRIPTS / "screenai-menu.sh")], env=env, capture_output=True, text=True,
                           timeout=20, check=False)
        raw = box.log.read_bytes().split(b"\0")
        if raw and raw[-1] == b"":
            raw.pop()
        argv = [a.decode() for a in raw if a != b"\n--END--"]
        return r, argv, (box.log.parent / "notify.log")
    return run


def test_menu_screen_prompt_adds_screen_flag(menu):
    r, argv, notify = menu("📷 Explica este error")
    assert r.returncode == 0, r.stderr
    assert argv == ["ask", "--notify", "--speak", "--screen", "--", "Explica este error"]
    assert "Pensando" in notify.read_text()


def test_menu_free_text_has_no_screen_flag(menu):
    _r, argv, _ = menu("qué hora es")
    assert argv == ["ask", "--notify", "--speak", "--", "qué hora es"]


@pytest.mark.parametrize("text", ["--screen", "-h", "$(touch /tmp/pwned_qa)", "`id`", "a;b|c&d", "  espacios  ", "*"])
def test_menu_hostile_text_is_passed_as_single_literal_argument(menu, text):
    _r, argv, _ = menu(text)
    assert argv[:4] == ["ask", "--notify", "--speak", "--"]
    assert argv[4:] == [text] and "--screen" not in argv[:4]
    assert not Path("/tmp/pwned_qa").exists()


def test_menu_cancel_or_blank_does_nothing(menu):
    for choice in ("", "   "):
        r, argv, _ = menu(choice)
        assert r.returncode == 0 and argv == []


def test_menu_camera_only_prompt_sends_default_question(menu):
    """'📷' alone gets a default question so `ask --screen` is valid."""
    _r, argv, _ = menu("📷")
    assert argv == ["ask", "--notify", "--speak", "--screen", "--", "¿Qué hay en esta pantalla?"]


@pytest.mark.parametrize("launcher", ["omarchy-launch-walker", "wofi", "rofi"])
def test_menu_other_launchers_supported(menu, launcher):
    _r, argv, _ = menu("hola", launcher)
    assert argv[-1] == "hola"


def test_menu_no_launcher_notifies_and_exits_zero(menu):
    r, argv, notify = menu("x", launcher=None)
    assert r.returncode == 0 and argv == []
    assert "No se encontró lanzador" in notify.read_text() and "critical" in notify.read_text()


def test_menu_real_cli_roundtrip_argv_parses(menu, box):
    """The argv the menu emits must be accepted by the real argparse parser."""
    from screenai import cli
    _, argv, _ = menu("📷 Explica este error")
    ns = cli.build_parser().parse_args(argv)
    assert ns.screen and ns.notify and ns.speak and ns.text == ["Explica este error"]
    _, argv, _ = menu("--version")
    ns = cli.build_parser().parse_args(argv)
    assert ns.text == ["--version"] and not ns.screen


# -- sandboxed runner for scripts that hardcode /tmp/screenai ----------------
def sandbox_run(box, driver: str, extra_path: str = "/usr/bin:/bin", env_extra: dict | None = None):
    env = clean_env(box, f"{box.bin}:{extra_path}")
    (box.root / "run").mkdir(exist_ok=True)
    env["XDG_RUNTIME_DIR"] = str(box.root / "run")
    if env_extra and env_extra.get("XDG_RUNTIME_DIR") is None and "XDG_RUNTIME_DIR" in env_extra:
        del env["XDG_RUNTIME_DIR"]
        env_extra = {k: v for k, v in env_extra.items() if k != "XDG_RUNTIME_DIR"}
    env.update(env_extra or {})
    cmd = [BWRAP, "--bind", "/", "/", "--dev-bind", "/dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
           "--bind", str(box.root), str(box.root), "--unshare-pid", "--die-with-parent",
           BASH, "-c", driver]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)


def common_stubs(box):
    log = box.log
    for n in ("notify-send", "canberra-gtk-play", "hyprctl", "pkill"):
        stub(box.bin, n, f'echo "{n} $*" >> {log}\n')


@needs_bwrap
def test_sandbox_does_not_expose_host_tmp_screenai(box):
    r = sandbox_run(box, "ls /tmp/screenai 2>&1; echo rc=$?")
    assert "No such file" in r.stdout


@needs_bwrap
def test_voice_start_then_stop_sends_audio(box):
    common_stubs(box)
    stub(box.bin, "pw-record", f'echo "pw-record $*" >> {box.log}\nf="${{@: -1}}"\n'
         'head -c 9000 /dev/zero > "$f"\ntrap "exit 0" INT\nsleep 30 & wait\n')
    stub(box.bin, "screenai-fake", f'echo "screenai $* size=$(stat -c%s "${{@: 3:1}}")" >> {box.log}\n')
    sa = box.root / "sa"
    sa.mkdir()
    script = SCRIPTS / "screenai-voice.sh"
    driver = (f'export SCREENAI_HOME={sa} SCREENAI_BIN={box.bin}/screenai-fake\n'
              f'bash {script}\nsleep 0.7\ntest -f $XDG_RUNTIME_DIR/screenai/recording.pid && echo PID_PRESENT\n'
              f'bash {script} && echo SECOND_OK\nsleep 0.9\n'
              f'bash {script}\nsleep 0.3\ntest -f $XDG_RUNTIME_DIR/screenai/recording.pid && echo PID_AGAIN\n'
              'stat -c %a $XDG_RUNTIME_DIR/screenai\n')
    r = sandbox_run(box, driver)
    out = box.log.read_text()
    assert "PID_PRESENT" in r.stdout, (r.stdout, r.stderr)
    run_dir = f"{box.root}/run/screenai"
    assert f"pw-record --rate 16000 --channels 1 {run_dir}/voice_prompt.wav" in out
    assert f"screenai ask --audio {run_dir}/voice_prompt.wav --notify --speak size=9000" in out
    assert "Procesando tu voz" in out
    assert "PID_AGAIN" in r.stdout, "third press should start a new recording"
    assert r.stdout.strip().splitlines()[-1] == "700"


@needs_bwrap
def test_voice_debounce_ignores_rapid_second_press(box):
    common_stubs(box)
    stub(box.bin, "pw-record", f'echo "pw-record" >> {box.log}\nsleep 30\n')
    stub(box.bin, "screenai-fake", f'echo "screenai $*" >> {box.log}\n')
    sa = box.root / "sa"
    sa.mkdir()
    script = SCRIPTS / "screenai-voice.sh"
    driver = (f'export SCREENAI_HOME={sa} SCREENAI_BIN={box.bin}/screenai-fake\n'
              f'bash {script}; bash {script}; bash {script}\n')
    sandbox_run(box, driver)
    out = box.log.read_text()
    assert out.count("pw-record") == 1 and "screenai ask" not in out


@needs_bwrap
def test_voice_too_short_recording_is_discarded_not_sent(box):
    common_stubs(box)
    stub(box.bin, "pw-record", 'f="${@: -1}"\nhead -c 100 /dev/zero > "$f"\ntrap "exit 0" INT\nsleep 30 & wait\n')
    stub(box.bin, "screenai-fake", f'echo "screenai $*" >> {box.log}\n')
    sa = box.root / "sa"
    sa.mkdir()
    script = SCRIPTS / "screenai-voice.sh"
    driver = (f'export SCREENAI_HOME={sa} SCREENAI_BIN={box.bin}/screenai-fake\n'
              f'bash {script}\nsleep 0.8\nbash {script}\nls $XDG_RUNTIME_DIR/screenai/voice_prompt.wav 2>&1\n')
    r = sandbox_run(box, driver)
    out = box.log.read_text()
    assert "demasiado corta" in out and "screenai ask" not in out
    assert "No such file" in r.stdout


@needs_bwrap
def test_voice_stale_pid_file_with_garbage_does_not_crash(box):
    common_stubs(box)
    stub(box.bin, "screenai-fake", f'echo "screenai $*" >> {box.log}\n')
    sa = box.root / "sa"
    sa.mkdir()
    script = SCRIPTS / "screenai-voice.sh"
    driver = (f'export SCREENAI_HOME={sa} SCREENAI_BIN={box.bin}/screenai-fake\n'
              'mkdir -p $XDG_RUNTIME_DIR/screenai; echo notapid > $XDG_RUNTIME_DIR/screenai/recording.pid\n'
              f'bash {script}; echo rc=$?\n')
    r = sandbox_run(box, driver)
    assert "rc=0" in r.stdout and "demasiado corta" in box.log.read_text()


# -- toggle ------------------------------------------------------------------
def toggle(box, *args):
    common_stubs(box)
    script = SCRIPTS / "screenai-toggle.sh"
    driver = "; ".join(f"bash {script} {a}" for a in args)
    return sandbox_run(box, driver)


@needs_bwrap
def test_toggle_on_status_off_cycle(box):
    r = toggle(box, "status", "on", "status", "off", "status")
    conf = box.home / ".config/hypr/conf.d/screenai.conf"
    lines = [ln for ln in r.stdout.splitlines()]
    assert lines == ["ScreenAI está DESACTIVADO", "ScreenAI: ACTIVADO", "ScreenAI está ACTIVADO",
                     "ScreenAI: DESACTIVADO", "ScreenAI está DESACTIVADO"], (r.stdout, r.stderr)
    assert "ESTADO: DESACTIVADO" in conf.read_text()
    log = box.log.read_text()
    assert log.count("hyprctl reload") == 2 and "ScreenAI 🟢" in log and "ScreenAI 🔴" in log


@needs_bwrap
def test_toggle_on_writes_absolute_paths_under_home(box):
    toggle(box, "on")
    text = (box.home / ".config/hypr/conf.d/screenai.conf").read_text()
    execs = [ln.split("exec,")[1].strip() for ln in text.splitlines() if "exec," in ln]
    assert len(execs) == 5
    assert all(e.startswith(str(box.home / ".local/bin") + "/") for e in execs), execs
    assert "bindd = SUPER, V," in text and "unbind = SUPER, V" in text
    assert text.index("unbind = SUPER, V") < text.index("bindd = SUPER, V,")


@needs_bwrap
def test_toggle_off_config_keeps_only_toggle_bind(box):
    toggle(box, "on", "off")
    text = (box.home / ".config/hypr/conf.d/screenai.conf").read_text()
    binds = [ln for ln in text.splitlines() if ln.startswith(("bindd", "unbind"))]
    assert len(binds) == 1 and "screenai-toggle" in binds[0]


@needs_bwrap
def test_toggle_default_flips_state(box):
    r = toggle(box, "", "")
    assert r.stdout.splitlines() == ["ScreenAI: ACTIVADO", "ScreenAI: DESACTIVADO"]


@needs_bwrap
@pytest.mark.parametrize("word,expected", [("enable", "ACTIVADO"), ("1", "ACTIVADO"), ("disable", "DESACTIVADO"),
                                           ("0", "DESACTIVADO")])
def test_toggle_aliases(box, word, expected):
    r = toggle(box, word)
    assert r.stdout.strip() == f"ScreenAI: {expected}"


@needs_bwrap
def test_toggle_off_stops_recording_and_never_calls_pkill(box):
    common_stubs(box)
    script = SCRIPTS / "screenai-toggle.sh"
    driver = ('mkdir -p $XDG_RUNTIME_DIR/screenai\n'
              "python3 -c 'import os,signal,sys,time; signal.signal(signal.SIGINT, lambda *a: sys.exit(0)); "
              "open(os.environ[\"XDG_RUNTIME_DIR\"]+\"/screenai/recording.pid\",\"w\").write(str(os.getpid())); time.sleep(30)' &\n"
              'sleep 0.6\n'
              f'P=$(cat $XDG_RUNTIME_DIR/screenai/recording.pid)\nbash {script} off >/dev/null\nsleep 0.2\n'
              'kill -0 $P 2>/dev/null && echo STILL_ALIVE || echo STOPPED\n'
              'test -f $XDG_RUNTIME_DIR/screenai/recording.pid && echo PIDFILE || echo NOPIDFILE\n')
    r = sandbox_run(box, driver)
    assert "STOPPED" in r.stdout and "NOPIDFILE" in r.stdout, (r.stdout, r.stderr)
    log = box.log.read_text()
    assert "pkill" not in log


@needs_bwrap
def test_toggle_off_terminates_tts_player_but_not_unrelated_pid(box):
    common_stubs(box)
    shutil.copy("/usr/bin/sleep", box.bin / "aplay")
    script = SCRIPTS / "screenai-toggle.sh"
    run = "$XDG_RUNTIME_DIR/screenai"
    driver = (f'mkdir -p {run}\n{box.bin}/aplay 30 & PLAYER=$!\nsleep 30 & OTHER=$!\n'
              f'echo $PLAYER > {run}/tts.pid\nbash {script} off >/dev/null\nsleep 0.3\n'
              'grep -Eq "^State:[[:space:]]+[SR]" /proc/$PLAYER/status 2>/dev/null '
              '&& echo PLAYER_ALIVE || echo PLAYER_STOPPED\n'
              f'echo $OTHER > {run}/tts.pid\nbash {script} off >/dev/null\nsleep 0.3\n'
              'kill -0 $OTHER 2>/dev/null && echo OTHER_ALIVE || echo OTHER_STOPPED\n'
              'echo garbage > ' + run + '/tts.pid; bash ' + str(script) + ' off >/dev/null; echo GARBAGE_OK\n')
    r = sandbox_run(box, driver)
    assert "PLAYER_STOPPED" in r.stdout and "OTHER_ALIVE" in r.stdout and "GARBAGE_OK" in r.stdout, (
        r.stdout, r.stderr)


@needs_bwrap
def test_toggle_file_is_not_world_writable_and_survives_missing_hyprctl(box):
    for n in ("notify-send",):
        stub(box.bin, n, "true\n")
    script = SCRIPTS / "screenai-toggle.sh"
    # PATH without hyprctl/pkill stubs: script must tolerate a missing hyprctl (|| true)
    r = sandbox_run(box, f'PATH={box.bin}:/usr/bin; hash -r; bash {script} on; echo rc=$?')
    assert "rc=0" in r.stdout
    mode = stat.S_IMODE((box.home / ".config/hypr/conf.d/screenai.conf").stat().st_mode)
    assert not mode & stat.S_IWOTH



@needs_bwrap
def test_voice_without_xdg_runtime_dir_uses_private_per_user_dir(box):
    common_stubs(box)
    stub(box.bin, "pw-record", "sleep 30\n")
    sa = box.root / "sa"
    sa.mkdir()
    script = SCRIPTS / "screenai-voice.sh"
    driver = (f'export SCREENAI_HOME={sa}\nbash {script}\nsleep 0.3\n'
              'stat -c "%a %U" /tmp/screenai-$(id -u); ls /tmp/screenai-$(id -u)\n')
    r = sandbox_run(box, driver, env_extra={"XDG_RUNTIME_DIR": None})
    first = r.stdout.splitlines()[0].split()
    assert first[0] == "700", (r.stdout, r.stderr)
    assert "recording.pid" in r.stdout


@needs_bwrap
def test_voice_without_default_source_targets_first_input_and_reports_missing_mic(box):
    common_stubs(box)
    stub(box.bin, "wpctl", "exit 1\n")
    stub(box.bin, "pactl", 'printf "61\\tout.monitor\\tPipeWire\\n62\\talsa_input.mic\\tPipeWire\\n"\n')
    stub(box.bin, "pw-record", f'echo "pw-record $*" >> {box.log}\n'
                               'echo "stream node 73 error: no target node available" >&2\n'
                               'f="${@: -1}"\nhead -c 44 /dev/zero > "$f"\n')
    stub(box.bin, "screenai-fake", f'echo "screenai $*" >> {box.log}\n')
    sa = box.root / "sa"
    sa.mkdir()
    script = SCRIPTS / "screenai-voice.sh"
    driver = (f'export SCREENAI_HOME={sa} SCREENAI_BIN={box.bin}/screenai-fake\n'
              f'bash {script}\nsleep 0.8\nbash {script}\n')
    sandbox_run(box, driver)
    out = box.log.read_text()
    assert "--target alsa_input.mic" in out
    assert "No hay micrófono" in out and "screenai ask" not in out
