<#
.SYNOPSIS
    通用 Windows 11 托管机系统优化脚本（兼容 Win11 专业版 / Enterprise LTSC 2024）
.DESCRIPTION
    面向 7x24 无人值守桌面托管（拓竹 Bambu Studio、微信、QQ 等）及外部 QMP 视觉自动化控制：
    1. 禁止 Windows Update 自动下载与半夜自动重启
    2. 清理 Edge 后台自启、OneDrive、小组件、Copilot 等无用常驻进程
    3. 停用遥测、搜索索引、SysMain、传统纸质打印后台服务
    4. 关闭 Toast 弹窗通知、窗口过渡动画与透明效果，切换高性能电源方案
    5. 放好一键「安全退出RDP(不黑屏).bat」（切回本地 console 会话防止外部截屏变黑）
    6. 可选为指定软件目录添加 Defender 扫描排除项，降低后台 CPU 占用
#>
param(
    [string[]]$ExcludePaths = @(),
    [switch]$SkipStopProcesses
)

$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

function Ensure-RegKey([string]$Path) {
    if (-not (Test-Path $Path)) {
        New-Item -Path $Path -Force | Out-Null
    }
}

Write-Host "=== 1. 禁止 Windows Update 自动重启 ==="
$wuAu = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
Ensure-RegKey $wuAu
Set-ItemProperty -Path $wuAu -Name 'NoAutoRebootWithLoggedOnUsers' -Value 1 -Type DWord
Set-ItemProperty -Path $wuAu -Name 'AUOptions' -Value 2 -Type DWord
Set-ItemProperty -Path $wuAu -Name 'NoAutoUpdate' -Value 0 -Type DWord

Write-Host "=== 2. 电源高性能、不休眠、不锁屏、不关屏 ==="
powercfg /setactive 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c 2>$null
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /hibernate off 2>$null
Ensure-RegKey 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization'
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization' -Name 'NoLockScreen' -Value 1 -Type DWord
Set-ItemProperty -Path 'HKCU:\Control Panel\Desktop' -Name 'ScreenSaveActive' -Value '0'

Write-Host "=== 3. 关闭无用开机自启（Edge 后台 / OneDrive / 小组件 / Copilot） ==="
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
if (Test-Path $runKey) {
    $props = (Get-ItemProperty -Path $runKey).PSObject.Properties
    foreach ($p in $props) {
        if ($p.Name -match '^(OneDrive|MicrosoftEdgeAutoLaunch_)') {
            Remove-ItemProperty -Path $runKey -Name $p.Name -ErrorAction SilentlyContinue
            Write-Host "Removed HKCU Run: $($p.Name)"
        }
    }
}
Ensure-RegKey 'HKLM:\SOFTWARE\Policies\Microsoft\Edge'
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' -Name 'BackgroundModeEnabled' -Value 0 -Type DWord
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' -Name 'StartupBoostEnabled' -Value 0 -Type DWord

Ensure-RegKey 'HKLM:\SOFTWARE\Policies\Microsoft\Dsh'
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Dsh' -Name 'AllowNewsAndInterests' -Value 0 -Type DWord

Ensure-RegKey 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced'
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced' -Name 'TaskbarDa' -Value 0 -Type DWord
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced' -Name 'TaskbarAnimations' -Value 0 -Type DWord

Ensure-RegKey 'HKCU:\Software\Policies\Microsoft\Windows\WindowsCopilot'
Set-ItemProperty -Path 'HKCU:\Software\Policies\Microsoft\Windows\WindowsCopilot' -Name 'TurnOffWindowsCopilot' -Value 1 -Type DWord
Ensure-RegKey 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsCopilot'
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsCopilot' -Name 'TurnOffWindowsCopilot' -Value 1 -Type DWord

Write-Host "=== 4. 关闭 Toast 弹窗通知、窗口过渡动画与透明效果 ==="
Ensure-RegKey 'HKCU:\Software\Microsoft\Windows\CurrentVersion\PushNotifications'
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\PushNotifications' -Name 'ToastEnabled' -Value 0 -Type DWord

Ensure-RegKey 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Notifications\Settings'
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Notifications\Settings' -Name 'NOC_GLOBAL_SETTING_TOASTS_ENABLED' -Value 0 -Type DWord

Ensure-RegKey 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize' -Name 'EnableTransparency' -Value 0 -Type DWord

Ensure-RegKey 'HKCU:\Control Panel\Desktop\WindowMetrics'
Set-ItemProperty -Path 'HKCU:\Control Panel\Desktop\WindowMetrics' -Name 'MinAnimate' -Value '0'
Set-ItemProperty -Path 'HKCU:\Control Panel\Desktop' -Name 'MenuShowDelay' -Value '0'
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects'
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects' -Name 'VisualFXSetting' -Value 3 -Type DWord

Write-Host "=== 5. 停用无用后台服务（遥测 / 搜索索引 / SysMain / 纸质打印） ==="
foreach ($svc in @('DiagTrack', 'WSearch', 'SysMain', 'Spooler')) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s) {
        if ($s.Status -eq 'Running') {
            Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
        }
        Set-Service -Name $svc -StartupType Disabled -ErrorAction SilentlyContinue
        Write-Host "Disabled service: $svc"
    }
}

if (-not $SkipStopProcesses) {
    Write-Host "=== 6. 停止当前空跑的冗余进程（不动业务软件和 WebView2） ==="
    foreach ($proc in @('OneDrive', 'Widgets', 'WidgetService', 'copilotapphost', 'msedge')) {
        $ps = Get-Process -Name $proc -ErrorAction SilentlyContinue
        if ($ps) {
            $ps | Stop-Process -Force -ErrorAction SilentlyContinue
            Write-Host "Stopped process: $proc ($($ps.Count) instances)"
        }
    }
}

Write-Host "=== 7. 配置默认英文键盘（保留中文拼音） ==="
Ensure-RegKey 'HKCU:\Control Panel\International\User Profile'
Set-ItemProperty -Path 'HKCU:\Control Panel\International\User Profile' -Name 'InputMethodOverride' -Value '0409:00000409'

Write-Host "=== 8. 配置 RDP 断开自动切回控制台（防黑屏）+ 桌面手动安全退出脚本 ==="
$helperScript = 'C:\ProgramData\aw-rdp-to-console.ps1'
@'
param([switch]$Force)
if (-not $Force) {
    Start-Sleep -Seconds 2
}
$lines = query session 2>$null
foreach ($l in $lines) {
    # 手动强制退出：把活跃的 rdp-tcp 会话切回 console
    if ($Force -and $l -match 'rdp-tcp#\d+\s+\S+\s+(\d+)\s+') {
        tscon $Matches[1] /dest:console
        exit 0
    }
    # RDP 断开事件触发：仅当存在已断开（无会话名）的 auto 会话时切回 console，绝不打断正在使用的 RDP
    if ((-not $Force) -and $l -match '^\s+auto\s+(\d+)\s+(Disc|断开|已断开)') {
        tscon $Matches[1] /dest:console
        exit 0
    }
}
'@ | Set-Content -Path $helperScript -Encoding UTF8

# 注册 SYSTEM 计划任务，绑定 TerminalServices-LocalSessionManager Event ID 24（RDP 断开事件）
$taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="Microsoft-Windows-TerminalServices-LocalSessionManager/Operational"&gt;&lt;Select Path="Microsoft-Windows-TerminalServices-LocalSessionManager/Operational"&gt;*[System[Provider[@Name='Microsoft-Windows-TerminalServices-LocalSessionManager'] and EventID=24]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
    </EventTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT1M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>powershell.exe</Command>
      <Arguments>-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "C:\ProgramData\aw-rdp-to-console.ps1"</Arguments>
    </Exec>
  </Actions>
</Task>
"@
$xmlPath = 'C:\Windows\Temp\aw-rdp-console.xml'
$taskXml | Set-Content -Path $xmlPath -Encoding Unicode
schtasks /create /tn 'aw-rdp-console' /xml $xmlPath /f | Out-Null
Remove-Item $xmlPath -Force -ErrorAction SilentlyContinue

$deskBat = Join-Path ([Environment]::GetFolderPath('Desktop')) '安全退出RDP(不黑屏).bat'
@'
@echo off
powershell -NoProfile -WindowStyle Hidden -Command "Start-Process powershell -ArgumentList '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\ProgramData\aw-rdp-to-console.ps1 -Force' -Verb RunAs"
'@ | Set-Content -Path $deskBat -Encoding ASCII
Write-Host "Configured Event-24 auto-console task & desktop helper: $deskBat"

if ($ExcludePaths.Count -gt 0) {
    Write-Host "=== 9. 配置 Defender 目录排除项 ==="
    foreach ($ep in $ExcludePaths) {
        if (Test-Path $ep) {
            Add-MpPreference -ExclusionPath $ep -ErrorAction SilentlyContinue
            Write-Host "Added Defender exclusion: $ep"
        }
    }
}

Write-Host "=== WIN_OPTIMIZE_DONE ==="
