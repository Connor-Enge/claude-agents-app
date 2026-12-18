# Install (or update) the Agents app on a Windows PC.
#
# The engine (server, launcher, tmux, every agent, Claude Code) runs inside WSL 2, Windows' built-in Linux,
# set up here by running this folder's install.sh there. The window you click on is a normal Windows app.
#
# Run in PowerShell, from this folder:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
# Options:
#   -WithData           also put the saved data from data\ in place (only files that are missing)
#   -Distro Ubuntu      which Linux system in WSL to use (default: WSL's default one)
#   -Workshop ~/work    the folder inside WSL your agents work in (default ~/projects; only used the first time)
#   -RestartServer      stop the running server afterwards, so the new code is used (use when updating)
#   -NoApp              set up WSL only; do not build the Windows app
#
# Safe to run again: it never overwrites or deletes your data, and only replaces code and the app.
param(
  [switch]$WithData,
  [string]$Distro = "",
  [string]$Workshop = "~/projects",
  [switch]$RestartServer,
  [switch]$NoApp
)
# "Continue", not "Stop": Windows PowerShell 5 turns any line a Linux command prints on its error stream into a
# stopping error. Every step below checks its own result instead.
$ErrorActionPreference = "Continue"
$Here = $PSScriptRoot
$env:WSL_UTF8 = "1"          # ask wsl.exe for plain text instead of UTF-16
$step = 0
function Step($text) { $script:step++; Write-Host ""; Write-Host "$($script:step). $text" -ForegroundColor Cyan }
function Say($text) { Write-Host "   $text" }
function Stop-With($lines) {
  Write-Host ""
  Write-Host "Stopped. What to do:" -ForegroundColor Yellow
  $n = 0
  foreach ($l in $lines) { $n++; Write-Host "  $n. $l" }
  Write-Host ""
  exit 1
}
function Write-Plain($path, $text) {     # UTF-8 without a BOM: the app and the server read these as JSON
  New-Item -ItemType Directory -Force -Path (Split-Path $path) | Out-Null
  [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}
function Json-Text($s) { '"' + ($s -replace '\\', '\\' -replace '"', '\"') + '"' }

Write-Host "Agents for Windows: installer" -ForegroundColor Cyan
Write-Host "(The Windows side of this app is new and has not yet been tested on a real Windows PC.)"

if ($env:OS -ne "Windows_NT") { Stop-With @("This script is for Windows. On a Mac or in Linux, run ./install.sh instead.") }

# ------------------------------------------------------------------ WSL 2 and a Linux system
Step "Checking for WSL (Windows' built-in Linux)"
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
  Stop-With @(
    "Click Start, type PowerShell, right-click Windows PowerShell and pick 'Run as administrator'.",
    "Type:  wsl --install   and press Enter. It installs WSL and Ubuntu.",
    "Restart the PC when it asks.",
    "Open Ubuntu from the Start menu once, and pick a Linux user name and password (write the password down; you will need it).",
    "Run this installer again.")
}
$listing = (& wsl.exe --list --verbose 2>$null | Out-String) -replace "`0", ""
$systems = @()
foreach ($line in ($listing -split "`r?`n")) {
  $m = [regex]::Match($line, '^\s*(\*?)\s*(\S+)\s+(\S+)\s+(\d)\s*$')
  if ($m.Success -and $m.Groups[2].Value -ne "NAME") {
    $systems += [pscustomobject]@{ Default = ($m.Groups[1].Value -eq "*"); Name = $m.Groups[2].Value; Version = [int]$m.Groups[4].Value }
  }
}
$systems = @($systems | Where-Object { $_.Name -notmatch '^docker-desktop' })
if ($systems.Count -eq 0) {
  Stop-With @(
    "WSL is there, but it has no Linux system yet. In PowerShell, type:  wsl --install -d Ubuntu   and press Enter.",
    "When Ubuntu opens, pick a Linux user name and password (write the password down).",
    "Run this installer again.")
}
if ($Distro) {
  $pick = $systems | Where-Object { $_.Name -eq $Distro } | Select-Object -First 1
  if (-not $pick) { Stop-With @("There is no Linux system called '$Distro' in WSL. These are there: $(($systems | ForEach-Object Name) -join ', ').", "Run again with one of those names after -Distro, or leave -Distro out.") }
} else {
  $pick = $systems | Where-Object { $_.Default } | Select-Object -First 1
  if (-not $pick) { $pick = $systems[0] }
}
$Distro = $pick.Name
if ($pick.Version -ne 2) {
  Stop-With @(
    "'$Distro' runs on WSL 1; this app needs WSL 2. In PowerShell, type:  wsl --set-version $Distro 2   and press Enter (it can take a few minutes).",
    "Run this installer again.")
}
Say "Using '$Distro' (WSL 2)."

# Run a bash command inside that Linux system; returns its exit code. Commands never contain double quotes,
# because Windows PowerShell 5 passes those to programs unreliably.
# Start-Process keeps the Linux command on this window, so it can show progress and ask for a password.
function In-Linux([string]$cmd) {
  $p = Start-Process -FilePath "wsl.exe" -ArgumentList "-d $Distro --cd ~ --exec bash -lc `"$cmd`"" -NoNewWindow -Wait -PassThru
  $p.WaitForExit()
  if ($null -eq $p.ExitCode) { return 1 }
  return [int]$p.ExitCode
}
function From-Linux([string]$cmd) {
  $out = & wsl.exe -d $Distro --cd "~" --exec bash -lc $cmd 2>$null | Out-String
  return ($out -replace "`0", "").Trim()
}
function Bash-Quote([string]$s) { "'" + ($s -replace "'", "'\''") + "'" }

$linuxHome = From-Linux 'printf %s $HOME'
if (-not $linuxHome -or $linuxHome -eq "/root") {
  if ($linuxHome -eq "/root") {
    Stop-With @(
      "'$Distro' logs in as the administrator account (root). The app must run as your own Linux user.",
      "Open $Distro from the Start menu and make a user:  adduser yourname   then:  usermod -aG sudo yourname",
      "In PowerShell, make it the default user:  $Distro config --default-user yourname   (or see https://learn.microsoft.com/windows/wsl/basic-commands)",
      "Run this installer again.")
  }
  Stop-With @("Could not start '$Distro'. Open it once from the Start menu, finish its setup, close it, and run this installer again.")
}
Say "Your Linux home folder is $linuxHome."

# ------------------------------------------------------------------ this folder, as Linux sees it
Step "Checking this folder"
$installSh = Join-Path $Here "install.sh"
if (-not (Test-Path $installSh)) { Stop-With @("install.sh is not next to this script. Run install.ps1 from the agents-app folder.") }
if ([IO.File]::ReadAllText($installSh).Contains("`r")) {
  Stop-With @(
    "The files in this folder have Windows line endings, which Linux scripts cannot run.",
    "If you got the folder with git: run  git config --global core.autocrlf false  then delete the folder and clone it again.",
    "If you downloaded a ZIP: download it again from GitHub (Code, Download ZIP) and unzip it without converting anything.",
    "Run this installer again.")
}
$linuxHere = From-Linux ("wslpath -a " + (Bash-Quote $Here))
if (-not $linuxHere) { Stop-With @("WSL could not see this folder ($Here). Move the folder somewhere under C:\Users\ and run again.") }
Say "Linux sees this folder as $linuxHere."

# ------------------------------------------------------------------ what Linux needs
Step "Checking Python, tmux and Claude Code inside $Distro"
$needApt = @()
if ((In-Linux "command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'") -ne 0) { $needApt += "python3" }
if ((In-Linux "command -v tmux >/dev/null") -ne 0) { $needApt += "tmux" }
if ((In-Linux "command -v curl >/dev/null") -ne 0) { $needApt += "curl" }
if ($needApt.Count -gt 0) {
  Say "Missing inside Linux: $($needApt -join ', ')."
  $ans = Read-Host "   Install them now? Linux will ask for your Linux password (typing shows nothing; that is normal). [Y/n]"
  if ($ans -match '^[nN]') { Stop-With @("Open $Distro and run:  sudo apt update && sudo apt install -y $($needApt -join ' ')", "Run this installer again.") }
  if ((In-Linux ("sudo apt-get update && sudo apt-get install -y " + ($needApt -join " "))) -ne 0) {
    Stop-With @("Installing $($needApt -join ', ') did not work. Open $Distro and run:  sudo apt update && sudo apt install -y $($needApt -join ' ')", "Read what it says; then run this installer again.")
  }
  if ((In-Linux "python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'") -ne 0) {
    Stop-With @("$Distro has a Python older than 3.11 (Ubuntu 22.04 or older). The simplest fix is a newer Ubuntu: in PowerShell type  wsl --install -d Ubuntu-24.04", "Then run this installer again with:  -Distro Ubuntu-24.04")
  }
}
Say "Python 3.11+, tmux and curl are there."

if ((In-Linux 'command -v claude >/dev/null || test -x $HOME/.local/bin/claude') -ne 0) {
  Say "Claude Code is not installed inside Linux yet."
  $ans = Read-Host "   Install Claude Code inside $Distro now? [Y/n]"
  if ($ans -match '^[nN]') { Stop-With @("Open $Distro and run:  curl -fsSL https://claude.ai/install.sh | bash", "Run this installer again.") }
  if ((In-Linux 'curl -fsSL https://claude.ai/install.sh | bash') -ne 0) {
    Stop-With @("Installing Claude Code did not work. Open $Distro and run:  curl -fsSL https://claude.ai/install.sh | bash", "Read what it says; then run this installer again.")
  }
}
Say "Claude Code is installed inside Linux."

# ------------------------------------------------------------------ the engine, inside Linux
Step "Installing the server, the launcher and the manager's tools inside $Distro"
$shArgs = @("--no-app")
if ($WithData) { $shArgs += "--with-data" }
if ($RestartServer) { $shArgs += "--restart-server" }
$wsTarget = $Workshop
if ($wsTarget -match '^[A-Za-z]:\\') { $wsTarget = From-Linux ("wslpath -a " + (Bash-Quote $wsTarget)) }     # a Windows folder: use it through /mnt/c
$shArgs += @("--workshop", $wsTarget)
$quoted = ($shArgs | ForEach-Object { Bash-Quote $_ }) -join " "
# The workshop folder is made only on the first install (when there is no settings file yet), like install.sh uses it.
$wsFolder = if ($wsTarget.StartsWith("~/")) { '$HOME/' + (Bash-Quote $wsTarget.Substring(2)) } else { Bash-Quote $wsTarget }
$cmd = "(test -e `$HOME/.claude/vibe/config.json || mkdir -p $wsFolder) && cd " + (Bash-Quote $linuxHere) + " && bash ./install.sh " + $quoted
if ((In-Linux $cmd) -ne 0) { Stop-With @("install.sh inside $Distro stopped (see its message above). Fix what it says, then run this installer again.") }

# ------------------------------------------------------------------ the Windows app
$appDir = Join-Path $env:LOCALAPPDATA "Programs\Agents"
$exe = Join-Path $appDir "Agents.exe"
$userData = Join-Path $env:APPDATA "Agents"
Write-Plain (Join-Path $userData "wsl.json") ("{`"distro`": " + (Json-Text $Distro) + "}`n")
if (-not $NoApp) {
  Step "Building the Windows app (Agents.exe)"
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Here "app\build-win.ps1") -Dest $appDir
  if ($LASTEXITCODE -ne 0) { Stop-With @("Building the Windows app stopped (see its message above). Fix what it says, then run this installer again.") }
}

# Tell the launcher inside Linux where the Windows app is, so 'vibe ui' there opens it.
$unc = $null
foreach ($root in @("\\wsl.localhost\$Distro", "\\wsl$\$Distro")) {
  $try = $root + ($linuxHome -replace '/', '\') + "\.claude\vibe"
  if (Test-Path $try) { $unc = $try; break }
}
if ($unc) { Write-Plain (Join-Path $unc "windows-app.json") ("{`"exe`": " + (Json-Text $exe) + "}`n") }
else { Say "(Could not reach the Linux files from Windows, so 'vibe ui' inside Linux will open a browser instead of the app.)" }

if (Test-Path $exe) {
  Step "Adding Agents to the Start menu"
  $lnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Agents.lnk"
  $shell = New-Object -ComObject WScript.Shell
  $s = $shell.CreateShortcut($lnk)
  if ($s.TargetPath -ne $exe) {
    $s.TargetPath = $exe
    $s.WorkingDirectory = $appDir
    $s.IconLocation = "$exe,0"
    $s.Description = "Every Claude Code agent, in one window."
    $s.Save()
    Say "Added: Start menu, Agents."
  } else { Say "Already there." }
}

# ------------------------------------------------------------------ what next
$signedIn = (In-Linux 'test -s $HOME/.claude/.credentials.json || test -n ${ANTHROPIC_API_KEY:+set}') -eq 0
Write-Host ""
Write-Host "Done. What to do next:" -ForegroundColor Green
$n = 0
if (-not $signedIn) {
  $n++; Write-Host "  $n. Sign in to Claude inside Linux: click Start, open '$Distro', type  claude  and press Enter, then follow the sign-in steps in the browser. Type /exit when it is done."
}
$n++; Write-Host "  $n. Open Agents: click Start and type Agents. The window says 'Starting Agents' for up to half a minute the first time while Linux starts."
$n++; Write-Host "  $n. Windows may ask to allow notifications from Agents. Say yes if you want alerts."
$n++; Write-Host "  $n. Click 'New agent', pick a folder and a starter. Your agents' folders are inside Linux ($Workshop)."
Write-Host ""
Write-Host "Your data lives inside Linux, in $linuxHome/.claude/vibe (in File Explorer: Linux, $Distro, home)."
Write-Host "Closing the window keeps Agents in the tray (bottom right, by the clock). To quit: right-click its tray icon, Quit."
