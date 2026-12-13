# Windows live check: intentionally use held physical-style virtual keys,
# rather than SendKeys' instantaneous key sequences. Screenshots require review.
[CmdletBinding()]
param([string]$Name = 'physical-check', [int]$FieldWait = 25, [switch]$Npc)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
Set-Location $repo
if (Get-Process Gothic2Notr -ErrorAction SilentlyContinue) { throw 'Game already running' }
if (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue) { throw 'Port 8770 in use' }
. (Join-Path $PSScriptRoot 'enable-dpi.ps1')
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class PhysicalCheck {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int left, top, right, bottom; }
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint key, uint map);
  [DllImport("user32.dll")] public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extra);
  public static void Key(byte key, bool up) {
    keybd_event(key, (byte)MapVirtualKey(key, 0), up ? 2u : 0u, UIntPtr.Zero);
  }
}
'@
$game = $null; $bridge = $null; $launched = $false
try {
  $env:PYTHONUTF8 = '1'
  $launched = $true
  $argsForPlay = @('launcher/launcher.py', 'play', '--detach', '--fresh', '--fake', '--window')
  if (-not $Npc) { $argsForPlay += '--hold-input' }
  & python @argsForPlay
  if ($LASTEXITCODE -ne 0) { throw "launcher returned $LASTEXITCODE" }
  $game = Get-Process Gothic2Notr -ErrorAction Stop | Select-Object -First 1
  $listener = Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction Stop | Select-Object -First 1
  $bridge = Get-CimInstance Win32_Process -Filter ("ProcessId = " + $listener.OwningProcess)
  if ($bridge.CommandLine -notmatch 'ai_director serve' -or $bridge.CommandLine -notmatch '--fake') { throw 'unexpected bridge; refusing input' }
  Start-Sleep -Seconds $FieldWait
  $game.Refresh(); $h = $game.MainWindowHandle
  if ($h -eq [IntPtr]::Zero) { throw 'No game window' }
  [PhysicalCheck]::Key(0x12, $false); [PhysicalCheck]::Key(0x12, $true)
  [void][PhysicalCheck]::BringWindowToTop($h); [void][PhysicalCheck]::SetForegroundWindow($h)
  Start-Sleep -Seconds 2
  if ([PhysicalCheck]::GetForegroundWindow() -ne $h) { throw 'Cannot focus game; refusing input' }
  function Shot([string]$suffix) {
    if ([PhysicalCheck]::GetForegroundWindow() -ne $h) { throw 'Game lost focus' }
    $r=New-Object PhysicalCheck+RECT
    [void][PhysicalCheck]::GetWindowRect($h,[ref]$r)
    $w=$r.right-$r.left; $hh=$r.bottom-$r.top
    $bmp=New-Object System.Drawing.Bitmap $w,$hh
    $g=[System.Drawing.Graphics]::FromImage($bmp)
    try { $g.CopyFromScreen($r.left,$r.top,0,0,(New-Object System.Drawing.Size $w,$hh)); $path=Join-Path $env:USERPROFILE "gothic-ai-dev/shots/$Name-$suffix.png"; $bmp.Save($path,[System.Drawing.Imaging.ImageFormat]::Png); Write-Output ("SHOT " + $path + ' ' + (Get-Item $path).Length) } finally { $g.Dispose(); $bmp.Dispose() }
  }
  function Tap([byte]$vk) {
    if ([PhysicalCheck]::GetForegroundWindow() -ne $h) { throw 'Game lost focus' }
    [PhysicalCheck]::Key($vk,$false); Start-Sleep -Milliseconds 250
    [PhysicalCheck]::Key($vk,$true); Start-Sleep -Milliseconds 450
    Write-Output "TAP $vk"
  }
  if ($Npc) {
    # The player starts in front of Diego: use the normal talk control.
    Tap 0x11
    Start-Sleep -Seconds 18
  }
  Shot '1-before'
  Tap 0x49; Tap 0x4a; Tap 0x4c
  Shot '2-typing'
  Tap 0x1b
  Start-Sleep -Seconds 3
  Shot '3-escape'
  Start-Sleep -Seconds 10
  Tap 0x09
  Start-Sleep -Seconds 2
  Shot '4-inventory'
  Tap 0x09
  Start-Sleep -Seconds 2
  Tap 0x1b
  Start-Sleep -Seconds 2
  Shot '5-menu'
} finally {
  if ($game) { $p=Get-Process -Id $game.Id -ErrorAction SilentlyContinue; if ($p -and $p.StartTime -eq $game.StartTime -and $p.ProcessName -eq 'Gothic2Notr') { Stop-Process -Id $p.Id -Force } }
  if ($bridge) { $p=Get-CimInstance Win32_Process -Filter ("ProcessId = " + $bridge.ProcessId); if ($p -and $p.CreationDate -eq $bridge.CreationDate -and $p.CommandLine -match 'ai_director serve' -and $p.CommandLine -match '--fake') { Stop-Process -Id $p.ProcessId -Force } }
  Write-Output "CLEANUP complete; launched=$launched"
}
