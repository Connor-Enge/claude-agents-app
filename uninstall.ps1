# Remove the Agents app from a Windows PC.
#
#   powershell -ExecutionPolicy Bypass -File .\uninstall.ps1          removes the Windows app, its Start-menu entry, and the code
#                                                                     inside WSL; keeps all your data (inside WSL, ~/.claude/vibe)
#   powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 -All     also deletes your data inside WSL (it asks you to type yes)
#   ... -Distro Ubuntu                                                which Linux system in WSL (default: the one install.ps1 used)
#
# WSL, Ubuntu and Claude Code themselves stay installed.
param([switch]$All, [string]$Distro = "")
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$Here = $PSScriptRoot

$appDir = Join-Path $env:LOCALAPPDATA "Programs\Agents"
$exe = Join-Path $appDir "Agents.exe"
$userData = Join-Path $env:APPDATA "Agents"
$lnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Agents.lnk"

if (-not $Distro) {
  try { $Distro = (Get-Content -Raw (Join-Path $userData "wsl.json") | ConvertFrom-Json).distro } catch { $Distro = "" }
}

Write-Host "1. Closing the Agents app"
$running = Get-Process -Name Agents -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($appDir, [StringComparison]::OrdinalIgnoreCase) }
if ($running) { $running | Stop-Process -Force; Start-Sleep -Seconds 2; Write-Host "   Closed." } else { Write-Host "   It was not open." }

Write-Host "2. Removing the Windows app"
if (Test-Path $exe) {
  if ((Get-Item $exe).VersionInfo.ProductName -eq "Agents") { Remove-Item -Recurse -Force $appDir; Write-Host "   Removed $appDir" }
  else { Write-Host "   Left $appDir alone (it is a different program)." }
} else { Write-Host "   It was not installed." }
if (Test-Path $lnk) { Remove-Item -Force $lnk; Write-Host "   Removed the Start-menu entry." }
if (Test-Path $userData) { Remove-Item -Recurse -Force $userData; Write-Host "   Removed the app's window settings ($userData)." }

Write-Host "3. Removing the code inside WSL (this also stops the app's server there)"
$linuxHere = (& wsl.exe @($(if ($Distro) { "-d", $Distro })) --exec wslpath -a $Here 2>$null | Out-String).Trim()
if (-not $linuxHere) {
  Write-Host "   WSL could not be reached; nothing was removed inside it. Later, open Ubuntu and run ./uninstall.sh from this folder."
  exit 1
}
$flag = if ($All) { " --all" } else { "" }
$d = if ($Distro) { "-d $Distro " } else { "" }
$p = Start-Process -FilePath "wsl.exe" -ArgumentList "$d--cd ~ --exec bash -lc `"cd '$($linuxHere -replace "'", "'\''")' && bash ./uninstall.sh$flag`"" -NoNewWindow -Wait -PassThru
$p.WaitForExit()
if ($p.ExitCode -ne 0) { Write-Host "   uninstall.sh stopped (see above)." ; exit 1 }
Write-Host ""
Write-Host "Done. WSL, Ubuntu and Claude Code are still installed; remove them from Windows Settings, Apps, if you no longer want them."
