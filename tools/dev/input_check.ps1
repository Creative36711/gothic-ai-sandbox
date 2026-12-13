# input_check.ps1 — живая проверка ввода на ПК с игрой (PC2, relay).
# Сценарии фикса v1/v2 (см. docs/PLAYER_INPUT.md, правило 6):
#   type — мир: печатаем в поле, Enter чистит, i не открывает инвентарь, Esc закрывает поле без меню;
#   esc  — диалог: фикс v2: Esc во время ответа ИИ (aiDialogUntilMs) завершает диалог
#          БЕЗ открытия меню; повторный Esc (уже без диалога) открывает меню нормально;
#          поле закрыто → i → инвентарь (положительный контроль).
# Живой ввод: SetForegroundWindow + SendKeys; кадры — PrintWindow (как в live_check).
# Запуск:  powershell -ExecutionPolicy Bypass -File tools\dev\input_check.ps1 -Name fixv2 -Phase type
#          powershell -ExecutionPolicy Bypass -File tools\dev\input_check.ps1 -Name fixv2e -Phase esc
param(
  [string]$Name = 'input',
  [ValidateSet('type','esc')][string]$Phase = 'type',
  [string]$Repo = 'C:\Projects\gothic-ai-sandbox',
  [string]$Python = 'C:\Users\Creative\AppData\Local\Programs\Python\Python312\python.exe',
  [string]$OutDir = 'C:\Users\Creative\gothic-ai-dev\shots'
)
# Continue, а не Stop: stderr нативных команд (python, git) в PS 5.1 при
# Stop становится исключением и роняет шаг — так уже было в relay-задачах.
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
if (-not ('IcWinX' -as [type])) {
Add-Type @'
using System;
using System.Runtime.InteropServices;
public class IcWinX {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint f);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool attach);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
}
'@
}
if (-not ('IcWinZ' -as [type])) {
Add-Type @'
using System;
using System.Runtime.InteropServices;
public class IcWinZ {
  [StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
  [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
}
'@
}

function Get-FocusWindow {
  $fg = [IcWinX]::GetForegroundWindow()
  if ($fg -eq [IntPtr]::Zero) { return $null }
  $pid2 = [uint32]0
  [void][IcWinX]::GetWindowThreadProcessId($fg, [ref]$pid2)
  $p = Get-Process -Id $pid2 -ErrorAction SilentlyContinue
  if ($p -and $p.ProcessName -eq 'Gothic2Notr') { return $p }
  return $null
}

function Focus-GameWindow([IntPtr]$hwnd) {
  [void][IcWinX]::ShowWindow($hwnd, 9)
  if (-not [IcWinX]::SetForegroundWindow($hwnd)) {
    $fg = [IcWinX]::GetForegroundWindow()
    $cur = [IcWinX]::GetCurrentThreadId()
    $other = [uint32]0
    [void][IcWinX]::GetWindowThreadProcessId($fg, [ref]$other)
    if ($other -and $other -ne $cur) {
      [void][IcWinX]::AttachThreadInput($cur, $other, $true)
      [void][IcWinX]::BringWindowToTop($hwnd)
      [void][IcWinX]::SetForegroundWindow($hwnd)
      [void][IcWinX]::AttachThreadInput($cur, $other, $false)
    }
  }
}

function Assert-Window([IntPtr]$hwnd, [int]$N) {
  # Пользователь за ПК: ждём, пока его ввод отпустит на 1.5 с — иначе клики
  # каждый раз возвращают фокус браузеру, и окно игры не закрепить.
  $li = New-Object 'IcWinZ+LASTINPUTINFO'
  $li.cbSize = [uint32][System.Runtime.InteropServices.Marshal]::SizeOf($li)
  for ($w = 0; $w -lt 40; $w++) {
    [void][IcWinZ]::GetLastInputInfo([ref]$li)
    if (([Environment]::TickCount - [int]$li.dwTime) -ge 1500) { break }
    Start-Sleep -Milliseconds 500
  }
  for ($i = 0; $i -lt 50; $i++) {
    if ([IcWinX]::IsWindowVisible($hwnd) -and -not [IcWinX]::IsIconic($hwnd)) {
      if ([IcWinX]::GetForegroundWindow() -eq $hwnd) { return }
    }
    Focus-GameWindow $hwnd
    Start-Sleep -Milliseconds 400
  }
  # Диагностика до throw — иначе мост покажет только текст исключения.
  $gp = Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($gp) {
    $gp.Refresh()
    Write-Output ('game: hwnd=' + $gp.MainWindowHandle + ' responding=' + $gp.Responding +
      ' visible=' + [IcWinX]::IsWindowVisible($hwnd) + ' iconic=' + [IcWinX]::IsIconic($hwnd))
  }
  $fg = [IcWinX]::GetForegroundWindow()
  $fp = [uint32]0
  [void][IcWinX]::GetWindowThreadProcessId($fg, [ref]$fp)
  $fpn = Get-Process -Id $fp -ErrorAction SilentlyContinue
  Write-Output ('foreground: pid=' + $fp + ' proc=' + $(if ($fpn) { $fpn.ProcessName } else { '?' }))
  throw "окно игры не активно (кадр $N)"
}

function Save-Shot([IntPtr]$hwnd, [string]$Path) {
  $bmp = New-Object System.Drawing.Bitmap([System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Width,
    [System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Height)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $hdc = $g.GetHdc()
  [void][IcWinX]::PrintWindow($hwnd, $hdc, 2)
  $g.ReleaseHdc($hdc); $g.Dispose()
  $bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
  $bmp.Dispose()
}

function Send-Text([string]$T) {
  [System.Windows.Forms.SendKeys]::SendWait($T)
  Start-Sleep -Milliseconds 400
}
function Send-Key([string]$K) {
  [System.Windows.Forms.SendKeys]::SendWait($K)
  Start-Sleep -Milliseconds 300
}

New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
Get-ChildItem $OutDir -Filter "$Name-*.png" -ErrorAction SilentlyContinue | Remove-Item -Force
# Прошлый прогон мог упасть до штатного Stop — игра ещё висит.
Stop-Process -Name Gothic2Notr -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$ready = Join-Path $Repo '.cache/dev/ready.json'
if (Test-Path $ready) { Remove-Item $ready -Force }

try {
'=== launcher play ==='
$playArgs = @((Join-Path $Repo 'launcher/launcher.py'), 'play', '--detach', '--fresh', '--timeout', '5', '--hold-input', '--fake')
$env:PYTHONUTF8 = '1'
$p = Start-Process -FilePath $Python -ArgumentList $playArgs -PassThru -WindowStyle Hidden
Write-Output ('play pid=' + $p.Id)

# Меню: ENTER — «Новая игра», два пробела — пролог (как в live_check).
Start-Sleep -Seconds 6
$gp = Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $gp) {
  Start-Sleep -Seconds 15
  $gp = Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Select-Object -First 1
}
if (-not $gp) { throw 'игра не запустилась (нет Gothic2Notr)' }
# Окно появляется ПОЗЖЕ процесса (сплэш → меню): ждём ненулевой handle,
# иначе Assert-Window работает с hwnd=0 и никогда не активирует окно.
# 90 с: первый запуск на ноутбуке под нагрузкой укладывался в 30 с, второй — нет.
$winDeadline = (Get-Date).AddSeconds(90)
while ((Get-Date) -lt $winDeadline) {
  $gp.Refresh()
  if ($gp.HasExited) { break }
  if ($gp.MainWindowHandle -ne [IntPtr]::Zero) { break }
  Start-Sleep -Milliseconds 300
}
if ($gp.MainWindowHandle -eq [IntPtr]::Zero) {
  # Диагностика ДО throw: иначе мост покажет только текст исключения.
  $lg = 'C:\Users\Creative\gothic-ai-dev\OpenGothic-build2\opengothic\log.txt'
  if (Test-Path $lg) {
    Write-Output '--- log при окне=0 ---'
    Get-Content $lg -Tail 25 | ForEach-Object { Write-Output $_ }
  }
  if ($gp.HasExited) { throw ('игра завершилась, окно не было (код ' + $gp.ExitCode + ')') }
  throw 'окно игры не появилось за 90с'
}
$hwnd = [IntPtr]$gp.MainWindowHandle
Write-Output ('hwnd=' + $hwnd)
Assert-Window $hwnd 0
Send-Key '{ENTER}'
Start-Sleep -Seconds 4
Send-Key ' '
Start-Sleep -Seconds 3
Send-Key ' '

'=== ждём ready.json ==='
$deadline = (Get-Date).AddSeconds(420)
while ((Get-Date) -lt $deadline) {
  if (Test-Path $ready) { break }
  Start-Sleep -Milliseconds 500
}
if (-not (Test-Path $ready)) { throw 'ready.json не появился за 420с' }
# Поле ввода (hold-input) открывается через 6 с после мира: 5 с не хватало —
# первые символы уходили мимо поля. 8 с с запасом.
Start-Sleep -Seconds 8

$gp = Get-Process Gothic2Notr -ErrorAction SilentlyContinue | Select-Object -First 1
$hwnd = [IntPtr]$gp.MainWindowHandle
Assert-Window $hwnd 1

$text = 'Так я и поверил, что она ведёт мою палку.'

if ($Phase -eq 'type') {
  # 1. печатаем: клавиши НЕ должны утекать в игру (инвентарь/журнал/меню)
  Send-Text $text
  Assert-Window $hwnd 1
  Save-Shot $hwnd (Join-Path $OutDir "$Name-1-typing.png")
  'кадр 1: печатание'
  # 2. Enter: отправка, поле чистится
  Send-Key '{ENTER}'
  Start-Sleep -Seconds 2
  Assert-Window $hwnd 2
  Save-Shot $hwnd (Join-Path $OutDir "$Name-2-sent.png")
  'кадр 2: после Enter'
  # 3. i при закрытом поле → инвентарь (положительный контроль — клавиша РАБОТАЕТ в игре)
  Send-Key 'i'
  Start-Sleep -Seconds 2
  Assert-Window $hwnd 3
  Save-Shot $hwnd (Join-Path $OutDir "$Name-3-inventory.png")
  'кадр 3: i — инвентарь должен открыться'
  Send-Key '{ESC}'
  Start-Sleep -Seconds 1
  # 4. Esc закрывает поле БЕЗ меню (v1/v2)
  Send-Text 'з'
  Start-Sleep -Milliseconds 500
  Send-Key '{ESC}'
  Start-Sleep -Seconds 1
  Assert-Window $hwnd 4
  Save-Shot $hwnd (Join-Path $OutDir "$Name-4-esc-closes.png")
  'кадр 4: Esc — поле закрыто, меню НЕ открыто'
}

if ($Phase -eq 'esc') {
  # 1. поле ввода в мире (prefill от ИИ, hold-input)
  Assert-Window $hwnd 1
  Save-Shot $hwnd (Join-Path $OutDir "$Name-1-typing.png")
  'кадр 1: поле/prefill'
  # 2. печатаем в поле (захват)
  Send-Text $text
  Assert-Window $hwnd 2
  Save-Shot $hwnd (Join-Path $OutDir "$Name-2-typed.png")
  'кадр 2: печатание'
  # 3. Enter: ответ ИИ (aiDialogUntilMs) — гэп диалога
  Send-Key '{ENTER}'
  Start-Sleep -Seconds 3
  Assert-Window $hwnd 3
  Save-Shot $hwnd (Join-Path $OutDir "$Name-3-reply.png")
  'кадр 3: ответ ИИ (диалог активен)'
  # 4. KEY v2: Esc во время ответа → диалог завершён, МЕНЮ НЕ ОТКРЫВАЕТСЯ
  Send-Key '{ESC}'
  Start-Sleep -Seconds 1
  Assert-Window $hwnd 4
  Save-Shot $hwnd (Join-Path $OutDir "$Name-4-after-esc.png")
  'кадр 4: Esc в диалоге — меню не открыто'
  # 5. поле закрыто → i → инвентарь (положительный контроль)
  Send-Key 'i'
  Start-Sleep -Seconds 2
  Assert-Window $hwnd 5
  Save-Shot $hwnd (Join-Path $OutDir "$Name-5-inventory.png")
  'кадр 5: i — инвентарь'
  Send-Key '{ESC}'
  Start-Sleep -Seconds 1
  # 6. Esc без диалога → меню (второй Esc — норма)
  Send-Key '{ESC}'
  Start-Sleep -Seconds 1
  Assert-Window $hwnd 6
  Save-Shot $hwnd (Join-Path $OutDir "$Name-6-menu.png")
  'кадр 6: Esc — меню открылось'
}

} finally {
  # Игра нужна только на прогон — сворачиваем сразу, даже при сбое шага.
  Stop-Process -Name Gothic2Notr -Force -ErrorAction SilentlyContinue
}

'=== log bridge ==='
# Лог лежит рядом с собранным exe (docs/AGENT_BRIEF §4), не в каталоге игры.
$log = 'C:\Users\Creative\gothic-ai-dev\OpenGothic-build2\opengothic\log.txt'
if (Test-Path $log) {
  try {
    $fs = [System.IO.File]::Open($log, 'Open', 'Read', 'ReadWrite')
    $sr = New-Object System.IO.StreamReader($fs)
    $lines = @()
    while (-not $sr.EndOfStream) { $lines += $sr.ReadLine() }
    $sr.Close(); $fs.Close()
    $lines | Select-String -Pattern '\[bridge\]' | Select-Object -Last 15 | ForEach-Object { $_.Line }
  } catch { Write-Output ('log read failed: ' + $_.Exception.Message) }
} else { Write-Output 'log.txt не найден' }

'=== кадры ==='
Get-ChildItem $OutDir -Filter "$Name-*.png" | ForEach-Object { $_.FullName }
'OK'
