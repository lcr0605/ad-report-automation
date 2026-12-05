"""컬럼 자동 인식 및 표준 컬럼 매핑."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yaml

from . import config

# 이미 계산된 비율 지표 컬럼은 매핑하지 않고 원본에서 다시 계산한다.
DERIVED_PATTERNS = [
    r"(^|_)(ctr|cpc|cpm|cpa|cvr|roas|aov|cpv|cpl)(_|$)",
    r"cost_per", r"(^|_)per_", r"_rate($|_)", r"rate_", r"(^|_)avg", r"average", r"ratio",
    r"비율", r"단가", r"평균", r"률($|_)", r"율($|_)",
]


def normalize(name: str) -> str:
    s = str(name).strip().lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)          # 괄호 안 단위 제거: Amount spent (KRW)
    s = s.replace("%", " pct ").replace("/", " per ").replace("#", " num ")
    s = re.sub(r"[^0-9a-z가-힣]+", "_", s)
    return s.strip("_")


@lru_cache(maxsize=1)
def load_aliases(path: str | None = None) -> dict[str, list[str]]:
    with open(path or config.ALIASES_PATH, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return {std: [normalize(a) for a in aliases] for std, aliases in raw.items()}


def header_hash(columns: list[str]) -> str:
    key = "|".join(sorted(normalize(c) for c in columns))
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def _is_derived(norm: str) -> bool:
    return any(re.search(p, norm) for p in DERIVED_PATTERNS)


def _score(norm: str, aliases: dict[str, list[str]]) -> tuple[str | None, float, str]:
    """(표준 컬럼, 신뢰도, 방법) 반환."""
    best: tuple[str | None, float, str] = (None, 0.0, "none")
    tokens = norm.split("_")
    for std, alist in aliases.items():
        for a in alist:
            if norm == a:
                return std, 1.0, "exact"
            # 별칭이 토큰 단위로 포함됨: website_purchases -> purchases, cost_krw -> cost
            a_tokens = a.split("_")
            n = len(a_tokens)
            if any(tokens[i:i + n] == a_tokens for i in range(len(tokens) - n + 1)):
                # 원본에 추가 토큰이 많을수록 신뢰도 하락
                extra = len(tokens) - n
                conf = max(0.65, 0.85 - 0.07 * extra)
                if conf > best[1]:
                    best = (std, conf, "contains")
            ratio = difflib.SequenceMatcher(None, norm, a).ratio()
            if ratio >= 0.8 and ratio * 0.9 > best[1]:
                best = (std, round(ratio * 0.9, 2), "fuzzy")
    return best


def _content_hint(series: pd.Series) -> str | None:
    """컬럼명으로 판단이 안 될 때 값으로 추정 (날짜만)."""
    s = series.dropna().astype(str).head(50)
    if s.empty:
        return None
    parsed = pd.to_datetime(s, errors="coerce", format="mixed")
    if parsed.notna().mean() >= 0.9 and s.str.contains(r"\d{4}[./-]\d{1,2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}년").mean() >= 0.9:
        return "date"
    return None


def suggest_mapping(df: pd.DataFrame, aliases: dict[str, list[str]] | None = None) -> dict:
    aliases = aliases or load_aliases()
    cols = []
    for c in df.columns:
        norm = normalize(c)
        if _is_derived(norm):
            cols.append({"source": c, "standard": None, "confidence": 1.0, "method": "derived",
                         "status": "ignored", "note": "이미 계산된 비율 지표 -> 원본 값으로 다시 계산하므로 사용하지 않음"})
            continue
        std, conf, method = _score(norm, aliases)
        if std is None or conf < config.CONFIDENCE_SUGGEST:
            hint = _content_hint(df[c])
            if hint:
                std, conf, method = hint, 0.7, "content"
        cols.append({"source": c, "standard": std if conf >= config.CONFIDENCE_SUGGEST else None,
                     "confidence": round(conf, 2), "method": method, "status": ""})

    # 같은 표준 컬럼에 여러 원본이 매핑되면 신뢰도가 가장 높은 것만 유지
    by_std: dict[str, list[dict]] = {}
    for col in cols:
        if col["standard"]:
            by_std.setdefault(col["standard"], []).append(col)
    for std, group in by_std.items():
        if len(group) > 1:
            group.sort(key=lambda x: (-x["confidence"], x["method"] != "exact"))
            for loser in group[1:]:
                loser["note"] = f"'{group[0]['source']}'와 같은 표준 컬럼({std}) 후보 -> 확인 필요"
                loser["alt_standard"] = std
                loser["standard"] = None
                loser["status"] = "needs_review"
            group[0]["conflict_with"] = [g["source"] for g in group[1:]]

    for col in cols:
        if col["status"]:
            continue
        if col["standard"] is None:
            col["status"] = "unmapped"
        elif col["confidence"] >= config.CONFIDENCE_AUTO and not col.get("conflict_with"):
            col["status"] = "auto"
        else:
            col["status"] = "needs_review"

    mapped = {c["standard"] for c in cols if c["standard"]}
    mapping = {c["source"]: c["standard"] for c in cols}
    ignored = {c["source"] for c in cols if c["status"] in ("ignored", "needs_review")}
    return {
        "header_hash": header_hash(list(df.columns)),
        "columns": cols,
        "mapping": mapping,
        "dimensions": suggest_dimensions(df, mapping, exclude=ignored),
        "missing_required": [c for c in config.REQUIRED_COLUMNS if c not in mapped],
        "missing_recommended": [c for c in config.RECOMMENDED_COLUMNS if c not in mapped],
        "needs_review": [c["source"] for c in cols if c["status"] == "needs_review"],
        "impact": impact_of_missing(mapped),
    }


DIM_MAX_VALUES = 30


def suggest_dimensions(df: pd.DataFrame, mapping: dict[str, str | None], exclude: set[str] = frozenset()) -> list[dict]:
    """표준 컬럼에 매핑되지 않은 컬럼 중 '분석 구분'(국가, 목표, 기기 등)으로 쓸 만한 것을 고른다.

    규칙 (데이터셋 이름이 아니라 값의 성질로만 판단):
      - 텍스트 컬럼 (숫자로 읽히는 컬럼은 제외)
      - 값 종류 2~30개, 행 수 대비 충분히 적음 (ID·이름 컬럼 제외)
      - 날짜로 결정되는 컬럼 제외 (요일·월 이름·계절·공휴일 여부 등은 날짜만 알면 정해짐)
    """
    from .validate import parse_date, parse_number
    date_src = next((s for s, t in mapping.items() if t == "date"), None)
    dates = parse_date(df[date_src]) if date_src else None
    out = []
    n = len(df)
    for c in df.columns:
        if mapping.get(c) or c in exclude:
            continue
        col = df[c]
        if col.isna().all():
            continue
        if parse_number(col.dropna().astype(str)).notna().mean() > 0.9:
            continue
        vals = col.astype("string").str.strip()
        k = vals.nunique(dropna=True)
        if k < 2 or k > DIM_MAX_VALUES or k > max(2, n * 0.2):
            continue
        if dates is not None and dates.notna().any():
            per_date = pd.DataFrame({"d": dates, "v": vals}).dropna().groupby("d")["v"].nunique()
            if len(per_date) > 1 and per_date.max() == 1:
                continue
        top = vals.value_counts().head(4)
        out.append({"source": c, "values": int(k), "examples": [str(x) for x in top.index]})
    return out


def impact_of_missing(mapped: set[str]) -> list[str]:
    """누락 컬럼 때문에 할 수 없는 분석을 알린다."""
    msgs = []
    for metric, (num, den, _) in config.METRICS.items():
        missing = [c for c in (num, den) if c not in mapped]
        if missing:
            msgs.append(f"{config.METRIC_LABELS[metric]} 계산 불가 ({', '.join(config.STANDARD_COLUMNS[m] for m in missing)} 없음)")
    if "date" not in mapped:
        msgs.append("주간·월간 분석 및 기간 비교 불가 (날짜 없음)")
    if "campaign_name" not in mapped:
        msgs.append("캠페인별 분석 제한 (캠페인명 없음)")
    if "platform" not in mapped:
        msgs.append("플랫폼별 비교 불가 (플랫폼/채널 없음, 적재 시 --platform으로 지정 가능)")
    if "budget" not in mapped:
        msgs.append("CSV 기반 예산 초과 탐지 불가 (budgets.csv를 별도로 등록하면 가능)")
    return msgs


# ---- 확정 매핑 저장/불러오기 ----

def mapping_path(hh: str) -> Path:
    return config.MAPPINGS_DIR / f"{hh}.json"


def load_saved(hh: str) -> dict | None:
    p = mapping_path(hh)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def save_mapping(hh: str, mapping: dict[str, str | None], columns: list[str], extra: dict | None = None) -> Path:
    validate_mapping(mapping, columns)
    config.MAPPINGS_DIR.mkdir(parents=True, exist_ok=True)
    data = {"header_hash": hh, "columns": columns, "mapping": mapping, **(extra or {})}
    p = mapping_path(hh)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def validate_mapping(mapping: dict[str, str | None], columns: list[str]) -> None:
    unknown_src = [s for s in mapping if s not in columns]
    if unknown_src:
        raise ValueError(f"CSV에 없는 원본 컬럼: {unknown_src}")
    bad_std = [v for v in mapping.values() if v and v not in config.STANDARD_COLUMNS]
    if bad_std:
        raise ValueError(f"알 수 없는 표준 컬럼: {bad_std}. 가능한 값: {list(config.STANDARD_COLUMNS)}")
    targets = [v for v in mapping.values() if v]
    dups = {t for t in targets if targets.count(t) > 1}
    if dups:
        raise ValueError(f"하나의 표준 컬럼에 여러 원본이 매핑됨: {sorted(dups)}")
