# 启动 Bambu Studio 并确保窗口最大化（零常驻进程，启动完成后立即退出）
$ErrorActionPreference = 'SilentlyContinue'

# 1. 启动前将 BambuStudio.conf 中 window_mainframe 末尾标志改为 1（最大化）
$conf = Join-Path $env:APPDATA 'BambuStudio\BambuStudio.conf'
if (Test-Path $conf) {
    $raw = [IO.File]::ReadAllText($conf, [Text.Encoding]::UTF8)
    $updated = [regex]::Replace($raw, '("window_mainframe"\s*:\s*"[^"]+;\s*)0(")', '${1}1${2}')
    if ($updated -ne $raw) {
        [IO.File]::WriteAllText($conf, $updated, (New-Object Text.UTF8Encoding($false)))
    }
}

# 2. 若未运行则以最大化模式启动 Bambu Studio
$exe = 'C:\Program Files\Bambu Studio\bambu-studio.exe'
if (-not (Get-Process 'bambu-studio' -ErrorAction SilentlyContinue)) {
    Start-Process -FilePath $exe -WindowStyle Maximized
}

# 3. 兜底：等待主窗口出现后调用一次原生 ShowWindow(SW_MAXIMIZE) 并退出
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinMax {
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool IsZoomed(IntPtr hWnd);
}
"@
for ($i = 0; $i -lt 90; $i++) {
    $p = Get-Process 'bambu-studio' -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($p) {
        Start-Sleep -Milliseconds 1000
        if (-not [WinMax]::IsZoomed($p.MainWindowHandle)) {
            [WinMax]::ShowWindow($p.MainWindowHandle, 3) | Out-Null
        }
        break
    }
    Start-Sleep -Milliseconds 500
}
