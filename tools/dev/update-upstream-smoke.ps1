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
  $bases = @('C:/Games','C:/Games/Gothic')
  if(Get-PSDrive -Name D -ErrorAction SilentlyContinue) { $bases += 'D:/Gothic' }
  foreach($b in $bases) {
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

if(Get-Process -Name Gothic2Notr -ErrorAction SilentlyContinue) { Write-Host 'игра уже запущена; закройте её перед smoke' -ForegroundColor Red; exit 1 }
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

  # OpenGothic разрешает -game:<имя> как <gpath>/System/<имя>.
  # Абсолютный путь здесь ошибочно ищется ВНУТРИ System, и игра тихо
  # загружается без мода. Передаём только имя Port.ini.
  $argv = @('-g', $Game)
  if(Test-Path $gameIni) { $argv += '-game:Port.ini' }
  $argv += @('-window', '-nomenu', '-bridge', "127.0.0.1:$Port",
             '-devready', $ready, '-devexit', "$Sec", '-w', 'WORLD.ZEN')
  # Каждое значение в кавычках: путь бывает с пробелом (`C:\\Games\\Gothic II`),
  # и без кавычек движок получал `-g C:\\Games\\Gothic` + `II`.
  $quoted = @($argv | ForEach-Object { if($_ -match '\s') { '"' + $_ + '"' } else { $_ } })
  Write-Host ("запуск: " + ($quoted -join ' '))
  # Без ожидания выхода: GUI не должен наследовать pipe (это вешало мост).
  $proc = Start-Process -FilePath $exe -ArgumentList $quoted -WorkingDirectory $exeDir -PassThru

  # Игра держит log.txt открытым на запись, и `Get-Content` (даже с
  # FileShare.ReadWrite) читает пустоту: движок пишет лог с буфером и
  # сбрасывает его при выходе. Проверено на ПК 2026-12-13: файл 3.3 МБ, а
  # чтение во время игры отдавало ноль строк. Поэтому ждём штатного выхода
  # (`-devexit $Sec`), и только потом читаем. Первый запуск мира может
  # занимать до 90 секунд, поэтому к таймеру после загрузки добавляем 150 с.
  # Заодно игру не держим открытой.
  if($proc) {
    if(-not $proc.WaitForExit(($Sec + 150) * 1000)) {
      Write-Host "игра не вышла за $($Sec + 150) с — гашу свой процесс" -ForegroundColor Yellow
      try { $proc.Kill() } catch { }
      Start-Sleep -Seconds 2
    } else {
      Write-Host '  игра вышла штатно'
    }
  }
  # Хвост лога после выхода: файл уже никто не держит.
  $tail = @()
  for($i = 0; $i -lt 20; $i++) {
    try { $tail = Get-Content $log -Tail 400 -ErrorAction Stop; break }
    catch { Start-Sleep -Milliseconds 250 }
  }
  if($tail.Count -eq 0) { Write-Host 'log.txt пуст или не читается' -ForegroundColor Red; exit 1 }

  $checks = [ordered]@{
    'bridge enabled'   = '[bridge] enabled'
    'bridge connected' = '[bridge] connected'
    'hello_ack'        = '[bridge] hello_ack'
    'snapshot'         = '[bridge] snapshot #'
  }
  $fail = 0
  foreach($k in $checks.Keys) {
    # Проверяем весь лог, не только хвост: при загрузке мира игра пишет тысячи
    # строк zspy после рукопожатия, и маркеры моста иначе вытесняются из 400 строк.
    $hit = Select-String -Path $log -SimpleMatch -Pattern $checks[$k] -Quiet
    if($hit) { Write-Host ("  ok   " + $k) -ForegroundColor Green }
    else     { Write-Host ("  НЕТ  " + $k) -ForegroundColor Red; $fail++ }
  }
  if($fail -gt 0) {
    Write-Host '--- хвост log.txt ---' -ForegroundColor Yellow
    $tail | Select-Object -Last 40 | ForEach-Object { Write-Host $_ }
    exit 1
  }
  Write-Host 'smoke пройден' -ForegroundColor Green
  exit 0
}
finally {
  if($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
  if($bridge -and -not $bridge.HasExited) { Stop-Process -Id $bridge.Id -Force -ErrorAction SilentlyContinue }
}
