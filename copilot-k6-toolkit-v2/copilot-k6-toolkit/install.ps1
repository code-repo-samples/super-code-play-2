<#
 One installer for the whole toolkit (Windows 11, user level).
   .\install.ps1               install / update
   .\install.ps1 -WhatIf       preview only
   .\install.ps1 -WithGcp      also install the Spanner client library
   .\install.ps1 -SkipPython   copy files only (no venv / pip)
  .\install.ps1 -NoMcp        no MCP: copy files only, no venv/pip/mcp.json; Copilot runs server\cli.py (stdlib Python)
   .\install.ps1 -Uninstall    remove what this package installed
 Your edited files under server\config are never overwritten (an updated default is written as *.new).
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
  [switch]$Uninstall, [switch]$SkipPython, [switch]$WithGcp, [switch]$NoMcp,
  [string]$Target  = (Join-Path $env:USERPROFILE '.copilot'),
  [string]$WorkDir = (Join-Path $env:USERPROFILE 'k6-workspace')
)
$ErrorActionPreference = 'Stop'
$pkg = $PSScriptRoot
$toolDir = Join-Path $Target 'k6-toolkit'
$serverDir = Join-Path $toolDir 'server'
$venv = Join-Path $toolDir '.venv'
$manifest = Join-Path $Target '.k6-toolkit-manifest.json'
function Rel($p, $root) { $p.Substring($root.Length).TrimStart('\', '/') }

if ($Uninstall) {
  if (-not (Test-Path $manifest)) { Write-Host 'Nothing to uninstall (no manifest found).'; return }
  foreach ($e in (Get-Content $manifest -Raw | ConvertFrom-Json)) {
    $p = Join-Path $Target $e.path
    if (-not (Test-Path $p)) { continue }
    if ($e.keep -and (Get-FileHash $p).Hash -ne $e.hash) { Write-Host "Kept (you edited it): $($e.path)"; continue }
    if ($PSCmdlet.ShouldProcess($p, 'Remove')) { Remove-Item $p -Force }
  }
  if ((Test-Path $venv) -and $PSCmdlet.ShouldProcess($venv, 'Remove virtual environment')) { Remove-Item $venv -Recurse -Force }
  Get-ChildItem $Target -Recurse -Directory -ErrorAction SilentlyContinue | Sort-Object FullName -Descending |
    Where-Object { -not (Get-ChildItem $_.FullName -Force) } | ForEach-Object { Remove-Item $_.FullName -Force }
  if ($PSCmdlet.ShouldProcess($manifest, 'Remove')) { Remove-Item $manifest -Force }
  Write-Host 'Uninstalled. Backups under _backup and your k6 workspace were left in place.'
  return
}

$maps = @(
  @{ Src = (Join-Path $pkg 'content'); Dst = $Target; Server = $false },
  @{ Src = (Join-Path $pkg 'server');  Dst = $serverDir; Server = $true }
)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$entries = @()
foreach ($m in $maps) {
  foreach ($f in Get-ChildItem $m.Src -Recurse -File) {
    $rel = Rel $f.FullName $m.Src
    $dest = Join-Path $m.Dst $rel
    $keep = $m.Server -and ($rel -like 'config\*')
    $hash = (Get-FileHash $f.FullName).Hash
    $entries += [pscustomobject]@{ path = (Rel $dest $Target); keep = $keep; hash = $hash }
    if (Test-Path $dest) {
      if ((Get-FileHash $dest).Hash -eq $hash) { continue }
      if ($keep) {
        if ($PSCmdlet.ShouldProcess("$dest.new", 'Write updated default (your edited file is kept)')) { Copy-Item $f.FullName "$dest.new" -Force }
        continue
      }
      $bk = Join-Path (Join-Path $Target "_backup\$stamp") (Rel $dest $Target)
      if ($PSCmdlet.ShouldProcess($dest, 'Back up existing file')) {
        New-Item -ItemType Directory -Force -Path (Split-Path $bk) | Out-Null
        Copy-Item $dest $bk
      }
    }
    if ($PSCmdlet.ShouldProcess($dest, 'Install')) {
      New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
      Copy-Item $f.FullName $dest -Force
    }
  }
}
if ($PSCmdlet.ShouldProcess($manifest, 'Write manifest')) {
  New-Item -ItemType Directory -Force -Path $Target, $WorkDir | Out-Null
  ConvertTo-Json -InputObject @($entries) | Set-Content $manifest
}

if (-not $SkipPython -and -not $NoMcp) {
  $py = $null
  foreach ($c in @('py', 'python')) { if (Get-Command $c -ErrorAction SilentlyContinue) { $py = $c; break } }
  if (-not $py) { Write-Warning 'Python 3.10+ not found. Install it and re-run (or use -SkipPython).' }
  elseif ($PSCmdlet.ShouldProcess($venv, 'Create virtual environment and install requirements')) {
    $pyArgs = @(); if ($py -eq 'py') { $pyArgs = @('-3') }
    & $py @pyArgs -m venv $venv
    $vpy = Join-Path $venv 'Scripts\python.exe'
    & $vpy -m pip install --quiet --upgrade pip
    & $vpy -m pip install --quiet -r (Join-Path $serverDir 'requirements.txt')
    if ($WithGcp) { & $vpy -m pip install --quiet -r (Join-Path $serverDir 'requirements-gcp.txt') }
  }
}
if (-not (Get-Command k6 -ErrorAction SilentlyContinue)) { Write-Warning 'k6 is not on PATH (needed for run/validate). Install it from https://k6.io.' }

# MCP registration (user level). Only creates the file if it does not exist; never edits an existing one.
$vpy = Join-Path $venv 'Scripts\python.exe'
$doc = @{ servers = @{ 'k6-toolkit' = @{ type = 'stdio'; command = $vpy; args = @((Join-Path $serverDir 'server.py'));
          env = @{ K6_WORKDIR = $WorkDir; GCP_PROJECT = ''; SPANNER_INSTANCE = ''; SPANNER_DATABASE = '' } } } }
$json = $doc | ConvertTo-Json -Depth 8
$mcpCfg = if ($env:APPDATA) { Join-Path $env:APPDATA 'Code\User\mcp.json' }
if ($NoMcp) {
  Write-Host 'No-MCP install: nothing registered in VS Code. /create-k6-script will run server\cli.py from the terminal.'
} elseif (-not (Test-Path $mcpCfg)) {
  if ($PSCmdlet.ShouldProcess($mcpCfg, 'Create user MCP config')) { New-Item -ItemType Directory -Force -Path (Split-Path $mcpCfg) | Out-Null; Set-Content $mcpCfg $json }
  Write-Host "Registered MCP server in $mcpCfg"
} else {
  if ($PSCmdlet.ShouldProcess((Join-Path $toolDir 'mcp-snippet.json'), 'Write MCP snippet')) { Set-Content (Join-Path $toolDir 'mcp-snippet.json') $json }
  Write-Host "You already have $mcpCfg - add the 'k6-toolkit' entry from $toolDir\mcp-snippet.json (not edited automatically)."
}
Write-Host @"

Done. Next:
  1. Edit $serverDir\config\allowed_hosts.txt  (an empty list refuses every k6 run)
  2. Edit $serverDir\config\standard.json      (paths, profiles, naming for your framework)
  3. .\verify.ps1, restart VS Code, use Copilot Agent mode (with MCP: start 'k6-toolkit' from the MCP list).
If instructions/skills are not picked up, add to User settings (names can vary by VS Code version):
  "chat.instructionsFilesLocations": { "~/.copilot/instructions": true }
  "chat.agentSkillsLocations": { "~/.copilot/skills": true }
"@
