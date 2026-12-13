<#
  Живой прогон «как у человека»: лаунчер + игра + клавиши + кадр.

  Зачем отдельный скрипт, если есть game_shot.ps1: тот запускает игру сам,
  без моста, и потому ничего не говорит о том, что увидит человек с
  режиссёром. Здесь весь путь человека: `launcher.py play` поднимает мост,
  потом мы жмём то же, что жмёт человек («Новая игра», пропуск пролога),
  ждём маркер мира и снимаем кадр.

  Кадр снимается CopyFromScreen, а не PrintWindow: на Vulkan-окне
  PrintWindow отдаёт белый прямоугольник (проверено). Снимается
  прямоугольник окна, поэтому в полном экране это весь экран.

  Пример:
    .\tools\dev\live_check.ps1 -Name after-fix
    .\tools\dev\live_check.ps1 -Name menu-only -SkipKeys
#>
[CmdletBinding()]
param(
  [string]$Repo      = '',
  [string]$Python    = 'python',
  [string]$OutDir    = '',
  [string]$Name      = 'live',
  [int]   $MenuWait  = 30,     # сколько ждать главное меню
  [int]   $ReadyWait = 150,    # сколько ждать маркер загруженного мира
  [int]   $HintWait  = 7,      # подсказка печатается через 4 с после мира
  [string]$PlayArgs = '',        # доп. аргументы лаунчеру, например '--save-after 50'
  [switch]$SkipKeys,
  [switch]$Window,              # оконный режим (для сравнения «курсор виден»)
  # Оставить игру и мост открытыми: только когда человек сам смотрит результат.
  # По умолчанию прогон убирает за собой (AGENTS.md).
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
  Write-Output ("{0} {1}x{2} {3} bytes" -f $path, $w, $ht, (Get-Item $path).Length)
}

function Get-GothicPath {
  $cfg = Get-Content (Join-Path $Repo 'launcher/config.json') -Raw | ConvertFrom-Json
  return $cfg.game.opengothic_path
}

# За собой убираем всегда (AGENTS.md): и при успехе, и при ошибке, и при Ctrl+C.
# До этой правки прогон оставлял игру открытой и мост на порту 8770 — человек
# получал закрытый чат, а следующий прогон падал на «порт занят».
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
    foreach ($c in (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue)) {
      if ($c.OwningProcess) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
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

# 1. Игра могла остаться от прошлого прогона: тогда окно чужое, а мост занят.
Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 800

# 2. Запуск через лаунчер: маркер мира и мост — его работа, не наша.
$args = @('launcher/launcher.py', 'play', '--detach', '--fresh', '--timeout', '5')
if ($Window) { $args += '--window' }
if ($PlayArgs) { $args += $PlayArgs.Split(' ') }
$env:PYTHONUTF8 = '1'
$out = & $Python @args 2>&1
$out | ForEach-Object { $_.ToString() }
Write-Output ('launcher RC=' + $LASTEXITCODE)
$script:GameStarted = [bool](Get-Process Gothic2Notr -ErrorAction SilentlyContinue)
$script:BridgeStarted = [bool](Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue)

Start-Sleep -Seconds $MenuWait

if (-not $SkipKeys) {
  $p = Get-GameProc
  if (-not $p) { Write-Output 'игра не запустилась'; exit 1 }
  [LiveWin]::Focus([IntPtr]$p.MainWindowHandle)
  Start-Sleep -Milliseconds 700
  # «Новая игра» в меню — первый пункт, Enter его и нажимает; следом
  # пробел пропускает пролог (подсказка самого движка).
  [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
  Start-Sleep -Seconds 4
  [System.Windows.Forms.SendKeys]::SendWait(' ')
  Start-Sleep -Seconds 3
  [System.Windows.Forms.SendKeys]::SendWait(' ')
  Write-Output 'клавиши: ENTER, SPACE, SPACE'
}

# 3. Маркер пишет движок после загрузки мира — ждём именно его.
$ready = Join-Path $Repo '.cache/dev/ready.json'
$deadline = (Get-Date).AddSeconds($ReadyWait)
while ((Get-Date) -lt $deadline) {
  if (Test-Path $ready) { break }
  Start-Sleep -Milliseconds 500
}
$worldOk = Test-Path $ready
Write-Output ('ready.json: ' + $worldOk)

Start-Sleep -Seconds $HintWait
Save-Screen "$Name-world.png"

# 4. Лог движка — единственное место, где видно, дошёл ли кадр до моста.
$log = Join-Path (Get-GothicPath) 'log.txt'
if (Test-Path $log) {
  Write-Output '--- log: bridge ---'
  # Игра держит log.txt открытым на запись: Get-Content падает с «used by
  # another process». Читаем с FileShare.ReadWrite — проверять лог нужно
  # именно на живой игре, а не после её закрытия.
  try {
    $fs = [System.IO.File]::Open($log, 'Open', 'Read', 'ReadWrite')
    $sr = New-Object System.IO.StreamReader($fs)
    $lines = @()
    while (-not $sr.EndOfStream) { $lines += $sr.ReadLine() }
    $sr.Close(); $fs.Close()
    $lines | Select-String -Pattern '\[bridge\]' | Select-Object -Last 15 | ForEach-Object { $_.Line }
    if ($lines -match 'hint: подсказка') { Write-Output 'hint: НАПЕЧАТАНА' } else { Write-Output 'hint: не найдена' }
  } catch {
    Write-Output ('log read failed: ' + $_.Exception.Message)
  }
}
}
finally {
  Stop-OwnRuns
  # Считаем до подстановки в строку — иначе печать может соврать про «игра=1».
  $leftGame   = @(Get-Process Gothic2Notr -ErrorAction SilentlyContinue).Count
  $leftBridge = @(Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue).Count
  Write-Output ('после прогона: игра=' + $leftGame + ', порт 8770=' + $leftBridge)
}
