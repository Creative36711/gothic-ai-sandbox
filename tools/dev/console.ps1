# Инструменты быстрой итерации с игрой (Windows/PowerShell).
#
# Работает поверх уже запущенного окна Gothic2Notr.exe с ключом -devmode:
#   F2  — консоль Marvin (не открывается во время диалога — сначала Esc)
#   ввод — юникод-события keybd_event(KEYEVENTF_UNICODE)
#
# Пример:
#   . C:\Users\Creative\gothic-ai-dev\dev\console.ps1
#   Invoke-DevTeleport 'OCC_GATE_OUTSIDE' -CloseDialog   # см. Invoke-DevTeleport
#   Send-DevCommand 'cheat god' -CloseDialog
#
# Почему не SendKeys: он не доставляется в окно движка (проверено), а
# keybd_event после BringWindowToTop/SetForegroundWindow — доставляется.

Add-Type -AssemblyName System.Windows.Forms

if (-not ('DevBridge' -as [type])) {
  Add-Type @"
using System;
using System.Runtime.InteropServices;
public class DevBridge {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, IntPtr extra);
  [DllImport("user32.dll")] public static extern short VkKeyScan(char ch);
  public static void Tap(byte vk) { keybd_event(vk,0,0,IntPtr.Zero); System.Threading.Thread.Sleep(40); keybd_event(vk,0,2,IntPtr.Zero); }
  public static void TapShifted(byte vk, bool shift) {
    if (shift) keybd_event(0x10,0,0,IntPtr.Zero);
    keybd_event(vk,0,0,IntPtr.Zero); System.Threading.Thread.Sleep(30); keybd_event(vk,0,2,IntPtr.Zero);
    if (shift) keybd_event(0x10,0,2,IntPtr.Zero);
  }
}
"@
}

function Get-GameWindow {
  $p = Get-Process -Name Gothic2Notr -ErrorAction SilentlyContinue
  if (-not $p) { return [IntPtr]::Zero }
  $p.Refresh()
  return [IntPtr]$p.MainWindowHandle
}

function Focus-Game {
  param([IntPtr]$Hwnd = (Get-GameWindow))
  if ($Hwnd -eq [IntPtr]::Zero) { return $false }
  [void][DevBridge]::ShowWindow($Hwnd, 9)
  Start-Sleep -Milliseconds 350
  # «холостой» Alt снимает залипание фокуса в оконном режиме
  [DevBridge]::keybd_event(0x12,0,0,[IntPtr]::Zero); [DevBridge]::keybd_event(0x12,0,2,[IntPtr]::Zero)
  [void][DevBridge]::BringWindowToTop($Hwnd)
  [void][DevBridge]::SetForegroundWindow($Hwnd)
  Start-Sleep -Milliseconds 250
  return $true
}

function Send-DevText {
  # Ввод в консоль Marvin идёт только юникод-событиями (KEYEVENTF_UNICODE).
  # Обычные VK-коды (VkKeyScan + keybd_event) консоль не видит: её обработчик
  # читает KeyEvent.code (символ), а не KeyEvent.key. Игровые хоткеи при этом
  # работают и на VK — поэтому раньше казалось, что «клавиатура доходит».
  param([string]$Text)
  foreach ($ch in $Text.ToCharArray()) {
    $code = [byte][char]$ch
    [DevBridge]::keybd_event(0, $code, 4, [IntPtr]::Zero)   # down, KEYEVENTF_UNICODE
    Start-Sleep -Milliseconds 20
    [DevBridge]::keybd_event(0, $code, 6, [IntPtr]::Zero)   # up
    Start-Sleep -Milliseconds 20
  }
}

function Send-DevCommand {
  <# Открыть консоль Marvin (F2), набрать команду, нажать Enter.
     Во время диалога F2 не открывает консоль — сначала закройте диалог
     Esc (или -CloseDialog), иначе текст уйдёт в игру как хоткеи. #>
  param([string]$Command, [int]$OpenDelayMs = 400, [switch]$KeepOpen, [switch]$CloseDialog)
  if (-not (Focus-Game)) { throw 'окно Gothic2Notr не найдено' }
  if ($CloseDialog) {
    [DevBridge]::Tap(0x1B); Start-Sleep -Milliseconds 600
    [DevBridge]::Tap(0x1B); Start-Sleep -Milliseconds 600
  }
  [DevBridge]::Tap(0x71)                       # F2 — консоль
  Start-Sleep -Milliseconds $OpenDelayMs
  Send-DevText $Command
  Start-Sleep -Milliseconds 120
  [DevBridge]::Tap(0x0D)                       # Enter
  Start-Sleep -Milliseconds 150
  if (-not $KeepOpen) { [DevBridge]::Tap(0x71) }
}

function Invoke-DevTeleport {
  <# Телепорт героя на вейпоинт (имя как в WayNet, например OCC_GATE_OUTSIDE). #>
  param([string]$Waypoint)
  Send-DevCommand "goto waypoint $Waypoint"
}

function Invoke-DevPos {
  param([double]$X, [double]$Y, [double]$Z)
  Send-DevCommand ("goto pos {0} {1} {2}" -f $X, $Y, $Z)
}
