#!/bin/sh
# Installs faildex: curl -fsSL https://raw.githubusercontent.com/dtype2100/faildex/main/install.sh | sh
#
# What it does, and nothing else:
#   1. installs uv (Astral's Python package manager) if it is missing, into ~/.local/bin,
#      with UV_NO_MODIFY_PATH=1 so uv's installer leaves your shell files alone;
#   2. installs the faildex command with `uv tool install` (uv fetches Python if needed);
#   3. if that folder is not on your PATH, prints the commands that put it there, ready to
#      run as printed (uv by its full path when it was just installed), and how to try it.
# It never edits ~/.profile, ~/.bashrc, ~/.zshrc or any other shell file.
# Read it first: curl -fsSL https://raw.githubusercontent.com/dtype2100/faildex/main/install.sh
set -eu

SOURCE="${FAILDEX_SOURCE:-git+https://github.com/dtype2100/faildex}"

say() { printf '%s\n' "$*"; }

# The PATH you have, before this script adds uv's folder for its own use below.
USER_PATH="$PATH"

if ! command -v uv >/dev/null 2>&1; then
  say "faildex: installing uv first (https://docs.astral.sh/uv/)"
  curl -LsSf https://astral.sh/uv/install.sh | UV_NO_MODIFY_PATH=1 sh
  # uv's installer puts it here; make it usable in this shell.
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
fi

say "faildex: installing from $SOURCE"
uv tool install --force "$SOURCE"

BIN_DIR="$(uv tool dir --bin 2>/dev/null || printf '%s' "$HOME/.local/bin")"
UV_PATH="$(command -v uv)"
# uv as you can run it after this script: by name if it is on your PATH, else by full path.
case ":$USER_PATH:" in
  *":$(dirname "$UV_PATH"):"*) UV_CMD="uv" ;;
  *) UV_CMD="\"$UV_PATH\"" ;;
esac

say ""
case ":$USER_PATH:" in
  *":$BIN_DIR:"*)
    say "Installed. Try it:"
    ;;
  *)
    # Each command on a line of its own, nothing after it: an interactive zsh (macOS's
    # shell) does not read '# ...' as a comment, so a pasted line must hold only the command.
    say "faildex: installed in $BIN_DIR, which is not on your PATH yet."
    say "For this terminal only, run:"
    say "  export PATH=\"$BIN_DIR:\$PATH\""
    say "For every new terminal, run this (it edits your shell files), then open a new terminal:"
    say "  $UV_CMD tool update-shell"
    say ""
    say "Then try:"
    ;;
esac
# The examples too: what each does on a line of its own, then the command alone.
say "Rules, the notice after a failure and the numbers, on public logs:"
say "  faildex demo"
say "What is known to go wrong with a command:"
say "  faildex check \"git status\""
say "Index your own Claude Code logs (they stay on your machine):"
say "  faildex ingest --claude ~/.claude/projects"
