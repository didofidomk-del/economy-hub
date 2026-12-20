# Economy Hub

클라우드(GitHub Actions + Google Drive)에서 핵심 거시·금융 지표를 매일 수집·검증하고, PC로 하루 1회 무소음 백업한 뒤 로컬 `economy-mcp`로 국제비교·분석·브리핑을 수행하는 경제 데이터 허브입니다.

## 아키텍처

- **1계층 (정기 수집 핵심 DB)**: `economy.sqlite3` — ECOS, FRED, ECB, 미 재무부, 세계은행 WDI, 중국·대만 물가, 선별 IMF·OECD·BIS·BOJ 지표를 단일 정규화 스키마로 관리합니다.
- **2계층 (온디맨드 공식 API 캐시)**: `catalog.sqlite3`에서 희귀 지표 코드를 검색하고, 필요 시 공식 API를 1회 호출해 `cache.sqlite3`에 자동 캐싱합니다.
- **장애 격리 & 원자적 게시**: 보조 소스 장애가 핵심 지표 수집과 리포트 발행을 막지 않으며, 전체 검증 통과 후에만 `latest.json`을 교체합니다.
- **무소음 PC 백업**: 모든 하위 프로세스에 `CREATE_NO_WINDOW`를 적용해 콘솔 창 없이 1일 1회 동기화합니다.

## 로컬 웹 대시보드

Windows 작업 스케줄러(`EconomyHubDashboard`)를 등록하면 로그인 시 콘솔 창 없이 `http://127.0.0.1:8765/`가 백그라운드에서 자동 대기하며, 크롬 북마크로 바로 접속할 수 있습니다.

```powershell
# 로그인 시 무창 자동 실행 등록 / 해제
powershell -ExecutionPolicy Bypass -File .\scripts\register_autostart.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\unregister_autostart.ps1

# 수동 제어
python scripts\server_control.py status
```

## 로컬 테스트

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```
