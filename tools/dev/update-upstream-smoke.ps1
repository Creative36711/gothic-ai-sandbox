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

# Где игра. Раньше здесь стоял жёсткий `$Root\g2-g1mod-ru`, а на машине игры
# лежат в `C:/Games` — smoke падал с «Invalid gothic path» уже после успешной
# сборки, и это читалось как «сборка сломана». Ищем по признаку: каталог с
# `Data/Worlds.vdf`. Тот же список, что в `launcher/launcher.py`.
function Find-Game([string]$RootDir) {
  $cands = @()
  if($Game) { $cands += $Game }
  foreach($n in 'g2-g1mod-ru','g2-g1mod','Gothic II','Gothic2') {
    $cands += (Join-Path $RootDir $n)
  }
  foreach($b in 'C:/Games','C:/Games/Gothic','D:/Gothic') {
    foreach($n in 'Gothic II','Gothic','Gothic2','g2-g1mod-ru') { $cands += (Join-Path $b $n) }
  }
  foreach($c in $cands) {
    if($c -and (Test-Path (Join-Path $c 'Data\Worlds.vdf'))) { return (Resolve-Path $c).Path }
  }
  return ''
}
if(-not $Game) {
  $Game = Find-Game $Root
  if(-not $Game) {
    Write-Host 'не нашёл игру: нужен каталог с Data\Worlds.vdf' -ForegroundColor Red
    Write-Host '  искал: -Game, ' -NoNewline
    Write-Host "$Root\g2-g1mod-ru, C:/Games/Gothic II, C:/Games/Gothic" -ForegroundColor Yellow
    Write-Host '  укажи явно: -Game "C:/Games/Gothic II"'
    exit 1
  }
  Write-Host "игра: $Game"
}
$gameIni = Join-Path $Game 'System\Port.ini'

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

  # `-game:` с несуществующим Port.ini даёт «Invalid gothic path» — проверяем
  # файл, а не верим в путь.
  $argv = @('-g', $Game)
  if(Test-Path $gameIni) { $argv += "-game:$gameIni" }
  $argv += @('-window', '-nomenu', '-bridge', "127.0.0.1:$Port",
             '-devready', $ready, '-devexit', "$Sec", '-w', 'WORLD.ZEN')
  # Каждое значение в кавычках: путь бывает с пробелом (`C:\\Games\\Gothic II`),
  # и без кавычек движок получал `-g C:\\Games\\Gothic` + `II`.
  $quoted = @($argv | ForEach-Object { if($_ -match '\s') { '"' + $_ + '"' } else { $_ } })
  Write-Host ("запуск: " + ($quoted -join ' '))
  # Без ожидания выхода: GUI не должен наследовать pipe (это вешало мост).
  Start-Process -FilePath $exe -ArgumentList $quoted -WorkingDirectory $exeDir | Out-Null

  # Игра пишет log.txt и держит его открытым: обычный `Get-Content` в этот
  # момент падает с IOException «файл занят». Читаем через FileShare.ReadWrite.
  function Read-Log([string]$path, [int]$tailLines = 400) {
    for($i = 0; $i -lt 20; $i++) {
      try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open,
                                     [System.IO.FileAccess]::Read,
                                     [System.IO.FileShare]::ReadWrite)
        try {
          $sr  = New-Object System.IO.StreamReader($fs)
          $all = $sr.ReadToEnd()
        } finally { $fs.Dispose() }
        $lines = $all -split "`r?`n"
        if($lines.Count -le $tailLines) { return $lines }
        return $lines[($lines.Count - $tailLines)..($lines.Count - 1)]
      } catch {
        Start-Sleep -Milliseconds 250
      }
    }
    return @()
  }

  $t0 = Get-Date
  while(((Get-Date) - $t0).TotalSeconds -lt ($Sec + 30)) {
    if((Test-Path $ready) -and (Test-Path $log)) { break }
    Start-Sleep -Milliseconds 300
  }
  Start-Sleep -Seconds 3   # дать мосту обменяться кадрами

  if(-not (Test-Path $log)) { Write-Host 'log.txt не появился' -ForegroundColor Red; exit 1 }
  $tail = Read-Log $log 400
  if($tail.Count -eq 0) { Write-Host 'log.txt не читается (занят?)' -ForegroundColor Red; exit 1 }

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
