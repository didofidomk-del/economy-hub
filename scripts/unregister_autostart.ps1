# Economy Hub 로컬 대시보드 자동 실행 등록을 해제합니다.
$taskName = "EconomyHubDashboard"
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "해제 완료: '$taskName' 자동 실행 등록을 제거했습니다."
} else {
    Write-Host "등록된 '$taskName' 작업이 없습니다."
}
