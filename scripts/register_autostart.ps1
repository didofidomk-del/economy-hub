# Economy Hub 로컬 대시보드(http://127.0.0.1:8765)를 Windows 로그인 시 창 없이 자동 실행하도록 등록합니다.
# 실행: powershell -ExecutionPolicy Bypass -File .\scripts\register_autostart.ps1
# 해제: powershell -ExecutionPolicy Bypass -File .\scripts\unregister_autostart.ps1

$ErrorActionPreference = "Stop"
$taskName = "EconomyHubDashboard"
$projectDir = Split-Path -Parent $PSScriptRoot
$pyw = "C:\Users\minky\AppData\Local\Programs\Python\Python314\pythonw.exe"
if (-not (Test-Path $pyw)) {
    $pyw = (Get-Command pythonw.exe).Source
}
$script = Join-Path $PSScriptRoot "server_control.py"

$action = New-ScheduledTaskAction `
    -Execute $pyw `
    -Argument "`"$script`" start" `
    -WorkingDirectory $projectDir

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Economy Hub 로컬 대시보드(http://127.0.0.1:8765) 창 없는 백그라운드 자동 실행" `
    -Force | Out-Null

Write-Host "등록 완료: Windows 로그인 시 '$taskName' 자동 실행 (창 없음, http://127.0.0.1:8765)"
