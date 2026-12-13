<#
  Снимок окна игры без интерактива.
  Использование:  .\tools\dev\snap.ps1 -Out C:\...\shots\name.png
#>
param([string]$Out = (Join-Path $env:USERPROFILE 'gothic-ai-dev\shots\snap.png'))

. (Join-Path $PSScriptRoot 'enable-dpi.ps1')
Add-Type -AssemblyName System.Drawing
if(-not ('AiSnap.Win' -as [type])) {
Add-Type -Namespace AiSnap -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
[DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
[DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags);
[StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
'@
}

$p = Get-Process -Name Gothic2Notr -ErrorAction SilentlyContinue
if(-not $p) { 'no process'; exit 1 }
$p.Refresh()
$h = $p.MainWindowHandle
[void][AiSnap.Win]::ShowWindow($h, 9)
[void][AiSnap.Win]::SetForegroundWindow($h)
Start-Sleep -Milliseconds 1200

$r = New-Object AiSnap.Win+RECT
[void][AiSnap.Win]::GetWindowRect($h, [ref]$r)
$w  = $r.Right - $r.Left
$ht = $r.Bottom - $r.Top
if($w -le 0 -or $ht -le 0) { 'bad window rect'; exit 1 }

$bmp = New-Object System.Drawing.Bitmap ([int]$w), ([int]$ht)
$g   = [System.Drawing.Graphics]::FromImage($bmp)
$dc  = $g.GetHdc()
$ok  = [AiSnap.Win]::PrintWindow($h, $dc, 2)
$g.ReleaseHdc($dc)
$g.Dispose()
$dir = Split-Path $Out -Parent
if(-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()
"printwindow=$ok size=${w}x${ht} bytes=$((Get-Item $Out).Length)"
