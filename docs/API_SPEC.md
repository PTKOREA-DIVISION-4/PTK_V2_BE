# PTKOREA Factbook Generator — 백엔드 API 명세서 (Frontend UI/UX 설계 기준서)

> **문서 목적**: 프론트엔드 UI/UX 디자이너 및 Next.js 개발자가 복잡한 리서치·검수·시사점·출력 화면을 직관적으로 설계하고 바로 연동할 수 있도록, 5단계 워크플로우 화면별 엔드포인트, 상태 전이, UI 가이드 필드, 에러 처리 규약 및 실제 JSON 예시를 정리한 공식 API 명세서입니다.
>
> - **Base URL (Local)**: `http://localhost:8000`
> - **API Prefix**: `/api/v1`
> - **정적 미디어 미리보기**: `GET /media/{project_id}/{filename}` (로컬 아카이빙된 SNS 썸네일·차트·캡처 이미지)
> - **Swagger UI**: `GET /docs` | **OpenAPI JSON**: `backend/docs/openapi.json`

---

## 1. 프론트엔드 공통 규약 & UX 방어 원칙

### 1.1 멱등성 & 중복 클릭 방어 (`Idempotency-Key`)
- `POST /collections/run`, `POST /collections/retry` 등 비동기 작업 생성 API 호출 시 프론트엔드는 요청마다 UUID 기반 `Idempotency-Key` 헤더를 생성해 전송합니다.
- 네트워크 순단으로 재시도하더라도 동일한 `Idempotency-Key`가 오면 백엔드가 중복 Job을 띄우지 않고 기존 `JobStatusResponse`를 반환합니다.

### 1.2 표준 에러 응답 (`ErrorEnvelope`) 및 UI 액션 매핑
모든 4xx/5xx 에러는 아래 고정 구조로 반환되므로 프론트엔드는 별도 분기 없이 토스트/모달에 `message`와 `user_action_hint`를 노출하면 됩니다.

```json
{
  "error": {
    "code": "QC_BLOCKED",
    "message": "사전 품질 검증(QC)에서 차단 항목(BLOCKER)이 발견되어 PPTX를 생성할 수 없습니다.",
    "user_action_hint": "차단 사유를 확인하고 누락된 장표나 근거를 보완해 주세요.",
    "details": [
      {
        "gate_code": "REQUIRED_SECTIONS",
        "severity": "BLOCKER",
        "message": "필수 목차 섹션이 누락되어 출력할 수 없습니다: 4_CONSUMER",
        "target_section": "4_CONSUMER",
        "target_slide_id": null,
        "user_action_hint": "누락된 섹션을 포함하여 장표 초안을 다시 생성해 주세요."
      }
    ],
    "retryable": false
  }
}
```

| 에러 코드 (`code`) | HTTP | `retryable` | 프론트엔드 권장 UX 처리 |
| :--- | :---: | :---: | :--- |
| `REQUEST_VALIDATION_ERROR` | 422 | `false` | 폼 필드 하단 인라인 유효성 메시지 표시 |
| `RESOURCE_NOT_FOUND` | 404 | `false` | 안내 모달 후 프로젝트 대시보드(`/`)로 이동 유도 |
| `JOB_ALREADY_RUNNING` | 409 | `false` | `details[0].active_job_id`로 진행률 폴링 즉시 재연결 |
| `QC_BLOCKED` | 400 | `false` | `details`의 `target_section` / `target_slide_id`로 "바로 보완하기" 링크 제공 |
| `EXTERNAL_API_ERROR` | 502 | `true` | 에러 배너 + `[선택 소스 재시도]` 버튼 활성화 |

### 1.3 공통 워크플로우 네비게이션 배지 (`workflow_meta`)
`GET /api/v1/projects/{project_id}/summary` 및 `research-plan` 응답에 포함되는 `workflow_meta`로 상단 스텝 네비게이션 배지와 **"이번 단계에서 결정할 일"** 안내 문구를 그대로 렌더링합니다.

```json
{
  "current_stage": "COLLECT",
  "plan_confirmed": true,
  "total_sources_count": 48,
  "pending_sources_count": 12,
  "approved_sources_count": 30,
  "rejected_sources_count": 6,
  "total_slides_count": 9,
  "unreviewed_slides_count": 4,
  "missing_sections": [],
  "can_export": true,
  "next_step_hint": "미검토 장표 4건을 확인하고 기획자 코멘트를 반영해 주세요."
}
```

---

## 2. 워크플로우 5단계 화면별 API 상세 명세

### Step 0. 프로젝트 설정 (`/projects/new`, `project-setup`)
> **핵심 UX**: 단일 브랜드 × 단일 주력 제품 원칙 강제, 산업군 선택 시 분석 트랙(`REVIEW_CENTRIC` vs `MARKET_CENTRIC`) 자동 분기, SNS URL 플랫폼 자동 감지.

#### 1) 키워드·해시태그 & 트랙 AI 추천
- `POST /api/v1/projects/recommend-keywords`
- **Request**:
```json
{
  "brand_name": "알파브랜드",
  "product_name": "알파에센스 6세대",
  "product_category": "에센스",
  "industry_category": "뷰티/화장품",
  "competitor_brands": ["베타브랜드", "감마브랜드"]
}
```
- **Response (`200 OK`)**: `recommended_groups` (OWN / COMPETITOR / INDUSTRY 3종 — OWN 은 `브랜드 + 제품`, COMPETITOR·INDUSTRY 는 `product_category` 축. 카테고리가 없으면 제품 일반어), `suggested_naver_shopping_category_id` (`"50000002"`), `suggested_analysis_track` (`"REVIEW_CENTRIC"`).

#### 2) 새 프로젝트 생성
- `POST /api/v1/projects`
- **Request**:
```json
{
  "name": "2026 하반기 알파브랜드 알파에센스 팩트북",
  "brand_name": "알파브랜드",
  "product_name": "알파에센스 6세대",
  "product_category": "에센스",
  "industry_category": "뷰티/화장품",
  "period_start": "2026-06-01",
  "period_end": "2026-11-25",
  "competitors": [
    { "brand_name": "베타브랜드", "product_name": "베타뱅크 크림" },
    { "brand_name": "감마브랜드", "product_name": "리페어 세럼" }
  ],
  "sns_accounts": [
    {
      "owner_type": "OWN",
      "brand_label": "알파브랜드",
      "account_url": "https://www.instagram.com/sulwhasoo.official/"
    },
    {
      "owner_type": "COMPETITOR",
      "brand_label": "베타브랜드",
      "account_url": "https://www.instagram.com/laneige_kr/"
    }
  ],
  "keyword_groups": [
    {
      "group_type": "OWN",
      "label": "알파브랜드 알파에센스",
      "keywords": ["알파브랜드", "알파에센스", "알파에센스 6세대"],
      "hashtags": ["#알파브랜드", "#알파에센스"]
    }
  ]
}
```
- **Response (`201 Created`)**: 생성된 `ProjectResponse` (`id`, 자동 분기된 `analysis_track`, 자동 추출된 SNS `platform`/`handle`, 초기 `current_stage: "PLAN"`).
- `sns_accounts[].platform` 은 `account_url` 도메인으로 자동 감지한다: `INSTAGRAM` · `YOUTUBE` · `TIKTOK` · `X` (x.com, twitter.com) · `FACEBOOK` (facebook.com, fb.com). 그 밖의 주소는 `OTHER` 이며 수집하지 않는다.

#### 3) 기타 프로젝트 관리 API
- `GET /api/v1/projects`: 전체 프로젝트 목록
- `GET /api/v1/projects/{project_id}`: 상세 설정
- `GET /api/v1/projects/{project_id}/summary`: 프로젝트 + `workflow_meta` + `api_readiness` (각 API 키 준비 여부 boolean)
- `PATCH /api/v1/projects/{project_id}`: 설정 수정
- `DELETE /api/v1/projects/{project_id}`: 삭제

---

### Step 1. 조사 계획 (`/projects/[id]/plan`, `research-plan`)
> **핵심 UX**: 0~5장 목차별 조사 항목 On/Off 토글, 수집 커뮤니티 선택(`dcinside`, `fmkorea`, `theqoo`, `clien`, `naver_blog`, `naver_cafe`), 데이터랩 비교 그룹 미리보기 확인 후 확정.

#### 1) 조사 계획 조회
- `GET /api/v1/projects/{project_id}/research-plan`
- **Response (`200 OK`)**: `analysis_track`, `is_confirmed`, `target_communities`, `datalab_groups_config`, `estimated_duration_seconds`, `items` (`0_OVERVIEW`..`5_SUMMARY_CONCLUSION`별 항목 목록), `workflow_meta`.

#### 2) 조사 계획 확정 저장
- `PUT /api/v1/projects/{project_id}/research-plan`
- **Request**:
```json
{
  "is_confirmed": true,
  "target_communities": ["theqoo", "dcinside", "fmkorea", "naver_blog", "naver_cafe"],
  "items": [
    { "item_key": "own_sns_top5_and_collab", "is_enabled": true },
    { "item_key": "consumer_voc_and_kbf", "is_enabled": true }
  ]
}
```

---

### Step 2. 자료 수집 & 일괄 검수 (`/projects/[id]/collect`, `data-collection`)
> **핵심 UX**: 비동기 진행률 모니터링(폴링/SSE) + 실패 소스만 선택 재시도 + 수집 인덱스 테이블에서 **일괄 채택/제외** + 슬라이드오버 원문 뷰어(`highlight_spans` 형광펜 표시).

#### 1) 다중 소스 비동기 수집 시작 & 부분 재시도
- `POST /api/v1/projects/{project_id}/collections/run` (`Header: Idempotency-Key`)
  - Body (선택): `{ "force_refresh": false, "selected_sources": null }`
  - Response (`202 Accepted`): `JobStatusResponse` (`id: job_id`, `subtasks` 6개: `perplexity_research`, `naver_datalab`, `sns_official_top5`, `creator_collab`, `keyword_trend`, `community_voc`, `media_archiving`, `creative_analysis`, `award_case_study` 등 — 전체 목록은 `ALL_COLLECTION_SUBTASKS`).
- `POST /api/v1/projects/{project_id}/collections/retry`
  - Body: `{ "subtask_keys": ["community_voc"], "force_refresh": true }`
  - `community_voc` 는 국내 커뮤니티·블로그·카페(Apify)와 함께 해외 커뮤니티 Reddit 검색(ScrapeCreators)도 수집한다. Reddit 자료는 `provider: "SCRAPECREATORS"`, `channel: "reddit"`, `section_code: "4_CONSUMER"` 로 저장되며, 제목·본문에 자사·경쟁사 브랜드 이름이 나오는 글만 남긴다. `metadata_json` 에 `brand_name`, `subreddit`, `score`(추천수), `num_comments` 가 들어간다. 인용문이 외국어이면 수집 단계에서 한국어로 번역해 `metadata_json.ko_quote` 에 저장한다 (원문 `evidence_quote` 는 그대로). 소비자 장표는 번역이 있으면 `(번역) …` 으로 인용한다.
  - `sns_official_top5` 의 X·Facebook 공식 계정 자료는 `channel: "x" | "facebook"` (계정 규모는 `"x_profile" | "facebook_profile"`) 로 저장된다. Facebook 은 공개 목록이 반응 합계만 주므로 `likes` 에 반응 합계가 들어간다. 자사 틱톡·X·페이스북 게시물이 있으면 장표 생성 시 플랫폼별 `slide_type: "OWN_SNS_TOP5"` 장표(유튜브 TOP 5 다음)가 추가되며, 카드 `metadata.platform` 으로 플랫폼을 구분한다.
  - `sns_official_top5` 는 공유 수(TikTok·Facebook 공유, X 리트윗+인용 / 인스타그램·유튜브는 미제공 0)와 급성장 지표를 함께 저장한다 (추가 API 호출 없음). 계정마다 기간 내 게시물 중앙값 대비 반응 2배 이상인 게시물을 최대 3건 골라 `rank_kind: "BREAKOUT"` 으로 따로 저장한다 (기간 내 게시물 5건 미만 계정은 판정 안 함). 누적 TOP 5 에 없는 급성장 게시물은 원문 자료로도 남는다 (`metadata_json.is_breakout: true`). 원문 `metadata_json` 에 `shares`, `views_per_day`, `breakout_ratio`, `engagement_rate_pct`, `growth_basis`(`views`|`reactions`) 가 들어간다.
  - 인스타그램(최대 4쪽)·틱톡(최대 5쪽)·유튜브(최대 2쪽)는 게시물 목록을 여러 쪽 받아 계정당 약 50건까지 수집한다 (쪽당 1크레딧). 쪽 대부분이 조사 기간 시작일보다 오래되면 거기서 멈춘다. 페이스북(4쪽)·X(1회)는 그대로다.
  - 수집할 때마다 기간 내 게시물 수치(조회·좋아요·댓글·공유)를 `sns_post_snapshots` 에 쌓는다 (재수집해도 지우지 않음). 수치 시각 `captured_at` 은 캐시 응답이면 캐시 저장 시각이며, 같은 시각 기록은 다시 남기지 않는다. 다음 수집 때 6시간 이상 앞선 가장 최근 스냅샷과 비교해 `recent_delta`(증가량), `recent_growth_pct`(증가율), `recent_interval_hours`(간격), `recent_growth_ratio`(하루 평균 증가량의 계정 중앙값 대비 배수)를 계산한다. 급성장(BREAKOUT) 판정은 누적 배수(`breakout_ratio`)와 최근 증가 배수 중 큰 값이 2배 이상인 게시물이다.
  - `keyword_trend` 는 공식 계정 밖 일반 콘텐츠를 찾는다. 프로젝트 키워드 그룹(업종 → 자사 → 경쟁사 순, 최대 6개, 없으면 제품 카테고리·브랜드+제품명)으로 틱톡 키워드 검색(2쪽, 조사 기간 시작일을 덮는 `date_posted`, 좋아요순)과 유튜브 검색(1쪽, `uploadDate`, 인기순 — 게시 시각이 없는 쇼츠는 제외)을, 해시태그 최대 3개(입력값, 없으면 키워드에서 공백 제거)로 틱톡 해시태그 검색(2쪽)을 한다 (수집 1회 약 24크레딧). 캡션·해시태그에 검색어가 없는 결과, 기간 밖 게시물, 연락처(9자리 이상 숫자)를 넣은 홍보글, 조회 5만 이상인데 반응률 0.05% 미만인 광고 부스팅 게시물(반응 수를 주지 않는 유튜브 검색 결과는 제외)은 버리고, 하루 평균 조회 순(직전 수집 대비 최근 증가 배수 2배 이상이면 먼저)으로 상위 8건을 `rank_kind: "KEYWORD"`, `owner_type: "INDUSTRY"` 로 저장한다. 원문 자료는 `section_code: "5_TREND_BENCHMARK"`, `channel: "tiktok_keyword" | "youtube_keyword"`, `metadata_json` 에 `matched_term`, `author`, `author_followers`, `hashtags`, 성장 지표가 들어간다. 관련 검색 결과 전체는 스냅샷으로 쌓여 다음 수집의 최근 증가 계산에 쓰인다. 공식 SNS 재수집은 이 자료를 지우지 않는다.
  - 키워드 발굴 게시물이 있으면 장표 생성 시 트렌드 섹션 5-1 해시태그 장표 다음에 `slide_type: "KEYWORD_SNS_TRENDS"` 장표(카드 최대 5개, `SNS_TOP5_CARD` — `metadata` 에 `rank_kind: "KEYWORD"`, `matched_term`, `author`, 성장 지표)가 추가된다.
  - `creative_analysis` 는 `media_archiving` 다음에 돈다(썸네일을 함께 보고 평가하기 위해). 장표에 나가는 SNS 게시물(키워드 발굴 → 급성장 → 누적 TOP 순, 주소 기준 중복 제거, 최대 60건)의 썸네일(긴 변 768px JPEG)·캡션·지표를 10건씩 묶어 Claude 가 5기준을 1~5점 + 근거 한 줄로 평가한다. 기준 키: `visual`(비주얼·연출), `storytelling`(기획·스토리텔링), `season_context`(시즌·문화 맥락), `meme_trend`(밈·트렌드 활용), `engagement`(참여·확산 유도). 한 번 평가한 게시물은 주소 기준으로 다시 평가하지 않는다(`force_refresh` 여도 재평가 없음 — 비용 보호). 이어서 시즌·문화 맥락·밈 우수 사례 Perplexity 리서치 4건(원문은 `section_code: "5_TREND_BENCHMARK"`, `channel: "season_meme_research"`)과 Claude 종합 1회(공통 패턴 3문장, 시즌·밈 사례 최대 5건 — 리서치 인용 URL 에 없는 출처의 사례는 버림)를 저장한다. 첫 수집 약 $0.2~0.3, 재수집은 새 게시물 평가와 리서치·종합만.
  - 크리에이티브 평가가 3건 이상이면 키워드 발굴 장표 다음에 `slide_type: "SNS_CREATIVE_ANALYSIS"`(5기준 × 묶음(자사·경쟁사별·키워드 발굴) 평균 `MARKETING_HEATMAP` + 기준별 최고 평가 사례 표), 시즌·밈 사례가 2건 이상이면 `slide_type: "SEASON_MEME_CASES"`(사례 표, bullet 마다 출처 URL) 장표가 추가된다. 시즌·밈 리서치는 5-2·5-3 사례 장표에는 쓰지 않는다.
  - `award_case_study` 는 광고제 수상작·우수 캠페인 Case Study 를 만든다. ① 발굴: Perplexity 3건(글로벌 크리에이티브 광고제 / 효과 광고제 / 국내·아시아 광고제, 기간 필터 없음 — 원문 저장 안 함) ② Claude 가 업종 관련 수상 캠페인 최대 4건 선정(선정 출처가 발굴 인용 URL 에 없으면 버림) ③ 캠페인마다 Perplexity 심층 리서치 1건(원문은 `section_code: "5_TREND_BENCHMARK"`, `channel: "award_case_research"`) ④ 리서치에 유튜브 케이스 필름이 있으면 자막(최대 3,000자, ScrapeCreators) ⑤ Claude 가 11개 항목(`background`, `objective`, `insight`, `creative_idea`, `storytelling`, `usp`, `visual_production`, `differentiation`, `why`, `performance`, `implication`)을 항목별 출처 번호와 함께 정리 — 출처가 인용 URL 에 없는 항목은 `"공개 자료 없음"`, 선정 이유(`why`)에 출처가 없으면 캠페인을 버림 ⑥ 이미지 최대 2장(케이스 필름 썸네일, 출처 페이지 이미지). 결과는 `award_case_studies` 에 저장(재수집 시 교체). 수집 1회 약 $0.16~0.22.
  - 수상 캠페인이 있으면 트렌드 섹션 5-3 다음에 `slide_type: "AWARD_CASE_OVERVIEW"`(캠페인 비교 표 + 시사점, bullet 마다 출처 URL) 1장과 캠페인마다 `slide_type: "AWARD_CASE_DETAIL"` 2장(11개 항목을 5·6행 표로 나눔, 나누지 않는 장표)이 추가된다. 상세 장표의 `TREND_CASE_DETAIL` 에셋 `metadata` 에 `reference_images`, `case_film_url`, `item_sources`(항목 키 → 출처 URL), `is_award_case: true` 가 들어간다.
  - 급성장 게시물이 있으면 장표 생성 시 `slide_type: "OWN_SNS_BREAKOUT"`(자사, 1-7 협업 장표 앞) · `"COMPETITOR_SNS_BREAKOUT"`(경쟁사, 3-4 SNS TOP 5 다음) 장표가 추가된다. 카드는 `SNS_TOP5_CARD` 이며 `metadata` 에 `rank_kind: "BREAKOUT"`, `breakout_ratio`, `views_per_day`, `shares`, `growth_basis`, `outside_cumulative_top`(누적 TOP 5 밖 여부), `recent_delta`·`recent_growth_pct`·`recent_interval_hours`·`recent_growth_ratio`, `breakout_reason`(`CUMULATIVE`|`RECENT` — 어느 배수가 컸는지) 이 들어간다.

#### 2) 작업 진행률 폴링 / SSE 스트리밍 / 취소
- `GET /api/v1/jobs/{job_id}` (2초 간격 폴링 권장)
- `GET /api/v1/jobs/{job_id}/stream` (실시간 `text/event-stream` SSE 지원)
- `POST /api/v1/jobs/{job_id}/cancel`
- **Job 상태 Enum**: `PENDING` | `RUNNING` | `PARTIAL_SUCCESS` (일부 소스 실패, 나머지 확인 가능) | `COMPLETED` | `FAILED` | `CANCELLED`.

#### 3) 수집 인덱스 테이블 + 필터별 카운트(`facets`) 조회
- `GET /api/v1/projects/{project_id}/sources?section_code=4_CONSUMER&channel=theqoo&review_status=PENDING&q=보습&page=1&page_size=30`
- **Response (`200 OK`)**: `items` (`SourceItemSummary[]`), `facets` (탭/필터 칩 숫자 배지용 `by_review_status`, `by_section`, `by_channel`, `by_provider`), `total`.
  - `sentiment`: `POSITIVE` | `NEGATIVE` | `NEUTRAL` | `MIXED`. 소비자 게시글(`4_CONSUMER`, 리서치 보고서 제외)은 장표 생성 때 전체를 AI 가 판정해 저장한다. 판정 전이면 기본값 `NEUTRAL`.
  - `voc_keyword`: 소비자 게시글의 반응 키워드(같은 뜻끼리 묶은 대표 키워드, 예: `"흡입력"`). 판정 전이거나 `NEUTRAL` 이면 `null`. 판정 원본은 상세 조회 `metadata_json.voc` (`sentiment`, `keyword`, `theme`, `quote`). `quote` 는 비중립 글에서 AI 가 원문 그대로 뽑은 반응 문장으로, 원문과 글자 대조를 통과한 경우에만 채워진다 (아니면 빈 문자열).
  - `brand_excluded`: 분석 제외 브랜드(`excluded_brands`) 원문으로 판정돼 장표 생성에서 빠지는 원문이면 `true`. 판정은 장표 생성 때 이뤄지며 근거는 상세 조회 `metadata_json.brand_exclusion` (`excluded`, `verdict`: `KEEP`/`EXCLUDE`, `by`: `RULE`/`AI`, `reason?`). 목록이 바뀌면 다시 판정할 때까지 `false`.
  - `evidence_quote` 는 블로그 검색 발췌에 섞인 화면 문구(`카테고리 이동 {블로그 이름} ·`, 이웃추가 등)를 지우고 내려준다.

#### 4) 수집 원문 전문 & 형광펜 하이라이트 상세 조회 (슬라이드오버용)
- `GET /api/v1/projects/{project_id}/sources/{source_id}`
- **Response (`200 OK`)**:
```json
{
  "id": "src_001",
  "section_code": "4_CONSUMER",
  "provider": "APIFY",
  "channel": "theqoo",
  "title": "알파에센스 6세대 한 달 실사용 솔직 후기",
  "content": "건조한 환절기에 첫 단계로 쓰면 속건조가 확실히 잡혀요. 향도 은은해서 재구매 의사 있습니다.",
  "evidence_quote": "건조한 환절기에 첫 단계로 쓰면 속건조가 확실히 잡혀요.",
  "highlight_spans": [
    { "start": 0, "end": 34, "quote": "건조한 환절기에 첫 단계로 쓰면 속건조가 확실히 잡혀요." }
  ],
  "review_status": "PENDING",
  "media_assets": []
}
```
> **UI 팁**: `content` 문자열에서 `highlight_spans[i].start` ~ `end` 구간을 `<mark>` 태그로 강조하면 LLM이 추출한 근거 문장이 원문 어디에 있는지 기획자가 1초 만에 검증할 수 있습니다.

#### 5) 일괄 채택 / 일괄 제외 (Bulk Action)
- `PATCH /api/v1/projects/{project_id}/sources/bulk`
- **Request**:
```json
{
  "source_ids": ["src_001", "src_002", "src_003"],
  "review_status": "APPROVED",
  "filter_all_matching": false
}
```
  *(현재 필터에 걸린 전체 항목을 한 번에 채택하려면 `filter_all_matching: true`, `filter_section`/`filter_channel` 전달)*

#### 6) 정량 데이터랩 & SNS TOP 5 전용 뷰 조회
- `GET /api/v1/projects/{project_id}/datalab`: 검색어 트렌드·쇼핑 인사이트 시계열, **검색 점유율(`share_of_search_pct`)**, 증감률, 피크 시점, **`methodology_note`**.
- `GET /api/v1/projects/{project_id}/sns-top5`: 기간 필터링된 `own_top_posts`, `competitor_top_posts`, `creator_collabs`, `breakout_posts`(급성장 게시물, 자사·경쟁사 — TOP 5 와 같은 게시물이 겹칠 수 있음), `keyword_posts`(키워드·해시태그 발굴 게시물 — `owner_type: "INDUSTRY"`, `brand_label` = 걸린 검색어, `rank_kind: "KEYWORD"`) 및 로컬 아카이빙된 `media_asset` 정보. 게시물마다 `creative`(5기준 `scores`: `{기준 키: {score, reason}}`, `summary`, `used_image` — 평가 전이면 `null`), 최상위에 `creative_summary`(`headcopy`, `patterns`, `cases`: 시즌·밈 우수 사례 — 평가 전이면 `null`).
- `GET /api/v1/projects/{project_id}/award-cases`: 광고제 수상작 Case Study `project_id`, `cases[]`(순위 순) — `rank_order`, `brand`, `campaign`, `award`, `headline`, `items`(항목 키 → `{text, source_url}` — 출처 없으면 `text: "공개 자료 없음"`, `source_url: null`), `case_film_url`, `images`(`{local_path, caption, source_url}`), `sources`(URL 목록). 수집 전이면 빈 목록.
  - 게시물마다 `shares`(공유 수), `views_per_day`(게시 후 하루 평균 조회 — 조회 미제공 계정은 좋아요+댓글+공유), `breakout_ratio`(계정 기간 내 중앙값 대비 배수, 표본 부족 시 `null`), `growth_basis`(앞 두 지표의 기준 `views`|`reactions`), `recent_delta`·`recent_growth_pct`·`recent_interval_hours`·`recent_growth_ratio`(직전 수집 대비 — 직전 수집이 없으면 `null`), `rank_kind`(`TOP`|`BREAKOUT`) 가 추가됐다. 기존 필드는 그대로다.

---

### Step 3. 검토·시사점 & 코멘트 윤문 (`/projects/[id]/review`, `fact-review`)
> **핵심 UX**: `0~5장` 슬라이드 카드 목록 검토, 기획자 코멘트 입력 후 **AI 윤문 전/후 Diff 비교 카드** 확인 뒤 `[반영]`/`[원복]`, 현황 요약 **2장 vs 4장 분할 모드 전환**, 섹션 일괄 검토 완료.

#### 1) 0~5장 장표 초안 생성 & 조회
- `POST /api/v1/projects/{project_id}/slides/generate` (`{ "summary_split_mode": "SPLIT_2", "use_approved_only": true }`)
  - 생성 시작 때 아직 판정하지 않은 소비자 게시글을 50건씩 묶어 AI(Claude)가 감성·반응 키워드·반응 문장(비중립만, 원문 대조)을 판정하고 원문에 저장한다. 한 번 판정한 원문은 다시 판정하지 않는다. 새 판정이 있으면 키워드를 같은 뜻끼리 묶는 호출 1회가 더해진다. 반응 문장이 없던 이전 판정분은 비중립 글만 한 번 보충한다. 소비자 원문 150건 기준 첫 생성 약 $0.23.
  - 2건 이상 언급된 반응 키워드가 있으면 소비자 섹션에 `slide_type: "CONSUMER_VOC_KEYWORDS"`(4-3. 긍정·아쉬움 반응 키워드 순위) 1장이 추가된다. 표 `["구분", "반응 키워드", "언급 수", "비중"]`, 방향별로 2건 이상 언급된 키워드 상위 4개. 아쉬움은 부정·혼합 반응, 비중은 같은 방향 발화 중 비율. 한쪽에 반복 언급 키워드가 없으면 그쪽 행은 없고 헤드카피·불릿에 "반복 언급 없음 (N건)", 같은 방향 발화가 10건 미만이면 불릿에 "(표본 적음)" 이 붙는다. 기존 4-3~4-5 는 4-4~4-6 으로 바뀐다.
  - `CONSUMER_VOC_VOICES`(4-4. 실발화 원문)는 상위 키워드마다 대표 발화 1건을 쓴다 (1건 키워드 포함). 검증된 반응 문장이 있는 글 → 없으면 인용문 20~120자이고 키워드가 직접 들어간 글, 각 단계에서 가장 최근 게시글. 둘 다 없으면 그 키워드의 발화는 넣지 않는다. 해외 원문은 반응 문장 대신 번역 인용을 쓴다. 셀은 `"[키워드 N건, 채널] 인용문"`, 선정 기준은 `footnote` 에 적힌다. 이 두 장표의 표는 AI 합성 단계가 덮어쓰지 않고, AI 가 쓰는 소비자 장표 헤드카피·불릿은 같은 키워드 순위를 따르도록 순위를 함께 넘긴다.
- `GET /api/v1/projects/{project_id}/slides`
  - `kpi_cards[]` (`KpiCard`): `label`, `value`, `delta`, `basis`(범위, 기간, 출처 — 최대 48자), `source_name`(언론사·기관), `source_url`(수치 원문 링크).
    - `source_url` 은 실제 수집한 근거 URL(원문·인용·SNS·팩트)과 일치할 때만 채워지고, 아니면 `null` 이다. PPTX 에서는 `basis` 가 이 링크로 걸린다.
  - `bullets[].source_url` 도 같은 기준으로 검증된다. 정확한 출처를 모르면 `null` (같은 섹션의 다른 링크를 대신 붙이지 않는다).
  - `evidence_map[]` (`EvidenceGroup`, 장표 요소별 근거 지도 — 지금은 소비자 섹션 `4_CONSUMER` 장표만 채워지고 나머지는 `[]`):
    - `element`: `CHART`(차트) · `TABLE`(표) · `BULLETS`(핵심 발견). 장표에 실제로 있는 요소만 내려온다 (AI 가 표를 안 채운 장표는 표 근거가 없다).
    - `label`(예: `브랜드별 감성 비율 차트`), `data_type`: `QUANT`(정량: 게시글 건수 집계) · `QUAL`(정성: 원문 인용·AI 요약), `method`(산출 방법 한 줄)
    - `ai_written`: AI 가 참고 자료를 보고 쓴 요소면 `true`
    - `source_ids`: 이 요소에 직접 쓰인(집계·인용된) 수집 원문 ID (`/sources` 의 `id`)
    - `reference_source_ids`: AI 작성 때 참고로 준 원문 ID (`ai_written=true` 일 때만 채워짐, 직접 인용과 구분)
    - 각주(`footnote`)도 이 지도로 요소별로 나눠 쓴다. 예: `출처: [차트: 수치 집계] 소비자 게시글 42건, 브랜드별 감성 분류 | [표: AI 요약] 리서치 3건, 게시글 12건 참고 | [핵심 발견: 원문 인용] 게시글 2건`
    - 소비자 섹션의 VOC 건수·감성 집계에는 소비자 게시글만 쓴다 (리서치 원문 제외).

#### 2) 슬라이드 수동 편집
- `PATCH /api/v1/projects/{project_id}/slides/{slide_id}` (`headcopy`, `bullets`, `table`, `as_is_to_be`, `review_status` 등 부분 수정)
  - `kpi_cards` 를 보낼 때는 받은 `source_name` · `source_url` 을 그대로 함께 보내야 링크가 유지된다 (빠지면 `null` 로 저장).

#### 3) 기획자 코멘트 AI 윤문 (Diff 프리뷰) & 최종 결정
- `POST /api/v1/projects/{project_id}/slides/{slide_id}/apply-comment`
  - Request: `{ "raw_comment": "2030 입문자 관점에서의 첫 안티에이징 소구 필요성을 리드 문장에 강조해줘", "auto_apply": false }`
  - Response (`CommentDiffResponse`): `comment_id`, `refined_comment`, `before_draft` (`headcopy`, `bullets`, `as_is_to_be`), `after_draft`.
- `POST /api/v1/projects/{project_id}/slides/{slide_id}/comments/{comment_id}/decide`
  - Request: `{ "decision": "APPLY" }` 또는 `{ "decision": "REVERT" }`

#### 4) 현황 요약(Summary) 2장 ↔ 4장 분할 전환 & 섹션 일괄 승인
- `PATCH /api/v1/projects/{project_id}/summary-split` (`{ "summary_split_mode": "SPLIT_4" }`)
- `POST /api/v1/projects/{project_id}/sections/{section_code}/approve`

---

### Step 4. 사전 QC 검증 & 팩트북 PPT 출력 (`/projects/[id]/export`, `ppt-export`)
> **핵심 UX**: 출력 전 4대 QC 게이트 결과를 체크리스트로 노출하고, `BLOCKER`가 있으면 문제 슬라이드 ID/섹션 링크를 눌러 즉시 보완, `PASS`/`WARNING` 시 PPTX 생성 및 다운로드.

#### 1) 사전 QC 점검
- `POST /api/v1/projects/{project_id}/exports/qc`
- **Response (`QcReportResponse`)**:
  - `overall_status`: `PASS` | `WARNING` | `BLOCKER`
  - `can_export`: `boolean`
  - `missing_sections`: `SectionCode[]`
  - `checks`: `[REQUIRED_SECTIONS, NO_EMPTY_SLIDES, EVIDENCE_AND_DATALAB_BASIS, MEDIA_AND_OVERFLOW]` 4대 게이트 상세 결과

#### 2) PPTX 생성 & 바이너리 다운로드
- `POST /api/v1/projects/{project_id}/exports/pptx` (`{ "allow_warnings": true }`) → `ExportRecordResponse` (`id`, `slide_count`, `file_size_bytes`, `download_url`)
- `GET /api/v1/projects/{project_id}/exports` → 출력 이력 목록
- `GET /api/v1/projects/{project_id}/exports/{export_id}/download` → `.pptx` 파일 스트리밍 다운로드

---

### 운영 모니터링 (`/admin/monitor`, 관리자 전용)
> **핵심 UX**: 운영자가 서버에 접속하지 않고 작업 실패 원인·외부 API 연결·API 비용·서버 상태를 한 화면에서 본다.

- **인증**: 모든 요청에 `X-Admin-Token: <ADMIN_TOKEN>` 헤더. 서버에 `ADMIN_TOKEN` 이 없으면 `503 ADMIN_DISABLED`, 토큰이 틀리면 `403 ADMIN_FORBIDDEN`.
- 시각은 UTC(naive) ISO 문자열, 금액은 원화(`cost_krw`). '오늘'·'이번 달'은 KST 기준.

#### 1) 운영 현황
- `GET /api/v1/admin/monitor/overview`
  - `server`: `commit`(배포 커밋 SHA), `app_env`, `started_at`, `uptime_seconds`, `disk`(`total_bytes`·`free_bytes`·`used_pct`), `memory`(`total_bytes`·`available_bytes`·`used_pct`, 리눅스가 아니면 `null`), `load_avg`, `db`(`ok`·`latency_ms`·`error`), `api_keys`(제공사별 키 설정 여부)
  - `jobs`
    - `counts_24h` / `counts_7d`: 상태별 작업 수
    - `running[]`: 진행 중 작업 (`project_name`, `job_label`, `progress_pct`, `elapsed_seconds`, `last_log`, `stalled` = 10분 넘게 갱신 없음)
    - `recent_failures[]`: 최근 7일 `FAILED`·`PARTIAL_SUCCESS` 최대 20건 (`error_message`, `failed_subtasks[]`(`key`·`label`·`error_message`), `finished_at`, `duration_seconds`)
    - `daily_14d[]`: KST 날짜별 끝난 작업 수 (`date`, `COMPLETED`, `PARTIAL_SUCCESS`, `FAILED`, `CANCELLED`)
    - `avg_duration_seconds_7d`: 작업 종류별 평균 소요 시간(완료 작업만)
  - `costs`: `today`·`month`(`cost_krw`·`calls`·`unknown_calls`), `by_provider_month[]`, `top_projects_month[]`(상위 10), `daily_14d[]`(`date`·`cost_krw`·`by_provider`{제공사: 원화}), `provider_labels`(제공사 키 → 표시 이름)

#### 2) 외부 API 연결 점검
- `GET /api/v1/admin/monitor/connectivity`
  - 컨테이너 안에서 각 제공사 기본 주소로 인증 없이 접속해 본다(최대 10초). HTTP 응답이 오면(401·404 포함) `ok: true`.
  - `results[]`: `key`, `label`, `url`, `ok`, `status_code`, `latency_ms`, `error`(예: `연결 시간 초과(10초)`)
  - `history[]`: 최근 점검 최대 60회 (`checked_at`, `latency_ms`{key: ms, 실패면 `null`}). 서버 메모리에만 있어 재배포하면 비워진다.


---

## 3. 최근 스키마 확장 (목차 · 브리프 · 근거 문서 이미지 · QC)

- **표준 목차(`SectionCode`) 순서**: `0_OVERVIEW` → `1_OWN` → `2_MARKET` → `3_COMPETITOR` → `4_CONSUMER` → `5_TREND_BENCHMARK` (5. 트렌드 동향 분석) → `5_SUMMARY_CONCLUSION` (6. 현황 요약·결론)
- **프로젝트 브리프 필드 확장** (`POST /projects`, `PATCH /projects/{id}`, `ProjectResponse`):
  - `target_audience?: string` — 핵심 타겟 연령대·고객층
  - `benchmark_brands?: string[]` — 트렌드 동향 분석 참고 브랜드 목록 (최대 6개, 미입력 시 자동 선정)
  - `brief_note?: string` — 기획자 사전 요청사항
  - `excluded_brands?: string[]` (최대 6개) — 분석에서 제외할 브랜드. 자사와 이름이 비슷한 계열 브랜드(예: `A브랜드` 분석 시 `A브랜드 레드`)를 적는다. 앞뒤 공백·중복·자사 브랜드명과 같은 항목은 서버가 뺀다. 장표 생성 때 이 브랜드만 다루는 원문은 규칙으로, 자사와 함께 언급된 원문은 AI 가 판정해 분석에서 뺀다(원문은 지우지 않음, 목록을 비우면 되돌아옴). Perplexity 리서치·빈칸 재검색 질의와 장표 작성 지시에도 '분석 대상 아님' 문구가 붙고, 제외 브랜드가 자사명을 포함하면 데이터랩 장표 각주에 `계열 브랜드 검색 포함 가능` 이 붙는다. `PATCH` 에 `[]` 를 보내면 목록을 비운다.
  - `product_category?: string` (최대 80자) — 제품 카테고리 (예: `비빔 라면`). 산업군(`industry_category`)과 제품명 사이 단계로, 장표의 `국내 ○○ 시장`·`○○ 카테고리` 문구, 시장·소비자 리서치 질의, 경쟁사·시장 키워드 그룹에 쓰인다. 비어 있으면(이전 프로젝트 포함) 제품명으로 대체. `PATCH` 에 빈 문자열을 보내면 값을 지운다. `POST /projects/recommend-keywords` 요청에도 같은 필드를 받는다.
- **근거 문서 이미지 노출** (`GET /sources`, `GET /sources/{source_id}`):
  - `SourceItemSummary.thumbnail_path?: string` — 크롤링·로컬 아카이빙된 대표 이미지 경로(`/media/{project_id}/{filename}` 변환용)
  - `SourceItemDetail.media_assets: MediaAssetResponse[]` — `DOCUMENT_IMAGE` / `SNS_THUMBNAIL` 목록
- **신규 슬라이드 타입 & QC Gate**:
  - `COMPETITOR_MARKETING_BRAND_DETAIL` (브랜드별 마케팅 6분류 세부 근거), `OWN_SENTIMENT_DEEP_DIVE` (자사 긍정·부정 반응 원인 심층), `TREND_BENCHMARK_CASES` (유사 타겟·카테고리 성공 사례 심층)
  - QC Gate `BRAND_CONSISTENCY`: 브랜드명 오타 및 SNS 리드–본문 브랜드 불일치 검증
