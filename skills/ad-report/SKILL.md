---
name: ad-report
description: 광고 성과 분석·리포트 자동화(ad-report). data/inbox의 광고 CSV(Meta Ads, Google Ads, 직접 만든 CSV 등)를 자동 매핑·검증해 SQLite에 저장하고, ROAS·CPA·CTR·CPC·CVR 분석, 이상 징후 탐지, 예산 재배분 시뮬레이션, 주간·월간 보고서(Google Sheets + HTML)를 만든다. "마케팅 분석 시작하자", "광고 분석", "광고 성과", "캠페인 성과", "ROAS", "CPA", "예산 재배분", "광고비 줄이면", "주간 보고서", "월간 보고서", "마케팅 보고서", "구글 시트에 정리" 같은 요청에 사용한다.
---

# 광고 성과 분석·리포트 자동화

**작업 폴더:** 사용자가 Claude Code를 연 폴더(현재 폴더). 데이터(`data/inbox`), DB(`db/`), 결과물(`output/`), 매핑(`mappings/`), 로그인 파일(`.secrets/`)이 모두 여기에 생긴다. 코드는 플러그인 폴더에 있고 작업 폴더에는 아무것도 설치하지 않는다.
**CLI:** `ad-report <command>` — 모든 출력은 JSON이다.
- 플러그인으로 설치하면 `ad-report`가 PATH에 있다. `command -v ad-report`가 실패하면(저장소를 직접 받아 쓰는 경우) 저장소 루트의 `bin/ad-report`를 쓴다.
- 처음 실행할 때 `~/.ad-report/`에 Python 가상환경을 자동으로 만든다(1~2분). Python 3.10~3.13이 필요하다.

## 절대 규칙

1. **숫자는 직접 계산하지 않는다.** 모든 수치(합계, ROAS, 증감률, 예상 성과)는 CLI 출력이나 SQL 결과에서 그대로 인용한다. 암산·추정 금지.
2. **없는 데이터는 만들지 않는다.** CLI가 `null`/`N/A`/`unavailable_metrics`로 준 지표는 "데이터가 없어 계산 불가"라고 말한다. 플랫폼, 예산, 통화 등도 사용자가 말하지 않았으면 추측하지 않는다.
3. **"이번 달/이번 주"는 오늘이 아니라 데이터의 마지막 날짜 기준이다.** CLI가 그렇게 계산하므로 응답에서 실제 기간(예: 2025-05)을 명시한다. 부분 기간 경고(`current_partial`)가 있으면 반드시 알린다.
4. **예산 시뮬레이션에는 항상 면책 문구**(과거 데이터 기반 가정, 실제 효과 보장 아님)를 붙인다.
5. **개인정보·보안 규칙(아래 섹션)을 모든 단계에서 지킨다.** SQLite MCP의 쓰기 도구(write_query, create_table)는 쓰지 않는다. DB 변경은 CLI로만 한다.

## 데이터 요구사항 (필수 컬럼)

컬럼 **이름은 자유**다(한글·영문, Meta·Google Ads 내보내기 형식 그대로 가능). `map`이 별칭 사전과 유사도로 표준 컬럼에 맞추고, 애매하면 사용자에게 묻는다. 파일 형식은 CSV·TSV·XLSX, 인코딩은 UTF-8·CP949 모두 된다. 한 행 = 하루(또는 한 기간) × 캠페인(또는 광고그룹) 단위의 성과.

| 구분 | 표준 컬럼 | 없으면 |
|---|---|---|
| **필수** | `ad_spend` 광고비 | **적재하지 않는다.** 사용자에게 광고비 컬럼이 어느 것인지 묻고, 정말 없으면 분석할 수 없다고 알린다. |
| **강력 권장** | `date` 날짜 | 전체 기간 합계만 가능. 주간·월간 비교, 추이, 이상 징후, 예산 재배분이 모두 빠진다. |
| **강력 권장** | `campaign_name` 캠페인명 또는 `platform` 매체 | 캠페인·채널별 비교와 분류를 할 수 없다. 매체 컬럼이 없으면 `--platform`으로 지정할 수 있다. |
| 지표용 | `revenue` 매출 | ROAS(매출 ÷ 광고비) 계산 불가 → 예산 재배분은 CPA 기준 |
| 지표용 | `conversions` 전환수 | CPA(광고비 ÷ 전환), CVR(전환 ÷ 클릭) 계산 불가 |
| 지표용 | `clicks` 클릭수 | CPC(광고비 ÷ 클릭), CTR, CVR 계산 불가 |
| 지표용 | `impressions` 노출수 | CTR(클릭 ÷ 노출) 계산 불가 |
| 선택 | `ad_name` 소재(광고 이름) | 있으면 소재별 CTR·CPA·ROAS 순위와 소재 피로(CTR 급락)를 보여 준다. 광고 ID 컬럼은 소재로 쓰지 않는다. |
| 선택 | `ad_group` 광고그룹, `budget` 예산 | 예산 초과 탐지는 `budget` 컬럼이나 `ad-report budgets <budgets.csv>`가 있을 때만 |
| 자동 | 그 밖의 텍스트 컬럼 | 값 종류가 2~30개면 분석 구분(목표·국가·게재 위치 등)으로 자동 인식 |

- 최소 실행 예: `date, campaign_name, ad_spend` 세 컬럼이면 광고비 추이·비중 보고서까지 된다. 전체 리포트(ROAS·CPA·이상 징후·재배분)를 원하면 위 표의 지표용 컬럼 4개를 모두 넣으라고 안내한다.
- 사용자가 "어떤 데이터가 필요해?"라고 물으면 이 표를 보여 준다. `ad-report doctor`의 `data_requirements`에도 같은 내용이 있다.
- 매핑 결과의 `missing_required`가 있으면 진행하지 않는다. `missing_recommended`와 `impact`(빠지는 분석 목록)는 사용자에게 알리고 계속한다.
- 통화 기호는 데이터에서 추측하지 않는다. 사용자가 말하면 `--currency`로 넘긴다.

## 개인정보·보안 규칙

광고 데이터에는 매출·예산 같은 영업 비밀과, 컬럼에 따라 개인정보(이메일·전화번호·고객 ID)가 들어 있을 수 있다. 다음을 반드시 지킨다.

**1. 무엇이 민감한가**
- 원본 데이터: `data/inbox`, `data/processed`의 CSV, `db/adreport.db`, `mappings/*.json`(원본 컬럼명이 담김), `output/` 전체(리포트에 실제 매출·캠페인명이 담김).
- 로그인 정보: `.secrets/` 전체 — Google OAuth `credentials.json`, `token.json`, `service_account.json`, 디스코드 `discord_token.txt`.
- 식별자: 스프레드시트 ID·URL, 디스코드 채널·서버 ID, 사용자 이메일과 이름.

**2. 읽기·출력 금지**
- `.secrets/`의 파일은 **열거나 출력하지 않는다**(cat·Read·grep 모두 금지). 존재 여부는 `ad-report doctor`의 결과로만 확인한다.
- 사용자가 토큰·비밀번호·API 키를 채팅에 붙여 넣으면 그 값을 쓰거나 파일에 저장하지 말고, 유출된 것으로 보고 **재발급(Reset)**을 안내한다. 새 토큰은 사용자가 직접 파일에 넣게 한다.
- 원본 데이터를 대화에 통째로 출력하지 않는다. 확인이 필요하면 `map`의 `samples`(컬럼당 몇 개 값)나 집계 결과만 쓴다.
- 데이터에 개인정보로 보이는 컬럼(이메일, 전화번호, 이름, 주소, 고객·회원 ID, IP)이 있으면 사용자에게 알리고, 매핑에서 "사용 안 함"(`--set "컬럼="`)으로 두고 분석 구분(`--dims`)에서도 뺀다. 이런 값은 리포트·시트·디스코드 어디에도 넣지 않는다.

**3. 외부로 보내기 전 확인**
- 데이터가 컴퓨터 밖으로 나가는 경우는 Google Sheets 기록과 디스코드 전송뿐이다. 둘 다 **사용자가 요청하거나 승인했을 때만** 한다.
- 디스코드 전송 전에 채널, 본문, 첨부 파일을 보여 주고 확인받는다(요청에 이미 명시돼 있으면 생략).
- 스프레드시트 공유(`share_spreadsheet`)는 사용자가 이메일 주소와 권한을 직접 말했을 때만 하고, 기본은 읽기 권한이다.
- 데이터나 리포트 내용을 웹 검색어, 외부 API, URL 파라미터에 넣지 않는다.

**4. git·공개 저장소**
- `ad-report init`은 `data/`, `db/`, `output/`, `mappings/`, `.secrets/` 각각에 `*`만 담긴 `.gitignore`를 만들어 커밋되지 않게 한다. 이 파일을 지우지 않는다.
- 사용자가 작업 폴더를 커밋·공개하려 하면, 먼저 `git status --ignored`로 위 폴더가 제외됐는지 확인하고, 스테이징된 파일에 토큰·스프레드시트 ID·실제 데이터가 없는지 검사한 뒤 진행한다.
- 리포트나 스크린샷을 포트폴리오 등에 공개하려 하면 실제 데이터 대신 공개 데이터셋(Kaggle 등, 라이선스 확인)이나 합성 데이터로 다시 만들자고 제안한다.

**5. 삭제**
- `datasets --delete`, `--replace`, `--fresh`(시트 초기화)는 되돌릴 수 없으니 무엇이 지워지는지 말하고 확인받는다.

## "마케팅 분석 시작하자" 전체 흐름

진행 상황을 단계마다 한 줄로 알려준다 (예: "2/7 컬럼 매핑 확인 중").

### 1. 환경 점검
`ad-report doctor`
- 작업 폴더에 `data/inbox`가 없으면(처음 사용) `ad-report init`을 실행한다. 폴더와 `.gitignore`가 생기고 가상환경이 준비된다. 이어서 **데이터 요구사항** 표를 짧게 보여 준다.
- `inbox_files`가 비어 있으면: "`data/inbox/` 폴더에 분석할 CSV를 넣어 주세요"라고 안내하고 멈춘다.
- 이 세션에서 MCP 도구(`mcp__google-sheets__*`, `mcp__sqlite__*`, `mcp__filesystem__*`)가 보이는지 확인한다. 안 보이면 `/mcp`에서 연결하라고 안내한다(플러그인이 등록). init 직후라면 `/mcp`에서 Reconnect가 필요하다. MCP 없이도 분석과 HTML 보고서는 된다.

### 2. Google 로그인
- `google_credentials`가 "없음"이면: [설치 안내](https://github.com/lcr0605/ad-report-automation/blob/main/docs/SETUP.md)의 Google 단계(Google Cloud에서 OAuth 클라이언트 만들기)를 짧게 요약해 주고, 사용자가 `credentials.json`을 `.secrets/`에 넣을 때까지 시트 단계는 보류한다. **분석과 HTML 보고서는 로그인 없이도 계속 진행한다.**
- `google_token`이 "없음"이면: `ad-report google-login`을 실행한다 → 브라우저에 Google 로그인 창이 뜬다. 로그인 후 사용자에게 `/mcp`에서 google-sheets를 **Reconnect** 해 달라고 요청한다.
- 토큰이 있으면 건너뛴다.

### 3. 파일 선택
inbox에 CSV가 여러 개면 AskUserQuestion으로 분석할 파일을 고르게 한다. 하나면 바로 진행한다.

### 4. 컬럼 매핑
`ad-report map "<파일>"`
- 결과를 표로 보여준다: 원본 컬럼 → 표준 컬럼, 신뢰도, 상태(auto / needs_review / unmapped / ignored).
- `saved_mapping`이 있으면 "이전에 확정한 매핑을 재사용합니다"라고 알리고 5단계로 간다.
- `needs_review`, `missing_required`가 없고 모두 auto면 사용자에게 한 줄로 알리고 `map "<파일>" --accept`로 확정한다.
- 확인이 필요하면 AskUserQuestion으로 묻는다 (컬럼당 하나씩, 최대 4개씩). 선택지에는 제안된 표준 컬럼, "사용 안 함", 그리고 가능한 대안을 넣는다. 표준 컬럼 목록: `date, campaign_name, platform, ad_group, ad_name, impressions, clicks, ad_spend, conversions, revenue, budget`.
- 확정: `map "<파일>" --set "원본컬럼=표준컬럼" "다른컬럼="` (빈 값 = 매핑 해제)
- `suggestion.dimensions`는 표준 컬럼 외에 **분석 구분**(국가·목표·퍼널·게재 위치 등)으로 함께 저장할 컬럼 제안이다. 값 종류가 2~30개인 텍스트 컬럼 중 날짜로 결정되지 않는 것만 고른다. 한 줄로 알리고 그대로 쓴다. 사용자가 빼거나 더하고 싶어 하면 `--dims "country,objective"` (`--dims none`이면 사용 안 함)를 `--accept`/`--set`과 함께 넘긴다.
- `impact`(계산할 수 없는 분석 목록)를 사용자에게 알린다. 플랫폼 컬럼이 없으면 이 파일이 어느 매체 데이터인지 물어보고(모르면 생략) 다음 단계에 `--platform`으로 넘긴다.

### 5. 검증·적재
`ad-report ingest "<파일>" [--platform "Meta Ads"] --move`
- `validation`의 `issues`, `warnings`, `dropped`를 짧게 요약한다 (제외된 행 수와 이유, 중복, 이상값).
- 같은 파일이 이미 있으면 교체(`--replace`)할지 묻는다.
- `overlap`이 있으면 다른 데이터셋과 기간·캠페인이 겹친다고 경고한다.

### 6. 분석
- 리포트의 `revenue_scope`가 있으면, 매출이 구조적으로 없는 그룹(예: 인지도 목표)을 효율 분석(ROAS·이상 징후·분류·예산 재배분)에서 자동으로 뺀 것이다. 사용자에게 무엇을 왜 뺐는지 한 줄로 알리고, 문단에서도 "전체 ROAS"와 "ROAS (매출 대상)"을 구분해 쓴다. 사용자가 원치 않으면 `report --revenue-scope off`.
- `dimensions`는 구분별 성과표(최대 2개)다. 효율 차이가 큰 구분을 근거로 원인 분석을 쓴다.
보고서를 만들기 전에 두 가지를 확인한다 (한 번의 AskUserQuestion으로 묻고, 둘 다 건너뛸 수 있게 한다):
- **목표 ROAS·CPA:** `ad-report targets`로 저장된 목표가 없으면 묻는다. 답하면 `ad-report targets --roas 300 --cpa 20 [--dataset ID]`로 저장한다(ROAS는 %, CPA는 금액). 매체·캠페인별 목표는 `--name "Meta"`. 한 번만 쓸 목표는 `report --target-roas/--target-cpa`.
- **이번 주(기간) 한 일:** 담당자가 한 일을 한 줄씩 받아 `report --done "..." --done "..."`(또는 `--done-file`)로 넘긴다. 모델이 지어내지 않는다. 답이 없으면 비워 둔다.

`ad-report report --kind monthly` (데이터 기간이 4개월 미만이면 `--kind weekly`)
- 사용자가 통화를 알려 줬으면 `--currency "₩"`.
- 리포트에는 `targets`(목표 대비 달성률: ROAS 실제÷목표, CPA 목표÷실제, 달성/근접/미달), `creatives`(소재별 성과, `ad_name`이 있을 때), `action_plan`(다음 기간 할 일, 규칙 기반), `work_log`(담당자 입력)가 들어간다. 액션 플랜은 계산된 결과에서 나온 제안이므로 문단에서 근거 수치와 함께 다듬어 설명하고, 새 숫자를 만들지 않는다.
- 출력의 `brief`로 핵심을 5~8줄로 설명한다: 기간, 핵심 KPI와 증감, 최고/최저 캠페인, 이상 징후, 예산 재배분 요지.
- 그다음 `brief`를 근거로 **분석 문단**을 `narrative_path`에 Markdown으로 쓴다. 양식은 `reference/report_template.md`를 따른다.
- **수치 검증 (필수):** `ad-report verify --report "<report_json>"`
  - `ok: false`면 `issues`에서 `blocking: true`인 항목을 고친다. `mismatch`는 `expected`의 올바른 값으로, `entity_error`는 `found_for`를 보고 대상을 바로잡는다. 고친 뒤 `ok: true`가 될 때까지 다시 실행한다.
  - 경고(`unsupported`, `ambiguous`)는 막지 않지만, 문장에 대상과 지표 이름을 함께 적어 근거가 드러나게 고치는 것이 좋다. 데이터가 아닌 제안 수치는 `10~20%씩`처럼 범위나 '씩'으로 쓴다.
  - 숫자를 쓸 때는 대상 이름과 지표 이름을 숫자 앞에 둔다(예: "Display ROAS 543.1%"). 검증기가 숫자를 그 대상·지표의 값과 대조한다.
  - `html`과 `sheets plan`도 같은 검증을 자동으로 하며, 실패하면 실행되지 않는다. `--skip-verify`는 사용자가 명시적으로 요청할 때만 쓴다.

### 7. 보고서 저장 (HTML + Google Sheets)
**HTML** (항상):
`ad-report html --report "<report_json>" --open` → 브라우저에서 열리고 경로를 알려준다.

**Google Sheets** (로그인되어 있을 때):
1. 스프레드시트 ID: `doctor`의 `spreadsheet_id`가 있으면 사용한다. 없으면 `mcp__google-sheets__create_spreadsheet`(title: "광고 성과 리포트")로 만들고 첫 계획에 `--fresh`를 붙인다.
2. 기존 스프레드시트면 먼저 `mcp__google-sheets__get_spreadsheet_info`를 호출해 탭 목록을 얻고 `{"탭이름": sheetId, ...}` JSON을 `--existing`으로 넘긴다.
3. 계획 생성:
   `ad-report sheets plan --report "<report_json>" --spreadsheet <ID> [--existing '<json>'] [--fresh]`
4. `steps`를 순서대로 실행한다: 각 `file`을 Read로 읽고, 그 안의 `tool`(`update_cells` 또는 `batch_update`)을 `mcp__google-sheets__<tool>`로 `args` 그대로 호출한다. **값을 고치거나 다시 계산하지 말고 그대로 넘긴다.**
   - `needs_row_check`가 있으면: 해당 탭을 `get_sheet_data`(range `A:A`)로 읽어 마지막 행+1을 구한 뒤 `--next-rows '{"탭": 행}'`로 계획을 다시 만든다.
   - 단계가 실패하면 멈추고 오류를 보고한다. 탭 ID 문제면 2번부터 다시 한다.
   - **예외: `sheet`가 `Campaign_Data`인 `update_cells` 단계(원본 데이터)는 MCP로 옮겨 적지 않는다.** 수천 행을 모델이 옮겨 적으면 느리고 틀릴 수 있기 때문이다. 다른 단계를 MCP로 마친 뒤 아래 명령 한 번으로 같은 step 파일을 API로 기록한다(같은 OAuth 토큰 사용, 토큰 내용은 출력하지 않음):
     `ad-report sheets-bulk-write --run <run_dir>`
     출력의 `ok`가 true이고 모든 단계의 `cells`가 나와야 성공이다.
5. 모든 단계가 성공하면 `commit_cmd`를 실행해 기록 이력을 저장한다.
6. 스프레드시트 URL(`url`)과 만든 탭(Campaign_Data, Performance_Analysis, Marketing_Report, 이력 탭 `history_tab`)을 알려준다.

**디스코드 전송** (선택, 사용자가 요청하거나 승인했을 때만):
- 채널 ID는 `ad-report config discord_channel_id`로 읽는다. 없으면 사용자에게 묻고 같은 명령으로 저장한다.
- 보내기 전에 본문과 첨부 파일을 사용자에게 보여 주고 확인받는다(요청에 이미 명시돼 있으면 생략).
- HTML 파일 첨부는 MCP base64로 옮겨 적지 않고 스크립트로 보낸다:
  `ad-report discord-send --file <html> --message "<본문>"`
  `local_bytes`와 `uploaded_bytes`가 같아야 성공이다.
- 이어서 `mcp__discord__discord_read_messages`(limit 1)로 채널에 도착했는지 확인하고 메시지 링크를 알려준다.
- 토큰(`.secrets/discord_token.txt`)은 읽거나 출력하지 않는다. 사용자가 채팅에 토큰을 붙여 넣어도 쓰지 말고 재발급을 안내한다.

Sheets를 쓸 수 없으면 `ad-report export --report "<report_json>"`로 CSV를 저장하고 그 사실을 알린다.

### 8. 마무리
결과 요약: 데이터셋 ID, 분석 기간, 핵심 발견 3가지, HTML 경로, 시트 URL. 이어서 할 수 있는 질문 예시 2~3개를 제안한다.

## 분석 이후 자유 질문

| 질문 유형 | 실행 |
|---|---|
| "ROAS가 가장 낮은 캠페인" | `analyze --section by_campaign` (이번 기간) / 전체 기간은 `by_campaign_all_time` |
| "지난달과 비교" | `analyze --freq month --section current previous change_pct by_campaign` |
| "특정 월/주" | `analyze --freq month --period 2025-03` / `--freq week --period 2025-W12` |
| "CPA 높은 캠페인 공통점" | `analyze --section by_campaign by_platform segments` + 필요시 SQL로 플랫폼·광고그룹 분포 확인 |
| "성과 저하 원인" | `analyze --section anomalies` 의 `diagnosis`(객단가·CVR·CPC·CTR 분해)를 근거로 설명 |
| "광고비 20% 줄이면?" | `optimize --change-pct -20` |
| "예산 재배분해 줘" | `optimize` (총액 유지, 기본 20% 이동) / `--shift-pct 30` |
| "예산 늘리면?" | `optimize --change-pct 15` |
| "목표 ROAS 300%로 잡아줘" | `targets --roas 300` (확인: `targets`, 삭제: `targets --clear`) |
| "소재별 성과 / 어떤 소재가 좋아?" | 최신 리포트 `creatives`의 `rank`·`fatigue`. 없으면 `report` 다시 생성 |
| "이번 주 보고서" | `report --kind weekly` → 6~7단계 |
| "이번 달 요약 보고서" | `report --kind monthly` → 6~7단계 |
| "예산 초과 확인" | 예산 데이터 필요: CSV의 budget 컬럼 또는 `budgets <budgets.csv> [--dataset ID]` 등록 후 `analyze --section anomalies` |
| 임의 집계 | `mcp__sqlite__read_query` 또는 `ad-report query "SELECT ..."`. 뷰 `v_campaign_summary`, `v_monthly` 활용. 지표는 반드시 `NULLIF(분모,0)` 사용 |
| 데이터셋 관리 | `datasets`, `datasets --delete <ID>` (삭제 전 확인 받기) |

여러 데이터셋이 있으면 기본은 가장 최근 데이터셋이다. 다른 데이터셋이면 `--dataset <ID>`.

## 참고
- 지표 정의와 계산 불가 조건: `reference/metrics.md`
- 분석 문단 양식: `reference/report_template.md`
- 컬럼 별칭 사전(새 매체 형식 추가 시 수정): `adreport/column_aliases.yaml`
- 설치·Google·디스코드 설정: [설치 안내](https://github.com/lcr0605/ad-report-automation/blob/main/docs/SETUP.md)
