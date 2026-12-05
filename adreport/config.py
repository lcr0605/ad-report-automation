"""경로와 기본 설정값."""
from __future__ import annotations

import os
from pathlib import Path

# 작업 폴더: 데이터·DB·결과물·로그인 파일이 놓이는 곳. 코드(플러그인) 위치와 분리한다.
# ADREPORT_HOME > ADREPORT_ROOT(이전 이름) > 현재 폴더
ROOT = Path(os.environ.get("ADREPORT_HOME") or os.environ.get("ADREPORT_ROOT") or Path.cwd()).resolve()
CODE_ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "data" / "inbox"
PROCESSED = ROOT / "data" / "processed"
DB_PATH = Path(os.environ.get("ADREPORT_DB", ROOT / "db" / "adreport.db"))
MAPPINGS_DIR = ROOT / "mappings"
REPORTS_DIR = ROOT / "output" / "reports"
SHEETS_DIR = ROOT / "output" / "sheets"
SECRETS_DIR = ROOT / ".secrets"
ALIASES_PATH = Path(__file__).resolve().parent / "column_aliases.yaml"

# 표준 스키마
STANDARD_COLUMNS = {
    "date": "날짜",
    "campaign_name": "캠페인명",
    "platform": "광고 플랫폼/채널",
    "ad_group": "광고그룹/광고세트",
    "ad_name": "소재(광고)",
    "impressions": "노출수",
    "clicks": "클릭수",
    "ad_spend": "광고비",
    "conversions": "전환수",
    "revenue": "매출",
    "budget": "예산",
}
NUMERIC_COLUMNS = ["impressions", "clicks", "ad_spend", "conversions", "revenue", "budget"]
TEXT_COLUMNS = ["campaign_name", "platform", "ad_group", "ad_name"]
REQUIRED_COLUMNS = ["ad_spend"]  # 이것이 없으면 성과 분석 자체가 불가
RECOMMENDED_COLUMNS = ["date", "campaign_name", "impressions", "clicks", "conversions", "revenue"]

# 지표 정의: 이름 -> (분자, 분모, 배수)
METRICS = {
    "roas": ("revenue", "ad_spend", 100.0),
    "cpa": ("ad_spend", "conversions", 1.0),
    "ctr": ("clicks", "impressions", 100.0),
    "cpc": ("ad_spend", "clicks", 1.0),
    "cvr": ("conversions", "clicks", 100.0),
}
METRIC_LABELS = {"roas": "ROAS(%)", "cpa": "CPA", "ctr": "CTR(%)", "cpc": "CPC", "cvr": "CVR(%)"}
# 높을수록 좋은 지표 / 낮을수록 좋은 지표
HIGHER_IS_BETTER = {"roas": True, "ctr": True, "cvr": True, "cpa": False, "cpc": False,
                    "revenue": True, "conversions": True, "clicks": True, "impressions": True}

# 이상 징후 기본 임계값
ANOMALY_DEFAULTS = {
    "roas_drop_pct": 30.0,   # 직전 기간 대비 ROAS 30% 이상 하락
    "cpa_spike_pct": 30.0,   # 직전 기간 대비 CPA 30% 이상 상승
    "min_spend_share": 0.02, # 전체 광고비의 2% 미만 캠페인은 노이즈로 보고 제외
    "baseline_periods": 3,   # 비교 기준선: 직전 최대 3개 기간 평균
}

# 매핑 신뢰도 기준
CONFIDENCE_AUTO = 0.9      # 이상이면 자동 확정
CONFIDENCE_SUGGEST = 0.6   # 이상이면 제안(사용자 확인), 미만이면 매핑하지 않음
