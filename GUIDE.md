# Economy Hub 운영 및 아키텍처 가이드

> 최종 갱신: 2026-12-20  
> 로컬 루트: `D:\AI\Economy-Hub` · 원격 저장소: `https://github.com/didofidomk-del/economy-hub`

---

## 1. 작업 개요 및 설계 배경

**Economy Hub**는 공식 국내외 경제 통계 기관의 원천 수치를 클라우드에서 매일 무인 수집·검증하고, PC로 하루 1회 조용히 백업한 뒤 **① 정형 일간 브리핑(MD/PDF), ② 경량 로컬 웹 대시보드, ③ Antigravity 로컬 MCP(`economy-hub`)** 3가지 채널로 활용하는 2계층 하이브리드 경제 데이터 허브입니다.

### 기존 구조(`economy-research`) 대비 핵심 개선
| 항목 | 기존 구조 | Economy Hub (현행) |
|---|---|---|
| **수집 전략** | 전수 통계 DB 미러링 시도 (1,800+ 표, 2,300만+ 기간) | **2계층 하이브리드** (1계층 정선 217개 + 2계층 32.7만 카탈로그 기반 온디맨드 공식 API 캐시) |
| **GitHub Actions** | 워크플로 8개 분산 운영 | **단일 워크플로 1개** (`daily.yml`) |
| **장애 내성** | 외부 사이트·RSS 1곳 실패 시 전체 중단 + `pending` 고착 | **소스별 장애 격리** (필수 코어 통과 시 정상 발행 + 미갱신 소스 투명 표기) + **`latest.json` 원자적 교체** |
| **에러 진단** | 모든 예외를 일반 문구 1줄로 은폐 | API 키만 마스킹하고 실패 단계·소스·원인을 투명 기록 |
| **PC 백업** | 매시간 실행 + 콘솔창(`rclone`/`git`) 10~20개씩 팝업 | **하루 1회**(미수신 시 로그인 1회 보충) + `CREATE_NO_WINDOW` (**콘솔창 0개**) |
| **데이터 조회** | 매번 7~10MB 정적 HTML 생성·동기화 | 로컬 DB 직접 조회 **경량 웹 대시보드** + **로컬 stdio MCP** |

---

## 2. 전체 작동 방식

```mermaid
flowchart LR
    subgraph Cloud["클라우드 (GitHub Actions · 매일 05:45 KST)"]
        A["1계층 핵심 수집기<br/>12개 공식 기관 · 장애 격리"] --> B["단일 정규화 DB<br/>economy.sqlite3"]
        B --> C["정형 브리핑 생성기<br/>summary.json · MD · PDF"]
    end

    subgraph Drive["Google Drive (economy:hub/)"]
        D["versions/<버전>/<br/>reports/<날짜 리포트><br/>latest.json (원자적 포인터)"]
    end

    subgraph PC["로컬 PC (D:/AI/Economy-Hub)"]
        E["sync_pc.py<br/>1일 1회 무소음 백업<br/>(콘솔창 0개)"] --> F["data/economy.sqlite3<br/>reports/briefing-*.md/.pdf"]
        G["data/catalog.sqlite3 (2계층 FTS5)<br/>data/cache.sqlite3 (온디맨드 캐시)"]
        F --> H["로컬 웹 대시보드<br/>http://127.0.0.1:8765"]
        F --> I["economy-hub MCP<br/>(Antigravity 연동)"]
        G --> H
        G --> I
    end

    C -->|"재다운로드 SHA-256 검증 후<br/>latest.json 원자적 교체"| D
    D -->|"버전 변경 시 1회 다운로드"| E
    I <-->|"희귀 지표 요청 시<br/>공식 API 1회 호출 후 캐싱"| J["공식 기관 API<br/>(FRED·ECOS·BOJ·IMF·OECD·BIS)"]
```

### 단계별 동작 흐름
1. **클라우드 복원**: GitHub Actions(`ubuntu-latest`)가 `economy:hub/latest.json`을 읽어 직전 검증된 `economy.sqlite3.gz`를 내려받고 SHA-256과 `PRAGMA integrity_check`를 확인합니다.
2. **장애 격리 수집**: 13개 소스(필수 코어 2개 + 보조 11개)를 각각 독립 실행합니다.
   - **필수 코어 (`ecos_core`, `ust`)**: 한국은행 핵심 5종(원·달러, 기준금리, CPI, 실업률, 실질 GDP)과 미국 재무부 수익률 곡선(1M~30Y). 필수 코어가 실패하면 게시를 중단하고 Drive의 직전 정상본을 100% 보존합니다.
   - **보조 소스 11개 (`ecos_extra`, `fred`, `ecb`, `twse`, `wdi`, `tw_prices`, `cn_prices`, `imf`, `oecd`, `bis`, `boj`)**: 일부 기관이 일시 장애를 겪어도 전체 실행을 멈추지 않고, 직전 검증 관측값을 유지하면서 리포트 상단과 DB `source_status`에 미갱신 사유를 기록합니다.
3. **정형 리포트 생성 & 원자적 게시**:
   - `summary.json`, `briefing-YYYY-MM-DD.md`, `briefing-YYYY-MM-DD.pdf`(나눔고딕)를 생성합니다.
   - `economy:hub/versions/<버전>/`에 모든 파일을 업로드하고 **재다운로드 SHA-256 검증을 통과한 뒤에만** `economy:hub/latest.json`을 교체합니다. (`pending` 상태 잠금이 없으므로 실패해도 백업·조회가 깨지지 않습니다.)
4. **PC 무소음 백업**: Windows 작업 스케줄러(`EconomyHubSync`)가 `latest.json`을 확인해 새 버전이 있을 때만 내려받고 SHA-256·SQLite 무결성 검사 후 로컬 파일을 원자적으로 교체합니다. 로컬 `cache.sqlite3`와 `catalog.sqlite3`는 절대 덮어쓰지 않습니다.

---

## 3. 업데이트 주기와 시간, 방식

| 작업 | 실행 주체 | 주기 및 시각 (KST) | 실행 방식 | 비고 |
|---|---|---|---|---|
| **1계층 클라우드 수집·리포트 발행** | GitHub Actions (`Economy Hub Daily`) | **매일 05:45** (`cron: "45 20 * * *"`) | `.github/workflows/daily.yml` → `economy_hub.cloud_sync` | Actions 러너 지연을 감안해 08:00 이전 완료 목표. 수동 실행(`workflow_dispatch`) 지원 |
| **PC 단방향 무소음 백업** | Windows 작업 스케줄러 (`EconomyHubSync`) | **매일 08:30** 1회 + **로그인 2분 후** 보충 1회 | `pythonw.exe` → `economy_hub.sync_pc` (`CREATE_NO_WINDOW`) | 동일 버전이면 다운로드 0회 즉시 종료. 원격 삭제 미전파. 로그: `data/sync.log` |
| **2계층 온디맨드 조회·캐싱** | Antigravity (`economy-hub` MCP) | **필요 시 수시 (On-Demand)** | `fetch_official_series` 호출 → 공식 API 1회 조회 → `data/cache.sqlite3` 저장 | 이후 동일 지표 재조회 시 네트워크 없이 로컬 캐시 즉시 반환 (`refresh=true`로 갱신 가능) |
| **로컬 웹 대시보드** | Windows 작업 스케줄러 (`EconomyHubDashboard`) | **Windows 로그인 시 자동 실행** (상시 백그라운드 대기) | `pythonw.exe` → `scripts/server_control.py start` (콘솔창 0개) | 북마크 `http://127.0.0.1:8765/` 클릭만으로 즉시 접속. 재시작·종료: `restart_dashboard.bat` / `stop_dashboard.bat` |

---

## 4. DB 개요 (2계층 하이브리드 구조)

모든 DB는 Python 표준 라이브러리 `sqlite3` 기반이며, 클라우드 백업 DB와 로컬 온디맨드 캐시 DB를 파일 단위로 분리해 충돌을 원천 차단합니다.

### 4.1 1계층: 핵심 정선 DB (`data/economy.sqlite3`)
- **현재 규모 (2026-12-20 기준)**: **44.07 MB** · **12개 공식 기관** · **217개 지표** · **371,570건 관측값** · **37개 국제비교 그룹**
- **10년+ 장기 이력**: ECOS, 미국 재무부, ECB, FRED, TWSE, 세계은행 WDI, 중국·대만 물가의 장기 이력이 적재되어 직전 5년·10년 장기 통계 비교가 즉시 동작합니다.

#### 테이블 구조
| 테이블 / 뷰 | 역할 | 핵심 컬럼 |
|---|---|---|
| `series` | 지표 마스터 메타데이터 | `series_id`(PK), `org`, `code`, `country`(ISO3), `category`, `label_ko`, `label_en`, `freq`(`D/W/M/Q/A`), `unit`, `seasonal_adj`, **`comparable_group`**, `source_url`, `is_core` |
| `observations` | 시계열 관측값 + **수정 이력(Revision)** | `(series_id, period, revision)` PK, `value`, `status`(`observed`/`missing`/`forecast`), `released_at`, `collected_at` |
| `latest_observations` | 기간별 최신 수정본 뷰 | `(series_id, period)` 기준 최신 `revision`만 자동 노출 |
| `collection_runs` | 실행 단위 이력 | `run_id`, `started_at`, `finished_at`, `as_of_kst`, `status`(`ok`/`partial`/`failed`), `core_ok`, `inserted_rows`, `revised_rows` |
| `source_status` | 소스별 성공·실패 감사 로그 | `run_id`, `source_name`, `is_core`, `status`, `series_count`, `obs_count`, `duration_ms`, `error_message`(키 마스킹) |

> **데이터 무결성 규칙**: 동일 `(series_id, period)`에 같은 값이 들어오면 추가하지 않으며(100% 멱등성), 과거 수치가 수정되면 기존 `revision`을 보존한 채 `revision + 1` 행을 누적합니다. 결측값은 0으로 바꾸지 않고 `status='missing', value=NULL`로 구분합니다.

#### 수록 기관별 현황 (217개 지표)
| 기관 | 지표 수 | 주요 내용 | 주기 |
|---|---:|---|---|
| **WDI (세계은행)** | 90 | 주요 10개국(한·미·중·일·독·인·베·인니·캐·호) × 9개 거시지표 | 연 |
| **BIS** | 36 | 주요국 중앙은행 정책금리, 명목/실질 광의 실효환율, 부문별 신용/GDP, 원리금상환비율(DSR) | 월·분기 |
| **IMF** | 18 | 한·미·일 WEO 전망(실적 `observed` / 전망 `forecast` 구분) 및 월간 CPI 전년동월비 | 월·연 |
| **ECB** | 16 | 유로 대비 주요 16개 통화 기준환율 | 일 |
| **ECOS (한국은행)** | 16 | 원·달러/엔/유로, 기준금리, 국고채 3년, 코스피, CPI, 실업률, 실질 GDP, 경상수지, 수출입 금액·물가지수, M2, 가계신용 | 일·월·분기 |
| **UST (미 재무부)** | 13 | 미국 국채 수익률 곡선 전 만기 (1개월~30년) | 일 |
| **OECD** | 9 | 한·미·일 경기선행지수(CLI), 기업신뢰지수(BCI), 소비자신뢰지수(CCI) | 월 |
| **FRED** | 8 | DEXKOUS, 미 국채 2Y/10Y, 광의 달러지수, 미 CPI, 실업률, 실질 GDP, 비농업고용 *(무료 `FRED_API_KEY` 등록 시 자동 갱신)* | 일·월·분기 |
| **BOJ (일본은행)** | 6 | 무담보 익일물 콜금리, 엔·달러(09시/17시/월평균), M2/M3 전년동월비 | 일·월 |
| **NBS (중국)** | 2 | 중국 전국 CPI·PPI 전년동월비 | 월 |
| **DGBAS (대만)** | 2 | 대만 전국 CPI·PPI 전년동월비 | 월 |
| **TWSE (대만증시)** | 1 | 대만 가권지수(TAIEX) 종가 | 일 |

### 4.2 2계층: 경량 카탈로그 DB (`data/catalog.sqlite3`) & 온디맨드 캐시 (`data/cache.sqlite3`)
- **`data/catalog.sqlite3`** (**146.61 MB**, SQLite FTS5 전문 검색 인덱스):
  - 총 **327,615개** 공식 항목 색인: `BOJ` 325,691계열 · `OECD` 1,557표 · `IMF` 234표 · `ECOS` 101개 핵심 코드 · `BIS` 32표
  - 한국어·영어 키워드로 밀리초 단위로 정확한 공식 통계 코드를 검색합니다.
- **`data/cache.sqlite3`** (로컬 전용, 1계층과 동일 스키마):
  - MCP `fetch_official_series`로 조회한 희귀 지표를 자동 보관합니다. PC 백업 시 덮어쓰지 않으므로 사용자가 분석한 지표가 누적됩니다.

---

## 5. 활용 방법 (3가지 채널)

### ① 매일 아침 정형 브리핑 (`reports/`)
- 매일 08:30 이후 `D:\AI\Economy-Hub\reports\`에 `briefing-YYYY-MM-DD.md`와 `briefing-YYYY-MM-DD.pdf`가 자동 백업됩니다.
- 주요 금융·시장 표, 미국 국채 10Y-2Y 금리차, 원·달러 직전 5년·10년 위치 비교, 주요국 최신 거시 지표, 미갱신 소스 현황을 한눈에 확인할 수 있습니다.

### ② 경량 로컬 웹 대시보드 (`http://127.0.0.1:8765/`)
- Windows 작업 스케줄러(`EconomyHubDashboard`)가 **로그인 시 까만 창 없이 백그라운드로 자동 실행**합니다.
- 크롬 즐겨찾기(북마크)에 **`http://127.0.0.1:8765/`**를 저장해 두면 일반 웹사이트처럼 클릭 한 번으로 즉시 접속할 수 있습니다. (수동 재시작·종료: `restart_dashboard.bat` / `stop_dashboard.bat`, 자동 실행 해제: `scripts/unregister_autostart.ps1`)
- **제공 기능**: 한국어/영어/국가/기관/분야/주기 필터 및 컬럼 정렬 · 37개 국제비교 프리셋 · 최대 6개 지표 동시 SVG 그래프(호버 툴팁, `원값`/`지수화(시작=100)` 토글) · 기간별 표 및 Excel 호환 CSV 저장 · **Antigravity 질문 복사** · 데일리 브리핑 열람.

### ③ Antigravity 로컬 MCP (`economy-hub`)
- 글로벌 설정(`~/.gemini/config/mcp_config.json`)에 등록되어 있어 Antigravity 채팅창에서 자유형 분석 질문 시 공식 원천 수치를 직접 조회합니다.
- **제공 도구 6종**:
  1. `search_indicators`: 1계층 핵심 DB 지표 검색
  2. `get_series`: 시계열 관측값 + 직전 5년·10년 장기 통계 조회
  3. `compare_countries`: `comparable_group` 기반 동일 기준 국제비교표 생성 (단위·주기 불일치 시 자동 경고)
  4. `get_latest_briefing`: 최신 클라우드 정형 브리핑 + 미갱신 소스 현황 로드
  5. `search_catalog`: 2계층 32.7만 공식 카탈로그 FTS5 검색
  6. `fetch_official_series`: 1계층에 없는 희귀 지표를 공식 API에서 1회 조회 후 `cache.sqlite3`에 캐싱

---

## 6. 폴더 구조 · 보안 · 운영 관리

```text
D:\AI\Economy-Hub\
├── .github/workflows/daily.yml      # 단일 클라우드 자동 수집·발행 워크플로 (매일 05:45 KST)
├── src/economy_hub/
│   ├── db.py                        # 단일 정규화 SQLite 스키마·업서트·무결성 검사
│   ├── registry.py                  # 1계층 정선 지표 레지스트리 및 comparable_group 정의
│   ├── ecos_catalog.json            # 한국은행 ECOS 101개 검증 코드표
│   ├── collectors/                  # 기관별 장애 격리 수집기 7개 모듈
│   ├── pipeline.py                  # 1계층 수집 오케스트레이터
│   ├── briefing.py                  # summary.json · Markdown · PDF 브리핑 생성기
│   ├── cloud_sync.py                # Google Drive 복원 및 latest.json 원자적 게시
│   ├── sync_pc.py                   # PC 1일 1회 무소음 단방향 백업
│   ├── catalog.py                   # 2계층 카탈로그 FTS5 빌더·검색기
│   ├── on_demand.py                 # 2계층 공식 API 1회 조회 + cache.sqlite3 캐싱
│   ├── mcp_server.py                # 표준 라이브러리 stdio MCP 서버 (도구 6종)
│   ├── web.py & static/dashboard.html  # 경량 로컬 웹 대시보드
│   └── migrate_legacy.py            # 장기 이력 이관 유틸리티
├── scripts/
│   ├── register_task.ps1            # Windows EconomyHubSync 일일 백업 예약 등록
│   ├── server_control.py            # 대시보드 무창 백그라운드 제어 (start/stop/restart/status)
│   ├── register_autostart.ps1       # Windows EconomyHubDashboard 로그인 자동 실행 등록
│   ├── unregister_autostart.ps1     # Windows EconomyHubDashboard 자동 실행 해제
│   ├── launch_dashboard.py          # 비상 수동 런처
│   └── open_dashboard.vbs           # 비상 수동 실행용 바로가기
├── restart_dashboard.bat            # 대시보드 수동 재시작
├── stop_dashboard.bat               # 대시보드 수동 종료
├── tests/                           # 단위·통합 테스트 15건
├── .private/                        # (Git 제외) rclone OAuth 인증 설정
├── data/                            # (Git 제외) economy.sqlite3, catalog.sqlite3, cache.sqlite3, sync.log
├── reports/                         # (Git 제외) 날짜별 briefing-YYYY-MM-DD.md / .pdf
└── backup/legacy/                   # (Git 제외) 기존 자산 보존본
```

### 보안 및 선택 설정
- **Git 추적 차단**: `.gitignore`가 `.private/`, `data/`, `reports/`, `backup/`, `*.sqlite3`, `*.conf`, `*.pdf` 등을 모두 차단합니다.
- **GitHub Actions 시크릿**:
  - 필수 등록 완료: `ECONOMY_CONFIG_B64` (Drive `rclone` 설정), `ECOS_API_KEY` (한국은행 ECOS)
  - 선택 추가 가능: `FRED_API_KEY` ([FRED 무료 API 키](https://fred.stlouisfed.org/docs/api/api_key.html) 발급 후 저장소 시크릿에 등록하면 FRED 8개 지표의 매일 갱신과 미국 국채 10Y-2Y 금리차 5년·10년 장기 통계까지 자동 활성화)
- **운영 점검 명령**:
  - 로컬 동기화 로그 확인: `D:\AI\Economy-Hub\data\sync.log`
  - 전체 테스트 실행: `$env:PYTHONPATH = "src"; python -m unittest discover -s tests -v`
