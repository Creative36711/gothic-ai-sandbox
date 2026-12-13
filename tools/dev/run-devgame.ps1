<#
  Запуск игры в «измеримом» режиме — без ожидания «на глазок».

  Требует сборку движка с патчем из engine/integration/APPLY.md:
  ключи -devready / -devsave / -devexit превращают ожидание в событие.

  Пример:
    .\tools\dev\run-devgame.ps1 -DevSave 5 -DevExit 20
    .\tools\dev\run-devgame.ps1 -Teleport OCC_GATE_OUTSIDE -DevExit 90
#>
[CmdletBinding()]
param(
  [string]$Root      = "$env:USERPROFILE\gothic-ai-dev",
  [string]$Game      = '',
  [string]$World     = 'WORLD.ZEN',
  [string]$Teleport  = '',
  [int]   $DevSave   = 0,
  [switch]$LoadQuick,
  [int]   $DevExit   = 0,
  [string[]]$Extra = @(),
  [int]   $TimeoutSec = 240,
  # Оставить игру открытой после прогона: только если человек сам садится за
  # неё. По умолчанию скрипт гасит ровно свой процесс (AGENTS.md).
  [switch]$Keep
)

$exeDir = Join-Path $Root 'OpenGothic-build2\opengothic'
$exe    = Join-Path $exeDir 'Gothic2Notr.exe'
$log    = Join-Path $exeDir 'log.txt'
$ready  = Join-Path $Root 'dev\ready.json'
if(-not $Game) { $Game = Join-Path $Root 'g2-g1mod-ru' }
if(-not (Test-Path (Split-Path $ready -Parent))) { New-Item -ItemType Directory -Path (Split-Path $ready -Parent) -Force | Out-Null }
Remove-Item $ready -Force -ErrorAction SilentlyContinue

Get-Process -Name Gothic2Notr -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if(Test-Path $log) { Remove-Item $log -Force -ErrorAction SilentlyContinue }

$argv = @(
  '-g', "`"$Game`"",
  "-game:`"$Game\System\Port.ini`"",
  '-window', '-nomenu',
  '-devready', "`"$ready`""
)
# -save q грузит save_slot_0.sav из CWD процесса — старт сразу после вступления
if($LoadQuick) { $argv += @('-save','q') } else { $argv += @('-w',$World) }
if($Teleport) { $argv += @('-devtp', $Teleport) }
if($DevSave -gt 0) { $argv += @('-devsave', "$DevSave") }
if($DevExit -gt 0) { $argv += @('-devexit', "$DevExit") }
if($Extra.Count -gt 0) { $argv += $Extra }

$t0 = Get-Date
$p  = Start-Process -FilePath $exe -ArgumentList $argv -WorkingDirectory $exeDir -PassThru
# За собой убираем всегда: и при успехе, и при ошибке, и при Ctrl+C.
# Именно этот PID, а не все Gothic2Notr: чужую копию игры не трогаем.
function Stop-OwnGame {
  if ($Keep) { Write-Output '(-Keep: игру не закрываю)'; return }
  try {
    if (-not $p.HasExited) {
      $p.Kill()
      $p.WaitForExit(15000) | Out-Null
      Write-Output ('игра закрыта: pid=' + $p.Id)
    }
  } catch {
    Write-Output ('игра не закрылась: ' + $_.Exception.Message)
  }
}
trap { Stop-OwnGame; break }
"pid=$($p.Id) argv=$($argv -join ' ')"

$ok = $false
while(((Get-Date) - $t0).TotalSeconds -lt $TimeoutSec) {
  if(Test-Path $ready) {
    $ok = $true
    break
  }
  if($p.HasExited) { break }
  Start-Sleep -Milliseconds 400
}

$sec = [int]((Get-Date) - $t0).TotalSeconds
if($ok) {
  "ready_s=$sec"
  Get-Content $ready -Raw
} else {
  "ready_s=-1 timeout_or_exit (exited=$($p.HasExited))"
}
Stop-OwnGame
