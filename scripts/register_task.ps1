# Register EconomyHubSync: silent daily 08:30 backup + logon catch-up (zero console windows)
$ErrorActionPreference = 'Stop'

$HubRoot = "D:\AI\Economy-Hub"
$PythonW = (Get-Command pythonw.exe -ErrorAction Stop).Source
$SrcPath = Join-Path $HubRoot "src"
$ScriptArgs = "-c `"import sys; sys.path.insert(0, r'$SrcPath'); from economy_hub.sync_pc import main; raise SystemExit(main(['--root', r'$HubRoot']))`""

$Action = New-ScheduledTaskAction -Execute $PythonW -Argument $ScriptArgs -WorkingDirectory $HubRoot
$TriggerDaily = New-ScheduledTaskTrigger -Daily -At 8:30AM
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$TriggerLogon.Delay = "PT2M"

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask `
    -TaskName "EconomyHubSync" `
    -Description "Silent daily one-way PC sync for Economy Hub (zero console windows)" `
    -Action $Action `
    -Trigger @($TriggerDaily, $TriggerLogon) `
    -Settings $Settings `
    -Force | Out-Null

Write-Output "Registered scheduled task: EconomyHubSync (Daily 08:30 + Logon +2m, hidden pythonw)"
