<#
  Smoke после обновления движка: игра поднимается, мост подключается.

  Проверяет не «процесс жив», а четыре маркера в log.txt, которые означают,
  что мост реально работает: enabled, connected, hello_ack, snapshot.
  Без них «игра запустилась» ничего не говорит — так уже было, когда событие
  уходило раньше снимка и режиссёр отклонял адресацию.

    .\tools\dev\update-upstream-smoke.ps1 -Sec 60
#>
[CmdletBinding()]
param(
  [string]$Root     = "$env:USERPROFILE\gothic-ai-dev",
  [string]$BuildDir = '',
  [string]$Game     = '',
  [int]   $Sec      = 60,
  [int]   $Port     = 8781
)
$ErrorActionPreference = 'Stop'
if(-not $BuildDir) { $BuildDir = Join-Path $Root 'OpenGothic-build2' }
if(-not $Game)     { $Game     = Join-Path $Root 'g2-g1mod-ru' }

$exeDir = Join-Path $BuildDir 'opengothic'
$exe    = Join-Path $exeDir 'Gothic2Notr.exe'
$log    = Join-Path $exeDir 'log.txt'
$ready  = Join-Path $Root 'dev\ready-upgrade.json'
$repo   = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if(-not (Test-Path $exe)) { Write-Host "нет $exe" -ForegroundColor Red; exit 1 }
New-Item -ItemType Directory -Path (Split-Path $ready -Parent) -Force | Out-Null
Remove-Item $ready -Force -ErrorAction SilentlyContinue
if(Test-Path $log) { Remove-Item $log -Force -ErrorAction SilentlyContinue }

# Мост на отдельном порту: не мешаем тому, что уже запущен у игрока.
$bridge = Start-Process -FilePath 'python' -ArgumentList @(
  '-m','ai_director','serve','--fake','--host','127.0.0.1','--port',"$Port"
) -WorkingDirectory $repo -PassThru -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $Root 'dev\bridge-smoke.out') `
  -RedirectStandardError  (Join-Path $Root 'dev\bridge-smoke.err')

try {
  # Готовность моста — порт, а не sleep.
  $ok = $false
  for($i=0; $i -lt 100; $i++) {
    try { $r = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$Port/health" -TimeoutSec 1
          if($r.StatusCode -eq 200) { $ok = $true; break } } catch { }
    Start-Sleep -Milliseconds 200
  }
  if(-not $ok) { Write-Host 'мост не поднялся' -ForegroundColor Red; exit 1 }

  $argv = @('-g', $Game, "-game:$Game\System\Port.ini", '-window', '-nomenu',
            '-bridge', "127.0.0.1:$Port", '-devready', $ready, '-devexit', "$Sec", '-w', 'WORLD.ZEN')
  Write-Host ("запуск: " + ($argv -join ' '))
  # Без ожидания выхода: GUI не должен наследовать pipe (это вешало мост).
  Start-Process -FilePath $exe -ArgumentList $argv -WorkingDirectory $exeDir | Out-Null

  $t0 = Get-Date
  while(((Get-Date) - $t0).TotalSeconds -lt ($Sec + 30)) {
    if((Test-Path $ready) -and (Test-Path $log)) { break }
    Start-Sleep -Milliseconds 300
  }
  Start-Sleep -Seconds 3   # дать мосту обменяться кадрами

  if(-not (Test-Path $log)) { Write-Host 'log.txt не появился' -ForegroundColor Red; exit 1 }
  $tail = Get-Content $log -Tail 400

  $checks = [ordered]@{
    'bridge enabled'   = '[bridge] enabled'
    'bridge connected' = '[bridge] connected'
    'hello_ack'        = '[bridge] hello_ack'
    'snapshot'         = '[bridge] snapshot #'
  }
  $fail = 0
  foreach($k in $checks.Keys) {
    $hit = ($tail | Select-String -SimpleMatch $checks[$k] -Quiet)
    if($hit) { Write-Host ("  ok   " + $k) -ForegroundColor Green }
    else     { Write-Host ("  НЕТ  " + $k) -ForegroundColor Red; $fail++ }
  }
  if($fail -gt 0) {
    Write-Host '--- хвост log.txt ---' -ForegroundColor Yellow
    $tail | Select-Object -Last 40 | ForEach-Object { Write-Host $_ }
    exit 1
  }
  Get-Process -Name Gothic2Notr -ErrorAction SilentlyContinue | Stop-Process -Force
  Write-Host 'smoke пройден' -ForegroundColor Green
  exit 0
}
finally {
  if($bridge -and -not $bridge.HasExited) { Stop-Process -Id $bridge.Id -Force -ErrorAction SilentlyContinue }
}
