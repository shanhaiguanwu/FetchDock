param([Parameter(Mandatory=$true)][string]$EdgeExe)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class FetchDockEdgeNavigation {
    [StructLayout(LayoutKind.Sequential)] struct Input {
        public UInt32 type;
        public InputData data;
    }
    [StructLayout(LayoutKind.Explicit)] struct InputData {
        [FieldOffset(0)] public MouseInput mouse;
        [FieldOffset(0)] public KeyInput key;
    }
    [StructLayout(LayoutKind.Sequential)] struct MouseInput {
        public Int32 x, y;
        public UInt32 data, flags, time;
        public UIntPtr extra;
    }
    [StructLayout(LayoutKind.Sequential)] struct KeyInput {
        public UInt16 vk, scan;
        public UInt32 flags, time;
        public UIntPtr extra;
    }
    [DllImport("user32.dll", SetLastError=true)] static extern UInt32 SendInput(UInt32 count, Input[] inputs, Int32 size);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder path, ref int size);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    public static bool IsBrowserProcess(int pid, string expectedPath) {
        // The installer can run 32-bit PowerShell while Edge is 64-bit.
        IntPtr process = OpenProcess(0x1000, false, pid);
        if (process == IntPtr.Zero) return false;
        try {
            var path = new StringBuilder(32768);
            int length = path.Capacity;
            return QueryFullProcessImageName(process, 0, path, ref length) &&
                String.Equals(path.ToString(), expectedPath, StringComparison.OrdinalIgnoreCase);
        } finally { CloseHandle(process); }
    }
    static Input Key(ushort vk, ushort scan, uint flags) {
        return new Input { type=1, data=new InputData { key=new KeyInput { vk=vk, scan=scan, flags=flags } } };
    }
    public static bool OpenExtensions(IntPtr browserWindow) {
        if (GetForegroundWindow() != browserWindow) return false;
        var sequence = new List<Input> { Key(0x11,0,0), Key(0x41,0,0), Key(0x41,0,2), Key(0x11,0,2) };
        foreach(char ch in "edge://extensions/") {
            sequence.Add(Key(0,ch,4));
            sequence.Add(Key(0,ch,6));
        }
        sequence.Add(Key(0x0D,0,0));
        sequence.Add(Key(0x0D,0,2));
        return SendInput((uint)sequence.Count, sequence.ToArray(), Marshal.SizeOf(typeof(Input))) == sequence.Count;
    }
}
'@

$desktop = [Windows.Automation.AutomationElement]::RootElement
$classProperty = [Windows.Automation.AutomationElement]::ClassNameProperty
$windowFilter = [Windows.Automation.PropertyCondition]::new($classProperty, 'Chrome_WidgetWin_1')
$addressFilter = [Windows.Automation.PropertyCondition]::new($classProperty, 'OmniboxViewViews')

function Get-EdgeWindows {
    $desktop.FindAll([Windows.Automation.TreeScope]::Children, $windowFilter) | Where-Object {
        [FetchDockEdgeNavigation]::IsBrowserProcess($_.Current.ProcessId, $EdgeExe)
    }
}

# Edge ignores an edge:// URL supplied at process startup. Use the address bar in a
# new browser window and check focus before sending any keys.
$existingHandles = @(Get-EdgeWindows | ForEach-Object { $_.Current.NativeWindowHandle })
Start-Process -FilePath $EdgeExe -ArgumentList '--new-window', 'about:blank' -WindowStyle Normal
$deadline = [DateTime]::UtcNow.AddSeconds(10)
do {
    Start-Sleep -Milliseconds 200
    $newWindows = @(Get-EdgeWindows | Where-Object { $_.Current.NativeWindowHandle -notin $existingHandles })
    $foreground = [FetchDockEdgeNavigation]::GetForegroundWindow()
    $edge = $newWindows | Where-Object { [IntPtr]$_.Current.NativeWindowHandle -eq $foreground } | Select-Object -First 1
    if (-not $edge -and $newWindows.Count -eq 1) {
        $edge = $newWindows[0]
    }
    $address = if ($edge) { $edge.FindFirst([Windows.Automation.TreeScope]::Descendants, $addressFilter) }
} while ([DateTime]::UtcNow -lt $deadline -and -not $address)
if (-not $address) { throw 'The new Edge address bar is unavailable.' }

$window = [IntPtr]$edge.Current.NativeWindowHandle
[void][FetchDockEdgeNavigation]::SetForegroundWindow($window)
$address.SetFocus()
if (-not $address.Current.HasKeyboardFocus -or -not [FetchDockEdgeNavigation]::OpenExtensions($window)) {
    throw 'The new Edge address bar did not retain focus.'
}

$deadline = [DateTime]::UtcNow.AddSeconds(8)
do {
    Start-Sleep -Milliseconds 250
    $value = $address.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
    if ($value -match '^edge://extensions/?$' -or $edge.Current.Name -match '^(Extensions|扩展程序|扩展)\s*-') {
        return
    }
} while ([DateTime]::UtcNow -lt $deadline)
throw 'Edge did not confirm the extension management page.'
