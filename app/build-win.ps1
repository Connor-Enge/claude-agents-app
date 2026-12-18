# Build the Agents desktop app for Windows (Agents.exe) from this folder and install it.
# Run on a Windows PC, in PowerShell (install.ps1 runs it for you):
#
#   powershell -ExecutionPolicy Bypass -File .\build-win.ps1                 build and install to %LOCALAPPDATA%\Programs\Agents
#   powershell -ExecutionPolicy Bypass -File .\build-win.ps1 -BuildOnly      build into dist\ and leave the installed app alone
#   ... -Dest "D:\Apps\Agents"                                                install somewhere else
#
# Needs Node.js 22.5 or newer on Windows (winget install OpenJS.NodeJS.LTS). The first run downloads Electron.
param(
  [string]$Dest = (Join-Path $env:LOCALAPPDATA "Programs\Agents"),
  [switch]$BuildOnly
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue   # set by some editor terminals; it makes Electron run as plain Node

function Say($text) { Write-Host $text }
function Fail($text) { Write-Host ""; Write-Host $text -ForegroundColor Yellow; exit 1 }

# ------------------------------------------------------------------ Node.js
$node = Get-Command node.exe -ErrorAction SilentlyContinue
if (-not $node) {
  Fail "Node.js is missing on Windows (it is needed to build the app).`n  1. Run:  winget install OpenJS.NodeJS.LTS`n  2. Close this PowerShell window and open a new one.`n  3. Run the installer again."
}
$ver = (& node.exe -p "process.versions.node").Trim()
$parts = $ver.Split(".") | ForEach-Object { [int]$_ }
if ($parts[0] -lt 22 -or ($parts[0] -eq 22 -and $parts[1] -lt 5)) {
  Fail "Node.js $ver is too old; 22.5 or newer is needed.`n  1. Run:  winget upgrade OpenJS.NodeJS.LTS   (or winget install OpenJS.NodeJS.LTS)`n  2. Open a new PowerShell window and run the installer again."
}

# ------------------------------------------------------------------ parts
if (-not (Test-Path "node_modules\electron\dist\electron.exe")) {
  Say "Downloading the desktop app's parts (Electron; a few minutes the first time)..."
  & npm.cmd ci --no-audit --no-fund
  if ($LASTEXITCODE -ne 0) { Fail "Downloading the parts failed (npm ci). Check the internet connection and run this again." }
}
$electron = Join-Path $PSScriptRoot "node_modules\electron\dist\electron.exe"
if (-not (Test-Path $electron)) { Fail "Electron did not download (node_modules\electron\dist\electron.exe is missing). Delete the node_modules folder and run this again." }

# ------------------------------------------------------------------ icon
Say "Drawing the icon..."
# electron.exe is a windowed program, so PowerShell would not wait for it on its own: -Wait makes it.
Start-Process -FilePath $electron -ArgumentList "build\make-icon.js" -Wait -NoNewWindow
Start-Process -FilePath $electron -ArgumentList "build\make-ico.js" -Wait -NoNewWindow
if (-not (Test-Path "build\Agents.ico")) { Fail "Making the icon failed (build\Agents.ico is missing)." }

# ------------------------------------------------------------------ package
$arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
Say "Packaging Agents.exe ($arch)..."
if (Test-Path "dist") { Remove-Item -Recurse -Force "dist" }
# Run the packager with node directly, not through its .cmd shim: cmd.exe would read the | in the patterns below as a pipe.
$packager = Join-Path $PSScriptRoot "node_modules\@electron\packager\bin\electron-packager.mjs"
& node.exe $packager . Agents --platform=win32 --arch=$arch --out=dist --overwrite `
  --icon=build\Agents.ico `
  --app-copyright="Agents app" `
  --win32metadata.ProductName=Agents --win32metadata.FileDescription=Agents --win32metadata.CompanyName="Agents app" `
  "--ignore=^/build($|/)" "--ignore=^/dist($|/)" "--ignore=^/build\.sh$" "--ignore=^/build-win\.ps1$" --prune=true | Out-Null
$built = Join-Path $PSScriptRoot "dist\Agents-win32-$arch"
if (-not (Test-Path (Join-Path $built "Agents.exe"))) { Fail "Packaging failed: dist\Agents-win32-$arch\Agents.exe was not made." }

if ($BuildOnly) { Say "Built $built\Agents.exe"; exit 0 }

# ------------------------------------------------------------------ install (only ever replace our own app)
$exe = Join-Path $Dest "Agents.exe"
if (Test-Path $Dest) {
  if (-not (Test-Path $exe) -or (Get-Item $exe).VersionInfo.ProductName -ne "Agents") {
    Fail "$Dest exists and is not this Agents app; not replacing it. Pick another folder with -Dest."
  }
}
$running = Get-Process -Name Agents -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($Dest, [StringComparison]::OrdinalIgnoreCase) }
if ($running) {
  Say "Closing the Agents app so it can be replaced (your agents keep running inside WSL)..."
  $running | Stop-Process -Force
  Start-Sleep -Seconds 2
}
if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
New-Item -ItemType Directory -Force -Path (Split-Path $Dest) | Out-Null
Copy-Item -Recurse -Path $built -Destination $Dest
Say "Installed $exe"
exit 0
