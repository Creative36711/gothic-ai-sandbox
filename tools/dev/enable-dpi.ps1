# Run before loading System.Windows.Forms/System.Drawing or querying screen/window bounds.
# Keep capture coordinates in the same physical-pixel space as OpenGothic's
# per-monitor-aware window on Windows 10+ with non-100% display scaling.
if(-not ('GothicAiDpi' -as [type])) {
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class GothicAiDpi {
  [DllImport("user32.dll", SetLastError=true)]
  private static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [DllImport("shcore.dll", SetLastError=true)]
  private static extern int SetProcessDpiAwareness(int value);
  [DllImport("user32.dll", SetLastError=true)]
  private static extern bool SetProcessDPIAware();
  [DllImport("shcore.dll", SetLastError=true)]
  private static extern int GetProcessDpiAwareness(IntPtr process, out int awareness);
  [DllImport("user32.dll")]
  private static extern uint GetDpiForSystem();

  public static string Enable() {
    try {
      if(SetProcessDpiAwarenessContext(new IntPtr(-4))) return "per-monitor-v2";
    } catch(EntryPointNotFoundException) { }
    try {
      if(SetProcessDpiAwareness(2)==0) return "per-monitor";
    } catch(DllNotFoundException) { }
    try {
      if(SetProcessDPIAware()) return "system-aware";
    } catch(EntryPointNotFoundException) { }
    return "unchanged";
  }

  public static string Current() {
    try {
      int awareness;
      if(GetProcessDpiAwareness(IntPtr.Zero, out awareness)==0) {
        if(awareness==2) return "per-monitor";
        if(awareness==1) return "system";
        return "unaware";
      }
    } catch(Exception) { }
    return "unknown";
  }

  public static uint Dpi() {
    try { return GetDpiForSystem(); }
    catch(EntryPointNotFoundException) { return 96; }
  }
}
'@
}
$mode = [GothicAiDpi]::Enable()
Write-Output ('DPI_CAPTURE=' + $mode + '; process=' + [GothicAiDpi]::Current() + '; dpi=' + [GothicAiDpi]::Dpi())
