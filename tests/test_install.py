import os
import zipfile
from pathlib import Path

import pytest

from faildex.cli import main
from faildex.store import STORE_PARTS, default_store, open_store, public_store

ROOT = Path(__file__).parent.parent


def test_public_store_is_a_cached_copy_that_opens(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    store = public_store()
    assert store.is_relative_to(tmp_path)
    assert {p.name for p in store.iterdir()} >= {"manifest.json", "nodes", "relationships"}
    db = open_store(store)
    assert next(iter(db.execute("MATCH (n:Session) RETURN count(n) AS n")))["n"] > 0
    db.close()
    assert public_store() == store  # copied once


def test_default_store_falls_back_to_the_public_store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("FAILDEX_STORE", raising=False)
    assert default_store().is_relative_to(tmp_path / "cache")


def test_demo_runs_anywhere(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "faildex: `git status` failed with" in out
    assert "(no notice" in out
    assert "recurrence" in out
    # Core review r1: the notice right after a failure comes first with a recovery on record,
    # then with none, then silence; the earlier hook's replay is left to `faildex eval`.
    assert (
        "faildex: `rg` failed with `rg: regex parse error:` in 8 earlier sessions; "
        "a later, changed call worked, so fix the cause before running it again." in out
    )
    assert out.index("$ rg 'fetch('") < out.index("$ git status") < out.index("$ npm test")
    assert "  rg: regex parse error:\n      (?:fetch()\n      ^\n  error: unclosed group\n" in out
    assert "Would the earlier hook have spoken?" not in out
    assert "replayed by: faildex eval" in out


def test_wheel_settings_ship_only_the_committed_store_files():
    text = (ROOT / "pyproject.toml").read_text()
    for part in STORE_PARTS:
        assert f'"store/{part}" = "faildex/_store/{part}"' in text
    assert "wal" not in text.split("force-include]", 1)[1].split("[", 1)[0]


def test_install_script_is_plain_sh_and_overridable():
    script = (ROOT / "install.sh").read_text()
    assert script.startswith("#!/bin/sh")
    assert "FAILDEX_SOURCE:-git+https://github.com/dtype2100/faildex" in script
    assert "uv tool install --force" in script


def test_built_wheel_contains_the_store(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("uv"):
        return
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)],
        check=True,
        capture_output=True,
    )
    (wheel,) = tmp_path.glob("*.whl")
    names = zipfile.ZipFile(wheel).namelist()
    assert "faildex/_store/manifest.json" in names
    assert any(n.startswith("faildex/_store/nodes/") for n in names)
    assert not any("/wal/" in n or n.endswith((".lock", ".writer")) for n in names)
    assert "faildex/_skills/faildex/SKILL.md" in names  # faildex link installs it


# --- QA1 A03: the installers change nothing but the faildex command ----------------------


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _fresh_install(tmp_path):
    """Run install.sh where uv is missing and ~/.local/bin is not on PATH, with stand-ins
    for uv's installer and uv: `uv tool install` puts a `faildex` there, and
    `uv tool update-shell` adds ~/.local/bin to ~/.profile, as the real ones do."""
    import os
    import shutil
    import subprocess

    if os.name == "nt" or not shutil.which("sh"):
        return None
    home, stubs = tmp_path / "home", tmp_path / "stubs"
    home.mkdir()
    stubs.mkdir()
    (home / ".profile").write_text("# mine\n", encoding="utf-8")
    uv = (
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        '  "tool dir") echo "$HOME/.local/bin" ;;\n'
        "  \"tool install\") cp \"$FAKE_FAILDEX\" \"$HOME/.local/bin/faildex\"; "
        'chmod +x "$HOME/.local/bin/faildex" ;;\n'
        "  \"tool update-shell\") echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> \"$HOME/.profile\" ;;\n"
        "esac\n"
    )
    uv_installer = (
        'mkdir -p "$HOME/.local/bin"\n'
        'echo "UV_NO_MODIFY_PATH=${UV_NO_MODIFY_PATH:-}" > "$HOME/seen"\n'
        '[ -n "${UV_NO_MODIFY_PATH:-}" ] || echo \'. "$HOME/.local/bin/env"\' >> "$HOME/.profile"\n'
        f"cat > \"$HOME/.local/bin/uv\" <<'UV'\n{uv}UV\n"
        'chmod +x "$HOME/.local/bin/uv"\n'
    )
    _stub(stubs / "curl", f"cat <<'EOS'\n{uv_installer}EOS\n")
    # A faildex that, like the real one, refuses arguments it does not take (exit 2):
    # an explanation pasted after a command reaches it as arguments in an interactive zsh.
    fake = tmp_path / "fake-faildex"
    _stub(fake, (
        'case "$#:$1:$2" in\n'
        '  "1:--version:") echo "faildex 0.1.0" ;;\n'
        '  "1:demo:") ;;\n'
        '  "2:check:git status") ;;\n'
        '  "3:ingest:--claude") ;;\n'
        '  *) echo "faildex: unexpected arguments: $*" >&2; exit 2 ;;\n'
        "esac\n"
    ))
    env = {"HOME": str(home), "PATH": f"{stubs}:/usr/bin:/bin", "FAKE_FAILDEX": str(fake)}
    done = subprocess.run(
        ["sh", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, check=True
    )
    return home, env, done.stdout


def _printed(out: str, words: str) -> str:
    """The command line install.sh printed with these words in it, as the reader copies it."""
    (line,) = [line for line in out.splitlines() if words in line]
    return line.strip()


def test_install_sh_installs_uv_without_touching_shell_files(tmp_path):
    """uv's installer runs with UV_NO_MODIFY_PATH=1: no shell file changes."""
    found = _fresh_install(tmp_path)
    if found is None:
        return
    home, _, out = found
    assert (home / "seen").read_text().strip() == "UV_NO_MODIFY_PATH=1"
    assert (home / ".profile").read_text(encoding="utf-8") == "# mine\n"
    assert sorted(p.name for p in home.iterdir()) == [".local", ".profile", "seen"]
    assert "Try it:" not in out and "not on your PATH" in out


def test_the_printed_path_commands_run_as_printed(tmp_path):
    """Review S2: the 'uv tool update-shell' it suggested failed, uv not being on PATH.
    Each line it prints runs as printed, and then faildex runs."""
    import subprocess

    found = _fresh_install(tmp_path)
    if found is None:
        return
    _, env, out = found
    for_now = _printed(out, "export PATH=")
    done = subprocess.run(
        ["sh", "-c", f"{for_now}\nfaildex --version"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0 and done.stdout.strip() == "faildex 0.1.0", (for_now, done)
    for_good = _printed(out, "tool update-shell")
    assert subprocess.run(["sh", "-c", for_good], env=env, check=False).returncode == 0, for_good
    fresh = subprocess.run(
        ["sh", "-c", '. "$HOME/.profile"; faildex --version'],
        env=env, capture_output=True, text=True, check=False,
    )
    assert fresh.stdout.strip() == "faildex 0.1.0"


def test_install_ps1_leaves_path_alone():
    script = (ROOT / "install.ps1").read_text()
    assert '$env:UV_NO_MODIFY_PATH = "1"' in script
    assert "uv tool update-shell |" not in script  # it says how, and does not do it
    # Review S2: a uv it just installed is not on PATH, so it is named by its full path.
    assert "tool update-shell" in script and "$uvCmd" in script
    assert "Then try:" in script


# --- QA1 A04: a cache folder faildex cannot write -----------------------------------------


def _read_only_cache(tmp_path, monkeypatch):
    import os
    import tempfile

    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        return None  # chmod does not stop writes there
    cache = tmp_path / "cache"
    cache.mkdir()
    cache.chmod(0o555)
    spare = tmp_path / "tmp"
    spare.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setattr(tempfile, "tempdir", str(spare))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FAILDEX_STORE", raising=False)
    return spare


def test_demo_and_check_run_when_the_cache_folder_is_read_only(tmp_path, monkeypatch, capsys):
    spare = _read_only_cache(tmp_path, monkeypatch)
    if spare is None:
        return
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    try:
        assert main(["demo"]) == 0
        assert "faildex: `git status` failed with" in capsys.readouterr().out
        assert main(["check", "git status"]) == 0
        assert "When `git status` fails" in capsys.readouterr().out
        assert main(["rules", "--top", "1"]) == 0
        assert capsys.readouterr().out.startswith("Public demo logs (built-in)")
    finally:
        (tmp_path / "cache").chmod(0o755)
    assert any(p.name.startswith("faildex") for p in spare.iterdir())


def test_no_writable_cache_anywhere_is_one_line(tmp_path, monkeypatch, capsys):
    spare = _read_only_cache(tmp_path, monkeypatch)
    if spare is None:
        return
    spare.chmod(0o555)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    try:
        assert main(["demo"]) == 1
        out = capsys.readouterr().out
        assert out.startswith("error: ") and "Traceback" not in out and "XDG_CACHE_HOME" in out
    finally:
        (tmp_path / "cache").chmod(0o755)
        spare.chmod(0o755)


def _typed(argv: list[str], lines: list[str], env: dict) -> str:
    """What an interactive shell in a terminal prints when these lines are typed into it,
    as a reader pastes them (a pseudo-terminal: `zsh -i -c` would still read comments)."""
    import pty
    import select
    import time

    pid, fd = pty.fork()
    if pid == 0:  # the child: the shell
        os.execvpe(argv[0], argv, {**env, "PS1": "$ ", "PROMPT": "$ ", "TERM": "dumb"})
    out = b""

    def read(seconds):
        nonlocal out
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([fd], [], [], 0.1)
            if ready:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    return

    read(1.0)
    for line in lines:
        os.write(fd, (line + "\n").encode())
        read(1.5)
    os.write(fd, b"exit\n")
    read(0.5)
    os.waitpid(pid, 0)
    return out.decode(errors="replace")


@pytest.mark.parametrize(
    "argv",
    [["sh"], ["bash", "--norc", "--noprofile", "-i"], ["zsh", "-f", "-i"]],
    ids=["sh", "bash-interactive", "zsh-interactive"],
)
def test_each_printed_command_line_runs_as_typed_in_each_shell(tmp_path, argv):
    """Review T2: interactive zsh (macOS's shell) does not read '# ...' as a comment, so
    a command line printed with an explanation after it failed there ('unknown file
    attribute'). Each printed command line runs as typed into each shell; the
    explanations are lines of their own."""
    import shutil

    if os.name == "nt" or not shutil.which(argv[0]):
        pytest.skip(f"no {argv[0]} here")
    found = _fresh_install(tmp_path)
    if found is None:
        return
    _, env, out = found
    import subprocess

    for_now = _printed(out, "export PATH=")
    assert "#" not in for_now, for_now
    said = _typed(argv, [for_now, 'echo "exit=$?"', "faildex --version"], env)
    assert "exit=0" in said and "faildex 0.1.0" in said, (argv, for_now, said)
    for_good = _printed(out, "tool update-shell")
    assert "#" not in for_good, for_good
    said = _typed(argv, [for_good, 'echo "exit=$?"'], env)
    assert "exit=0" in said, (argv, for_good, said)
    new_terminal = subprocess.run(  # as the line before it says: then open a new terminal
        ["sh", "-c", '. "$HOME/.profile"; faildex --version'], env=env,
        capture_output=True, text=True, check=False,
    )
    assert new_terminal.stdout.strip() == "faildex 0.1.0"


@pytest.mark.parametrize(
    "argv",
    [["sh"], ["bash", "--norc", "--noprofile", "-i"], ["zsh", "-f", "-i"]],
    ids=["sh", "bash-interactive", "zsh-interactive"],
)
def test_every_command_line_the_installer_prints_runs_as_typed(tmp_path, argv):
    """A20-2: the examples after the install ('faildex demo # ...') kept their comments;
    pasted into an interactive zsh, the comment reached faildex as arguments (exit 2) or
    broke the line ('ingest ... (stays on your machine)'). Every indented command line it
    prints now runs as typed, in each shell, once faildex is on PATH."""
    import shutil

    if os.name == "nt" or not shutil.which(argv[0]):
        pytest.skip(f"no {argv[0]} here")
    found = _fresh_install(tmp_path)
    if found is None:
        return
    _, env, out = found
    commands = [line.strip() for line in out.splitlines() if line.startswith("  ")]
    assert len(commands) >= 5 and any(c.startswith("faildex demo") for c in commands)
    put_on_path = _printed(out, "export PATH=")
    for command in commands:
        assert "#" not in command, command
        said = _typed(argv, [put_on_path, command, 'echo "exit=$?"'], env)
        assert said.count("exit=0") >= 1 and "unexpected arguments" not in said, (
            argv, command, said,
        )


def test_install_ps1_prints_no_comment_after_a_command():
    """A20-2: the same for install.ps1's examples (PowerShell reads '#' as a comment, but a
    reader may paste them into another shell, and the two installers say the same)."""
    script = (ROOT / "install.ps1").read_text()
    shown = [line for line in script.splitlines() if line.strip().startswith('Write-Host "  ')]
    assert shown and all("#" not in line for line in shown), shown


def test_readme_install_command_lines_carry_no_comment():
    """A20-2 and review 1 of PR #63 (P2-1): every `faildex` and `cd` line, and the install
    lines, in the READMEs' shell blocks holds the command only (`make` lines may explain)."""
    for name in ("README.md", "README.ko.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        inside = False
        for line in text.splitlines():
            if line.startswith("```"):
                inside = line.strip() in ("```bash", "```sh")
                continue
            if not inside:
                continue
            if line.startswith(("curl -fsSL", "uv tool install ", "faildex ", "cd ")):
                assert "#" not in line, (name, line)
