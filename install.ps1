# faildex installer for Windows (PowerShell 5.1 or 7).
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/dtype2100/faildex/main/install.ps1 | iex"
#
# What it does: installs uv (https://docs.astral.sh/uv/) if it is missing, with
# UV_NO_MODIFY_PATH=1 so uv's installer leaves your PATH setting alone, then installs the
# `faildex` command with `uv tool install`, and says how to put its folder on your PATH.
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
$userPath = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
if (-not (($userPath -split ";") -contains $bin)) {
    Write-Host "faildex: add $bin to your PATH (or run: uv tool update-shell, which changes your user PATH), then open a new terminal"
    Write-Host "         for this window only: `$env:Path = `"$bin;`$env:Path`""
}

Write-Host ""
Write-Host "faildex is installed. Once it is on your PATH, open a new terminal and try:"
Write-Host "  faildex demo                 # rules, a notice after a failure and the numbers, on public logs"
Write-Host "  faildex check `"git status`"   # what is known to go wrong with a command"
