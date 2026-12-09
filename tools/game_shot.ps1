<#
.SYNOPSIS
  Запуск OpenGothic и съёмка кадров из окна игры — без рук.

.DESCRIPTION
  Нужно, чтобы проверять изменения глазами, а не догадками: игра запускается,
  окно выводится на передний план, кадр снимается через PrintWindow, файл
  уходит на Google Drive (его забирает агент).

  Почему PrintWindow, а не копирование экрана: игра рисует кадр в своё окно,
  а CopyFromScreen снимает то, что сверху. Без вывода окна на передний план
  на снимке оказывается браузер — проверено, первый блин был именно такой.

  Почему Alt-хак: Windows не даёт фоновому процессу менять активное окно
  (SetForegroundWindow возвращает False). Нажатие Alt снимает это
  ограничение — после него фокус переключается и ввод доходит до игры.

.EXAMPLE
  .\game_shot.ps1 -Action shot
  .\game_shot.ps1 -Action launch -Keys "" -Wait 20
  .\game_shot.ps1 -Action launch -Keys "{ENTER}" -Wait 20 -After 40 -Name intro
  .\game_shot.ps1 -Action kill
#>
[CmdletBinding()]
param(
  [ValidateSet('launch', 'shot', 'kill')]
  [string]$Action = 'shot',
  [string]$GameDir = 'C:\Games\OpenGothic',
  [string]$Exe = 'Gothic2Notr.exe',
  [string]$GameData = 'C:\Games\Gothic II',
  [string]$OutDir = 'C:\Temp\gothic\shots',
  [string]$Name = 'shot',
  # клавиши через SendKeys после запуска, например "{ENTER}"
  [string]$Keys = '',
  [int]$Wait = 20,     # сколько ждать загрузки меню
  [int]$After = 0      # сколько ждать после нажатия (загрузка мира)
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

# Один и тот же хост PowerShell может запускать скрипт несколько раз за сессию,
# а Add-Type с тем же именем класса падает. Поэтому — только если класса ещё нет.
if (-not ('GameWin' -as [type])) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class GameWin {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, IntPtr extra);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  // Alt снимает запрет Windows на смену активного окна из фонового процесса.
  public static void Focus(IntPtr h) {
    keybd_event(0x12, 0, 0, IntPtr.Zero);
    keybd_event(0x12, 0, 2, IntPtr.Zero);
    BringWindowToTop(h);
    SetForegroundWindow(h);
  }
}
"@
}

function Get-Game {
  # Без Select-Object: он отдаёт обёртку Selected.Process, у которой
  # MainWindowHandle пустой, и вызов Focus("") падает на приведении к IntPtr.
  $name = $Exe.Split('.')[0]
  $all = @(Get-Process $name -ErrorAction SilentlyContinue)
  if ($all.Count -eq 0) { return $null }
  $all[0].Refresh()
  return $all[0]
}

function Save-Window([string]$file) {
  $p = Get-Game
  if (-not $p) { Write-Output 'нет процесса игры'; return }
  $h = [IntPtr]::Zero
  if ($p.MainWindowHandle) { $h = [IntPtr]$p.MainWindowHandle }
  if ($h -eq [IntPtr]::Zero) { Write-Output 'нет окна'; return }

  [GameWin]::Focus($h)
  Start-Sleep -Milliseconds 700

  $r = New-Object GameWin+RECT
  [void][GameWin]::GetWindowRect($h, [ref]$r)
  $w = $r.Right - $r.Left
  $ht = $r.Bottom - $r.Top
  if ($w -le 0 -or $ht -le 0) { Write-Output "плохой прямоугольник ${w}x${ht}"; return }

  $bmp = New-Object System.Drawing.Bitmap $w, $ht
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $hdc = $g.GetHdc()
  # PW_RENDERFULLCONTENT: без флага DirectX-окна часто снимаются чёрными
  $ok = [GameWin]::PrintWindow($h, $hdc, 2)
  $g.ReleaseHdc($hdc)
  $g.Dispose()

  $path = Join-Path $OutDir $file
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $bmp.Dispose()
  $size = (Get-Item $path).Length
  Write-Output "$path ${w}x${ht} $size bytes printwindow=$ok"
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

switch ($Action) {
  'kill' {
    Get-Process $Exe.Split('.')[0] | Stop-Process -Force
    Write-Output 'остановлено'
  }
  'shot' {
    Save-Window "$Name.png"
  }
  'launch' {
    (Get-Process $Exe.Split('.')[0] -ErrorAction SilentlyContinue) | Stop-Process -Force
    Start-Sleep -Milliseconds 800
    # лог чистим заранее: по нему потом видно, что именно произошло
    $log = Join-Path $GameDir 'log.txt'
    if (Test-Path $log) { Remove-Item $log -Force }
    $proc = Start-Process -FilePath (Join-Path $GameDir $Exe) `
      -ArgumentList '-g', $GameData -WorkingDirectory $GameDir -PassThru
    Write-Output "pid=$($proc.Id)"
    Start-Sleep -Seconds $Wait
    Save-Window "$Name-menu.png"

    if ($Keys) {
      $p = Get-Game
      if ($p -and $p.MainWindowHandle) {
        [GameWin]::Focus([IntPtr]$p.MainWindowHandle)
      } else {
        Write-Output 'нет окна для фокуса'
      }
      Start-Sleep -Milliseconds 500
      [System.Windows.Forms.SendKeys]::SendWait($Keys)
      Write-Output "клавиши: $Keys"
      if ($After -gt 0) { Start-Sleep -Seconds $After }
      Save-Window "$Name-world.png"
    }
    Write-Output "лог: $((Get-Item $log).Length) bytes"
  }
}
