<#
  Живая проверка ввода «как у игрока»: набор текста, Esc, инвентарь.

  Чем отличается от live_check.ps1: тот доводит до мира и снимает один кадр,
  здесь гоняем сценарии самих жалоб:
    -Phase type  поле открыто (holdinput) -> печатаем + лихие клавиши ->
                 кадр (в поле текст, инвентаря/журнала/меню НЕТ) ->
                 Enter -> кадр (поле пусто/закрыто, реплика в журнале) ->
                 поле закрыто -> клавиша I -> кадр (инвентарь ОТКРЫЛСЯ:
                 обычное управление игрока живо).
    -Phase esc   поле открыто -> Esc -> кадр (поле закрылось, ГЛАВНОЕ МЕНЮ
                 не открылось) -> Esc второй (диалог ещё жив по таймерам ->
                 наш хук, меню опять нет) -> пауза 8 с -> Esc третий
                 (разговор кончился -> меню ОТКРЫВАЕТСЯ: штатное поведение).

  Кадры CopyFromScreen по прямоугольнику окна (PrintWindow на Vulkan даёт
  белый прямоугольник — проверено). Файлы лежат в OutDir, отдаются в канал
  отдельным шагом pull.

  Пример:
    .\tools\dev\input_check.ps1 -Name fixv2 -Phase type
    .\tools\dev\input_check.ps1 -Name fixv2 -Phase esc
#>
[CmdletBinding()]
param(
  [string]$Repo      = '',
  [string]$Python    = 'python',
  [string]$OutDir    = '',
  [string]$Name      = 'input',
  [ValidateSet('type','esc')][string]$Phase = 'type',
  [int]   $ReadyWait = 150,
  [int]   $FieldWait = 9,      # holdinput открывает поле через 6 с после мира
  [switch]$Window,
  # Оставить игру и мост открытыми после прогона. Только для случая, когда
  # человек сам смотрит результат: по умолчанию скрипт за собой убирает
  # (AGENTS.md, правило про игру на компьютере).
  [switch]$Keep
)

$ErrorActionPreference = 'Stop'
if(-not $Repo) { $Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path }
if(-not $OutDir) { $OutDir = Join-Path $env:USERPROFILE 'gothic-ai-dev\shots' }
. (Join-Path $PSScriptRoot 'enable-dpi.ps1')
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

if (-not ('LiveWin' -as [type])) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class LiveWin {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, IntPtr extra);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  // Alt снимает запрет Windows менять активное окно из фонового процесса.
  public static void Focus(IntPtr h) {
    keybd_event(0x12, 0, 0, IntPtr.Zero);
    keybd_event(0x12, 0, 2, IntPtr.Zero);
    BringWindowToTop(h);
    SetForegroundWindow(h);
  }
}
"@
}

function Get-GameProc {
  $all = @(Get-Process Gothic2Notr -ErrorAction SilentlyContinue)
  if ($all.Count -eq 0) { return $null }
  $all[0].Refresh()
  return $all[0]
}

function Save-Screen([string]$file) {
  $p = Get-GameProc
  if (-not $p) { Write-Output 'нет процесса игры'; return }
  $h = [IntPtr]$p.MainWindowHandle
  if ($h -eq [IntPtr]::Zero) { Write-Output 'нет окна'; return }
  [LiveWin]::Focus($h)
  Start-Sleep -Milliseconds 800

  $r = New-Object LiveWin+RECT
  [void][LiveWin]::GetWindowRect($h, [ref]$r)
  $w = $r.Right - $r.Left
  $ht = $r.Bottom - $r.Top
  if ($w -le 0 -or $ht -le 0) { Write-Output "плохой прямоугольник ${w}x${ht}"; return }

  New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
  $path = Join-Path $OutDir $file
  $bmp = New-Object System.Drawing.Bitmap $w, $ht
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size $w, $ht))
  $g.Dispose()
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $bmp.Dispose()
  Write-Output ("кадр {0} {1}x{2} {3} байт" -f $file, $w, $ht, (Get-Item $path).Length)
}

function Send-Keys([string]$keys, [int]$pauseMs = 400) {
  $p = Get-GameProc
  if (-not $p) { Write-Output 'нет процесса игры для клавиш'; return }
  [LiveWin]::Focus([IntPtr]$p.MainWindowHandle)
  Start-Sleep -Milliseconds 600
  [System.Windows.Forms.SendKeys]::SendWait($keys)
  Start-Sleep -Milliseconds $pauseMs
  Write-Output ("клавиши: {0}" -f $keys)
}

function Dump-BridgeLog {
  $cfgPath = Join-Path $Repo 'launcher/config.json'
  if (-not (Test-Path $cfgPath)) { return }
  $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
  $log = Join-Path $cfg.game.opengothic_path 'log.txt'
  if (-not (Test-Path $log)) { Write-Output 'log.txt не найден'; return }
  try {
    $fs = [System.IO.File]::Open($log, 'Open', 'Read', 'ReadWrite')
    $sr = New-Object System.IO.StreamReader($fs)
    $lines = @()
    while (-not $sr.EndOfStream) { $lines += $sr.ReadLine() }
    $sr.Close(); $fs.Close()
    Write-Output '--- log [bridge] (последние 25) ---'
    $lines | Select-String -Pattern '\[bridge\]' | Select-Object -Last 25 | ForEach-Object { $_.Line }
  } catch {
    Write-Output ('log read failed: ' + $_.Exception.Message)
  }
}

# За собой убираем всегда: и при успехе, и при ошибке, и при Ctrl+C.
# Раньше игра и мост оставались жить после прогона — человек получал закрытый
# чат, музыку и работающий порт 8770, а следующий прогон падал на «порт занят».
$script:GameStarted = $false
$script:BridgeStarted = $false
function Stop-OwnRuns {
  if ($Keep) {
    Write-Output '(-Keep: игру и мост не закрываю — человек смотрит результат)'
    return
  }
  if ($script:GameStarted) {
    Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    # Процесс исчезает не мгновенно: Stop-Process только отправляет остановку.
    # Без ожидания отчёт печатал «игра=1» про уже закрытую игру — и по этому
    # отчёту нельзя было понять, убрал ли прогон за собой.
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline -and @(Get-Process Gothic2Notr -ErrorAction SilentlyContinue).Count -gt 0) {
      Start-Sleep -Milliseconds 200
    }
    Write-Output 'игра закрыта'
  }
  if ($script:BridgeStarted) {
    # Мост держит порт 8770: без этого следующий прогон скажет «порт занят».
    $conn = Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conn) {
      if ($c.OwningProcess) {
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
      }
    }
    $deadline2 = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline2 -and @(Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue).Count -gt 0) {
      Start-Sleep -Milliseconds 200
    }
    Write-Output 'мост остановлен'
  }
}
trap { Stop-OwnRuns; break }
try {

# --- запуск -----------------------------------------------------------------
Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 800

$playArgs = @('launcher/launcher.py', 'play', '--detach', '--fresh', '--hold-input', '--fake')
# В Esc-фазе держим рядом настоящую строку журнала: этот путь раньше не
# покрывался, хотя именно «строка + поле» видны на проблемном скриншоте.
if ($Phase -eq 'esc') { $playArgs += '--test-line' }
if ($Window) { $playArgs += '--window' }
$env:PYTHONUTF8 = '1'
$out = & $Python @playArgs 2>&1
$out | ForEach-Object { $_.ToString() }
Write-Output ('launcher RC=' + $LASTEXITCODE)
$script:GameStarted = [bool](Get-Process Gothic2Notr -ErrorAction SilentlyContinue)
$script:BridgeStarted = [bool](Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue)

# Мир: маркер пишет движок после загрузки (как в live_check).
$ready = Join-Path $Repo '.cache/dev/ready.json'
$deadline = (Get-Date).AddSeconds($ReadyWait)
while ((Get-Date) -lt $deadline) {
  if (Test-Path $ready) { break }
  Start-Sleep -Milliseconds 500
}
Write-Output ('ready.json: ' + (Test-Path $ready))
if (-not (Test-Path $ready)) { Dump-BridgeLog; exit 1 }

# holdinput: поле открывается через 6 с после появления мира.
Start-Sleep -Seconds $FieldWait
$p = Get-GameProc
if (-not $p) { Write-Output 'игра не запустилась'; exit 1 }
[LiveWin]::Focus([IntPtr]$p.MainWindowHandle)
Start-Sleep -Milliseconds 700

if ($Phase -eq 'type') {
  # 1. Набор + лихие клавиши ПОКА ПОЛЕ ОТКРЫТО. В старой сборке сюда же
  #    уходили инвентарь/журнал/меню — этого быть не должно.
  Send-Keys 'Test123' 500
  Send-Keys 'ij' 700
  Save-Screen "$Name-1-typing.png"

  # 2. Enter: реплика уходит, поле очищается/закрывается.
  Send-Keys '{ENTER}' 1800
  Save-Screen "$Name-2-sent.png"

  # 3. Поле закрыто: обычная игровая клавиша должна работать — игрок
  #    должен открыть инвентарь, когда не печатает.
  Send-Keys 'i' 900
  Save-Screen "$Name-3-inventory.png"
  Send-Keys 'i' 500   # закрыть обратно
}

if ($Phase -eq 'esc') {
  # 1. Поле открыто: Esc закрывает поле, НЕ главное меню.
  Send-Keys '{ESC}' 1200
  Save-Screen "$Name-4-esc-closes.png"

  # 2. Поле закрыто, но разговор ещё жив (таймеры после Esc): наш хук
  #    onWindowKey должен съесть Esc — меню опять не открывается.
  Send-Keys '{ESC}' 1200
  Save-Screen "$Name-5-esc-dialog-live.png"

  # 3. Ждём, пока ни диалога, ни журнала (журнал держится до 30 с): только
  #    тогда Esc штатно открывает меню — проверка, что игра не потеряла
  #    управление совсем. Фиксированная пауза 8 с была неверна: журнал живёт
  #    дольше, и Esc съедался хуком — «меню не открылось» читалось как баг.
  Start-Sleep -Seconds 32
  Send-Keys '{ESC}' 1200
  Save-Screen "$Name-6-menu-after.png"
  Send-Keys '{ESC}' 500   # закрыть меню
}

Dump-BridgeLog
Write-Output ('готово: ' + $Phase)
}
finally {
  Stop-OwnRuns
  # Считаем ДО подстановки в строку: выражение с `|` внутри `'…' + (…)`
  # разбирается PowerShell не так, как читается, и печать врёт про «игра=1»,
  # хотя процесс уже закрыт.
  $leftGame   = @(Get-Process Gothic2Notr -ErrorAction SilentlyContinue).Count
  $leftBridge = @(Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue).Count
  Write-Output ('после прогона: игра=' + $leftGame + ', порт 8770=' + $leftBridge)
}
