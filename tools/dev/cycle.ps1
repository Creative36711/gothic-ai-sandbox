<#
  Один цикл работы над движком: собрать -> запустить -> дождаться мира ->
  снять кадр -> отчёт. Никаких sleep "на глазок": готовность определяется
  файлом-маркером, который пишет сам движок (-devready).

  Примеры:
    .\tools\dev\cycle.ps1                       # собрать и проверить загрузку
    .\tools\dev\cycle.ps1 -SkipBuild            # только прогон
    .\tools\dev\cycle.ps1 -Teleport OCC_GATE_OUTSIDE -DevSave 8
    .\tools\dev\cycle.ps1 -LoadQuick            # старт с save_slot_0.sav
#>
[CmdletBinding()]
param(
  [string]$Root     = 'C:\Users\Creative\gothic-ai-dev',
  [string]$Game     = '',
  [string]$World    = 'WORLD.ZEN',
  [string]$Teleport = '',
  [int]   $DevSave  = 0,
  [int]   $Seconds  = 0,     # сколько секунд держать игру после готовности
  [switch]$LoadQuick,
  [switch]$SkipBuild,
  [string]$Shot     = 'cycle',
  [string[]]$Extra  = @()
)

$ErrorActionPreference = 'Stop'
$src   = Join-Path $Root 'OpenGothic-upstream'
$build = Join-Path $Root 'OpenGothic-build2'
$exeDir= Join-Path $build 'opengothic'
$exe   = Join-Path $exeDir 'Gothic2Notr.exe'
$dev   = Join-Path $Root 'dev'
$ready = Join-Path $dev 'ready.json'
$shots = Join-Path $Root 'shots'
if(-not $Game) { $Game = Join-Path $Root 'g2-g1mod-ru' }
foreach($d in @($dev, $shots)) { if(-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null } }

function Say($m) { "[cycle] $m" }

# --- 1. сборка ---------------------------------------------------------------
if(-not $SkipBuild) {
  $vc  = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat'
  $bat = Join-Path $Root 'cycle-build.bat'
  $out = Join-Path $build 'buildout.log'
  Remove-Item $out -Force -ErrorAction SilentlyContinue
  $lines = @(
    '@echo off',
    ('call "{0}" >nul 2>&1' -f $vc),
    ('cd /d "{0}"' -f $build),
    ('cmake --build "{0}" --parallel 6 > "{1}" 2>&1' -f $build, $out),
    ('echo EXIT=%ERRORLEVEL% >> "{0}"' -f $out)
  )
  Set-Content -Path $bat -Value $lines -Encoding ASCII
  & $bat
  $tail = (Get-Content $out -ErrorAction SilentlyContinue | Select-Object -Last 4) -join "`n"
  if($tail -notmatch 'EXIT=0') {
    Say 'BUILD FAILED'
    $tail
    exit 1
  }
  Say ('build ok, exe=' + (Get-Item $exe).LastWriteTime.ToString('HH:mm:ss'))
} else {
  Say ('build skipped, exe=' + (Get-Item $exe).LastWriteTime.ToString('HH:mm:ss'))
}

# --- 2. запуск ---------------------------------------------------------------
Get-Process -Name Gothic2Notr -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
Remove-Item $ready -Force -ErrorAction SilentlyContinue

$argv = @('-g', "`"$Game`"", "-game:`"$Game\System\Port.ini`"", '-window', '-nomenu',
          '-devready', "`"$ready`"")
if($LoadQuick)  { $argv += @('-save', 'q') } else { $argv += @('-w', $World) }
if($Teleport)   { $argv += @('-devtp', $Teleport) }
if($DevSave -gt 0) { $argv += @('-devsave', "$DevSave") }
if($Extra.Count -gt 0) { $argv += $Extra }

$t0 = Get-Date
$p  = Start-Process -FilePath $exe -ArgumentList $argv -WorkingDirectory $exeDir -PassThru
$ok = $false
while(((Get-Date) - $t0).TotalSeconds -lt 180) {
  if(Test-Path $ready) { $ok = $true; break }
  if($p.HasExited) { break }
  Start-Sleep -Milliseconds 300
}
$sec = [int]((Get-Date) - $t0).TotalSeconds
if(-not $ok) {
  Say "NOT READY after ${sec}s (exited=$($p.HasExited))"
  $crash = Join-Path $exeDir 'crash.log'
  if(Test-Path $crash) { Say ('crash.log ' + (Get-Item $crash).LastWriteTime.ToString('HH:mm:ss')) }
  exit 1
}
Say "ready in ${sec}s"

# --- 3. состояние мира -------------------------------------------------------
$state = Get-Content $ready -Raw
Say ('state ' + ($state -replace '\s+', ''))

# --- 4. кадр -----------------------------------------------------------------
if($Seconds -gt 0) { Start-Sleep -Seconds $Seconds }
$snap = Join-Path $shots ($Shot + '.png')
try {
  & (Join-Path $dev 'snap.ps1') -Out $snap
} catch {
  Say "snap failed: $_"
}

# --- 5. уборка ---------------------------------------------------------------
if($p -and -not $p.HasExited) { $p.Kill(); Say 'game stopped' }
$crash = Join-Path $exeDir 'crash.log'
if(Test-Path $crash) { Say ('crash.log ' + (Get-Item $crash).LastWriteTime.ToString('HH:mm:ss')) }
