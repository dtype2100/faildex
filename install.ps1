# faildex installer for Windows (PowerShell 5.1 or 7).
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/dtype2100/faildex/main/install.ps1 | iex"
#
# What it does: installs uv (https://docs.astral.sh/uv/) if it is missing, with
# UV_NO_MODIFY_PATH=1 so uv's installer leaves your PATH setting alone, then installs the
# `faildex` command with `uv tool install`, and prints the commands that put its folder on
# your PATH, ready to run as printed (uv by its full path when it was just installed).
# Nothing else is changed: not your PATH, not your PowerShell profile.
# It installs from the GitHub archive, so git is not needed.
# Set FAILDEX_SOURCE to install from somewhere else (a folder, a wheel, a git URL).

$ErrorActionPreference = "Stop"
$source = if ($env:FAILDEX_SOURCE) { $env:FAILDEX_SOURCE } else { "https://github.com/dtype2100/faildex/archive/refs/heads/main.zip" }

# PowerShell does not stop on a failing external program, so check each one.
function Fail($what) { Write-Host "faildex: $what failed (exit $LASTEXITCODE); nothing more was changed." -ForegroundColor Red; exit 1 }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "faildex: installing uv first"
    $env:UV_NO_MODIFY_PATH = "1"  # inherited by the installer below: it leaves PATH alone
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    if ($LASTEXITCODE -ne 0) { Fail "installing uv" }
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Fail "finding uv after installing it" }
}

Write-Host "faildex: installing from $source"
uv tool install --force $source
if ($LASTEXITCODE -ne 0) { Fail "uv tool install" }
$bin = uv tool dir --bin
$uvExe = (Get-Command uv).Source
$userPath = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
$folders = $userPath -split ";"
# uv as you can run it after this script: by name if it is on your PATH, else by full path.
$uvCmd = if ($folders -contains (Split-Path $uvExe)) { "uv" } else { "& `"$uvExe`"" }

Write-Host ""
if ($folders -contains $bin) {
    Write-Host "faildex is installed. Open a new terminal and try:"
} else {
    # Each command on a line of its own, nothing after it, so a pasted line is the command.
    Write-Host "faildex: installed in $bin, which is not on your PATH yet."
    Write-Host "For this window only, run:"
    Write-Host "  `$env:Path = `"$bin;`$env:Path`""
    Write-Host "For every new window, run this (it changes your user PATH), then open a new window:"
    Write-Host "  $uvCmd tool update-shell"
    Write-Host ""
    Write-Host "Then try:"
}
# The examples too: what each does on a line of its own, then the command alone.
Write-Host "Rules, the notice after a failure and the numbers, on public logs:"
Write-Host "  faildex demo"
Write-Host "What is known to go wrong with a command:"
Write-Host "  faildex check `"git status`""
