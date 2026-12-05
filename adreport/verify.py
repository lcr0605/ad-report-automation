"""AI가 쓴 분석 문단(narrative)의 수치를 리포트 JSON과 대조해 검증한다.

1차 버전이 확인하는 것:
  - 값 대조: 문단의 숫자가 리포트 JSON에 실제로 있는 값인가 (표시 자릿수 기준 반올림 허용)
  - 대상 대조: 그 숫자가 문장이 가리키는 대상(캠페인·매체·전체)과 지표(ROAS, CPA …)의 값인가

판정:
  ok            일치
  mismatch      대상·지표는 분명한데 값이 틀림            → 차단
  entity_error  값은 있지만 다른 대상의 값임              → 차단
  unsupported   지표 맥락이 없고 근거 값을 찾지 못함 (제안 수치 등) → 경고
  ambiguous     지표 맥락 없이 다른 항목의 값과만 일치       → 경고
  suggestion    범위(10~20%)나 '~씩' 같은 제안 수치         → 검증 제외

증감 방향(올랐다/떨어졌다)과 순위 표현(가장 높다)은 아직 검증하지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

OVERALL = "전체"

# 지표 키워드 (긴 것부터 매칭해야 '전환율'이 '전환'으로 잡히지 않는다)
METRIC_WORDS = [
    ("ROAS (매출 대상)", "roas"), ("ROAS(매출 대상)", "roas"), ("매출 대상 ROAS", "roas"),   # 리포트 자체 KPI 이름
    ("객단가", "aov"), ("AOV", "aov"), ("전환당 비용", "cpa"), ("클릭당 비용", "cpc"), ("전환율", "cvr"), ("클릭률", "ctr"),
    ("전환수", "conversions"), ("전환 수", "conversions"), ("클릭수", "clicks"), ("클릭 수", "clicks"),
    ("노출수", "impressions"), ("노출 수", "impressions"),
    ("광고비", "ad_spend"), ("비용", "ad_spend"), ("지출", "ad_spend"), ("예산", "ad_spend"),
    ("비중", "ad_spend"), ("매출", "revenue"), ("수익", "revenue"), ("전환값", "revenue"),
    ("ROAS", "roas"), ("CPA", "cpa"), ("CPC", "cpc"), ("CTR", "ctr"), ("CVR", "cvr"),
    ("전환", "conversions"), ("클릭", "clicks"), ("노출", "impressions"),
    ("spend", "ad_spend"), ("revenue", "revenue"), ("conversions", "conversions"),
]
PCT_METRICS = {"roas", "ctr", "cvr"}
COUNT_METRICS = {"conversions", "clicks", "impressions"}
BASE_METRICS = ["ad_spend", "revenue", "roas", "cpa", "ctr", "cpc", "cvr", "conversions", "clicks", "impressions"]
ANOMALY_METRIC = {"roas_drop": "roas", "cpa_spike": "cpa", "budget_overrun": "ad_spend"}

NUM_RE = re.compile(
    r"(?<![\w.])(?P<sign>[+\-−])?(?P<cur>[$₩￦])?\s?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s?(?P<unit>%p|%|원|배)?"
)
DATE_RE = re.compile(r"\d{4}-W\d{1,2}|\d{4}-\d{2}(?:-\d{2})?|(?<![\d.])\d{1,2}/\d{1,2}(?![\d.])")
EXEMPT_SUFFIX = re.compile(r"^\s?(년|월|일|개월|주차|주|시간|시|분|초|회|개|단계|위|번째|차|건의|가지|명)")
LIST_MARKER = re.compile(r"^\s*(?:[-*]\s*)?\d+\.\s")
SPEND_VERB_AFTER = re.compile(r"^\s?(?:%|원)?\s?(?:을|를)?\s?(?:증액|감액|축소|삭감)")
CONST_HINT = re.compile(r"임계|기준|가정|최대|최소|상한|하한|한도|효율을|이동 비율|threshold")
SUGGESTION_AFTER = re.compile(r"^\s?(?:%|원)?\s?(?:~|∼|씩|가량 ?씩)")
SENTENCE_END = re.compile(r"(?<!\d)[.!?](?=\s|$)|(?<=다)\.")


@dataclass
class Fact:
    entity: str | None          # None = 기준값(임계값·파라미터)
    metric: str
    kind: str                   # money | pct | count
    value: float
    path: str
    period: str | None = None   # 추이(trend) 값이면 그 기간 표기. 문장에 기간이 나올 때만 근거로 쓴다


@dataclass
class Token:
    line: int
    text: str
    value: float
    decimals: int
    kind: str | None            # money | pct | None(단위 없음)
    entity: str
    entity_explicit: bool
    metric: str | None
    line_text: str = ""
    const_ctx: bool = False       # 문장에 임계값·가정 같은 기준값 단서가 있는가
    status: str = ""
    span: tuple = (0, 0)          # 마크다운을 걷어낸 줄 기준 숫자 위치
    matched: str | None = None
    expected: list = field(default_factory=list)
    found_for: list = field(default_factory=list)


# ── 리포트 JSON → 사실 목록 ─────────────────────────────────────
def _kind(metric: str, key: str) -> str:
    if "pct" in key or "share" in key or metric in PCT_METRICS:
        return "pct"
    if metric in COUNT_METRICS or key.endswith("_est"):
        return "count"
    return "money"


def _metric_of_key(key: str) -> str | None:
    k = key.lower()
    if k in ("spend_share_pct",) or "spend" in k or k in ("change", "change_pct"):
        return "ad_spend"
    for m in BASE_METRICS:
        if k == m or k.startswith(m + "_"):
            return m
    for m in ("revenue", "roas", "cpa", "conversion", "click", "impression"):
        if m in k:
            return {"conversion": "conversions", "click": "clicks", "impression": "impressions"}.get(m, m)
    return None


def _factor_metric(name: str) -> str:
    n = name.lower()
    if "객단가" in n or "aov" in n:
        return "aov"
    return n.split("(")[0].strip()


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _record_facts(facts, entity, rec, path, skip=("rows",)):
    for k, v in rec.items():
        if k in skip or not _num(v):
            continue
        m = _metric_of_key(k)
        if m:
            facts.append(Fact(entity, m, _kind(m, k), float(v), f"{path}.{k}"))


def build_facts(rep: dict) -> tuple[list[Fact], list[str]]:
    facts: list[Fact] = []
    entities: list[str] = []

    for k in rep.get("kpis", []):
        if k.get("unavailable"):
            continue
        m = "roas" if k["key"] == "roas_scope" else k["key"]
        for fld in ("current", "previous"):
            if _num(k.get(fld)):
                facts.append(Fact(OVERALL, m, _kind(m, ""), float(k[fld]), f"kpis.{m}.{fld}"))
        if _num(k.get("change_pct")):
            facts.append(Fact(OVERALL, m, "pct", float(k["change_pct"]), f"kpis.{m}.change_pct"))

    for t in rep.get("trend", []):             # 기간별 전체 수치: 그 기간을 언급한 문장에서만 근거
        n0 = len(facts)
        _record_facts(facts, OVERALL, t, f"trend[{t.get('period')}]")
        for f in facts[n0:]:
            f.period = str(t.get("period"))

    unit = rep.get("meta", {}).get("unit", {}).get("key", "campaign_name")
    for c in rep.get("campaigns", []):
        name = str(c.get(unit) or c.get("campaign_name"))
        entities.append(name)
        _record_facts(facts, name, c, f"campaigns[{name}]")
    for p in rep.get("platforms", []):
        name = str(p.get("platform"))
        entities.append(name)
        _record_facts(facts, name, p, f"platforms[{name}]")

    for d in rep.get("dimensions", []):        # 분석 구분별 표 (국가·목표 등)
        for r in d.get("rows", []):
            name = str(r.get("value"))
            entities.append(name)
            _record_facts(facts, name, r, f"dimensions[{d['dimension']}][{name}]", skip=("rows", "value", "revenue_target"))
    tg = rep.get("targets") or {}
    for r in tg.get("rows", []):                # 목표 대비 달성률
        name = OVERALL if r.get("name") == "전체" else str(r.get("name"))
        m = r.get("metric", "roas")
        for fld in ("target", "actual"):
            if _num(r.get(fld)):
                facts.append(Fact(name, m, _kind(m, ""), float(r[fld]), f"targets[{r.get('name')}].{m}.{fld}"))
        if _num(r.get("achievement_pct")):
            facts.append(Fact(name, m, "pct", float(r["achievement_pct"]), f"targets[{r.get('name')}].{m}.achievement_pct"))

    cr = rep.get("creatives") or {}               # 소재별 성과
    seen_cr = set()
    for grp, rows in [("rows", cr.get("rows", [])), ("fatigue", cr.get("fatigue", []))] + \
            [(f"rank.{mt}.{side}", v.get(side, [])) for mt, v in (cr.get("rank") or {}).items() for side in ("best", "worst")]:
        for c in rows:
            name = str(c.get("ad_name"))
            if name in seen_cr:
                continue
            seen_cr.add(name)
            entities.append(name)
            _record_facts(facts, name, c, f"creatives.{grp}[{name}]",
                          skip=("ad_name", "main_platform", "main_campaign_name"))

    sc = rep.get("revenue_scope") or {}
    if _num(sc.get("excluded_spend_share_pct")):
        facts.append(Fact(OVERALL, "ad_spend", "pct", float(sc["excluded_spend_share_pct"]), "revenue_scope.excluded_spend_share_pct"))

    for grp in ("segments", "low_performers"):
        for s in rep.get(grp, []):
            name, m = str(s.get("campaign")), s.get("basis", "roas")
            m = "cpa" if m != "roas" else "roas"
            for fld in ("value", "vs_overall_pct", "trend_pct"):
                if _num(s.get(fld)):
                    facts.append(Fact(name, m, "pct" if fld != "value" else _kind(m, ""), float(s[fld]), f"{grp}[{name}].{fld}"))

    an = rep.get("anomalies") or {}
    for it in an.get("items", []):
        name = str(it.get("campaign"))
        m = ANOMALY_METRIC.get(it.get("type"), "roas")
        for fld in ("current", "previous", "baseline"):
            if _num(it.get(fld)):
                facts.append(Fact(name, m, _kind(m, ""), float(it[fld]), f"anomalies[{name}].{fld}"))
        for fld in ("change_pct", "change_vs_baseline_pct"):
            if _num(it.get(fld)):
                facts.append(Fact(name, m, "pct", float(it[fld]), f"anomalies[{name}].{fld}"))
        if _num(it.get("spend_current")):
            facts.append(Fact(name, "ad_spend", "money", float(it["spend_current"]), f"anomalies[{name}].spend_current"))
        diag = it.get("diagnosis") or {}
        for grp_key in ("factor_change_pct", "contribution_share_pct"):
            for f, v in (diag.get(grp_key) or {}).items():
                if _num(v):
                    facts.append(Fact(name, _factor_metric(f), "pct", float(v), f"anomalies[{name}].{grp_key}.{f}"))
        for k2, v in it.items():                # 예산 초과 등 그 밖의 숫자 필드
            if k2 not in ("current", "previous", "baseline", "change_pct", "change_vs_baseline_pct", "spend_current") and _num(v):
                facts.append(Fact(name, _metric_of_key(k2) or m, _kind(m, k2), float(v), f"anomalies[{name}].{k2}"))
    for k2, v in (an.get("thresholds") or {}).items():
        if _num(v):
            val = float(v) * 100 if k2 == "min_spend_share" else float(v)
            facts.append(Fact(None, "threshold", "count" if "periods" in k2 else "pct", val, f"anomalies.thresholds.{k2}"))

    op = rep.get("optimization") or {}
    if op.get("ok"):
        for c in op.get("campaigns", []):
            name = str(c.get("campaign"))
            _record_facts(facts, name, c, f"optimization[{name}]")
        totals = op.get("totals") or {}
        for scen, rec in totals.items():
            if isinstance(rec, dict):
                _record_facts(facts, OVERALL, rec, f"optimization.totals.{scen}")
            elif _num(rec):
                m = _metric_of_key(scen) or "revenue"
                facts.append(Fact(OVERALL, m, "pct", float(rec), f"optimization.totals.{scen}"))
        _record_facts(facts, OVERALL, op.get("average_efficiency") or {}, "optimization.average_efficiency")
        for k2, v in (op.get("params") or {}).items():
            if _num(v):
                facts.append(Fact(None, "param", "pct", float(v), f"optimization.params.{k2}"))

    entities = sorted(set(e for e in entities if e and e != "None"), key=len, reverse=True)
    return facts, entities


# ── 문단 → 숫자 토큰 ───────────────────────────────────────────
def _aliases(entities: list[str]) -> list[tuple[str, str]]:
    """'Meta Ads' → 'Meta'처럼 첫 단어도 별칭으로 쓴다(겹치지 않을 때만)."""
    out = [(e, e) for e in entities]
    firsts: dict[str, list[str]] = {}
    for e in entities:
        if " " in e:
            firsts.setdefault(e.split()[0], []).append(e)
    for w, es in firsts.items():
        if len(es) == 1 and w not in entities and len(w) >= 3:
            out.append((w, es[0]))
    return sorted(out, key=lambda x: len(x[0]), reverse=True)


def _find_all(text: str, words: list[tuple[str, str]]) -> list[tuple[int, int, str]]:
    """(시작, 끝, 정규값) 목록. 긴 단어 우선, 겹치는 짧은 매칭은 버린다."""
    taken: list[tuple[int, int, str]] = []
    for w, canon in words:
        pat = re.compile(r"(?<![A-Za-z])" + re.escape(w) + r"(?![A-Za-z])", re.IGNORECASE if w.isascii() else 0)
        for m in pat.finditer(text):
            if not any(m.start() < e and s < m.end() for s, e, _ in taken):
                taken.append((m.start(), m.end(), canon))
    return sorted(taken)


def _clean_md(line: str) -> str:
    return line.replace("**", "").replace("__", "").replace("`", "")


def extract(narrative: str, entities: list[str]) -> list[Token]:
    alias = _aliases(entities)
    tokens: list[Token] = []
    for ln, raw in enumerate(narrative.splitlines(), 1):
        line = _clean_md(raw)
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        dates = [(m.start(), m.end()) for m in DATE_RE.finditer(line)]
        ents = _find_all(line, alias)
        mets = _find_all(line, METRIC_WORDS)
        bounds = [m.end() for m in SENTENCE_END.finditer(line)]
        lm = LIST_MARKER.match(line)
        for m in NUM_RE.finditer(line):
            s, e = m.start("num"), m.end()
            if lm and m.start() < lm.end():
                continue
            if any(ds <= s < de for ds, de in dates):
                continue
            if EXEMPT_SUFFIX.match(line[m.end("num"):]) and not m.group("unit") and not m.group("cur"):
                continue
            if any(ws <= s < we for ws, we, _ in ents):       # 'Ads 2' 같은 이름 속 숫자
                continue
            suggestion = (line[:m.start()].rstrip().endswith(("~", "∼"))
                          or bool(SUGGESTION_AFTER.match(line[m.end("num"):])))
            sent_start = max([b for b in bounds if b <= m.start()], default=0)
            prev_ents = [x for x in ents if x[1] <= m.start()]
            prev_mets = [x for x in mets if sent_start <= x[0] and x[1] <= m.start()]
            num = m.group("num")
            unit = m.group("unit")
            kind = "money" if (m.group("cur") or unit == "원") else ("pct" if unit in ("%", "%p") else None)
            tokens.append(Token(
                line=ln, text=line[max(0, m.start() - 18): m.end() + 6].strip(),
                value=float(num.replace(",", "")), decimals=len(num.split(".")[1]) if "." in num else 0,
                kind=kind,
                entity=prev_ents[-1][2] if prev_ents else OVERALL, entity_explicit=bool(prev_ents),
                metric="ad_spend" if SPEND_VERB_AFTER.match(line[m.end("num"):])
                       else (prev_mets[-1][2] if prev_mets else None),
                line_text=line,
                const_ctx=bool(CONST_HINT.search(line[max(sent_start, m.start() - 10):m.end() + 8])),
                status="suggestion" if suggestion else "", span=(s, m.end("num")),
            ))
    return tokens


# ── 대조 ──────────────────────────────────────────────────────
def _compatible(tok: Token, f: Fact) -> bool:
    if tok.kind is None:
        return True
    if tok.kind == "pct":
        return f.kind == "pct"
    return f.kind == "money"


def _close(tok: Token, f: Fact) -> bool:
    tol = 0.5 * 10 ** (-tok.decimals) + 1e-9
    return abs(abs(f.value) - tok.value) <= tol


def _fmt(f: Fact) -> str:
    if f.kind == "pct":
        return f"{f.value:,.1f}%"
    if f.kind == "count":
        return f"{f.value:,.0f}"
    return f"{f.value:,.2f}"


def _period_mentioned(period: str, line: str) -> bool:
    if period in line:
        return True
    m = re.fullmatch(r"(\d{4})-(\d{2})", period)
    if m and re.search(rf"(?<!\d){int(m.group(2))}월", line):
        return True
    w = re.fullmatch(r"(\d{4})-W(\d{1,2})", period.split(" ")[0])
    return bool(w and f"W{int(w.group(2))}" in line)


def check_token(tok: Token, facts: list[Fact]) -> Token:
    if tok.status == "suggestion":
        return tok
    facts = [f for f in facts if f.period is None or _period_mentioned(f.period, tok.line_text)]
    own = [f for f in facts if f.entity == tok.entity and (tok.metric is None or f.metric == tok.metric) and _compatible(tok, f)]
    hit = next((f for f in own if _close(tok, f)), None)
    if hit:
        tok.status, tok.matched = "ok", hit.path
        return tok
    const = next((f for f in facts if f.entity is None and tok.const_ctx and _compatible(tok, f) and _close(tok, f)), None)
    if const:
        tok.status, tok.matched = "ok", const.path
        return tok
    pool = [f for f in facts if f.entity not in (None, tok.entity) and _compatible(tok, f) and _close(tok, f)
            and (tok.metric is None or f.metric == tok.metric)]
    if tok.metric:
        if pool:
            tok.status = "entity_error"
            tok.found_for = sorted({f"{f.entity} {f.metric}" for f in pool})
        else:
            tok.status = "mismatch"
            seen, exp = set(), []
            for f in own:
                key = (f.path.split(".")[-1], round(f.value, 2))
                if key not in seen and not f.path.startswith("trend"):
                    seen.add(key)
                    exp.append(f"{_fmt(f)} ({f.path})")
            tok.expected = exp[:4]
        return tok
    tok.status = "ambiguous" if pool else "unsupported"
    tok.found_for = sorted({f"{f.entity} {f.metric}" for f in pool})[:4]
    return tok


BLOCKING = ("mismatch", "entity_error")
STATUS_LABEL = {"ok": "일치", "mismatch": "불일치", "entity_error": "대상 오류",
                "unsupported": "근거 없음", "ambiguous": "맥락 불명확", "suggestion": "제안 수치"}


def verify(rep: dict, narrative: str) -> dict:
    facts, entities = build_facts(rep)
    tokens = [check_token(t, facts) for t in extract(narrative or "", entities)]
    counts = {k: sum(t.status == k for t in tokens) for k in STATUS_LABEL}
    problems = [t for t in tokens if t.status not in ("ok", "suggestion")]
    checked = len(tokens) - counts["suggestion"]
    return {
        "ok": not any(t.status in BLOCKING for t in tokens),
        "total": checked,
        "verified": counts["ok"],
        "counts": counts,
        "summary": f"수치 검증: {counts['ok']}/{checked} 일치"
                   + (f" · 차단 {counts['mismatch'] + counts['entity_error']}건" if any(t.status in BLOCKING for t in tokens) else "")
                   + (f" · 경고 {counts['unsupported'] + counts['ambiguous']}건" if counts['unsupported'] + counts['ambiguous'] else "")
                   + (f" · 제안 수치 {counts['suggestion']}개 제외" if counts['suggestion'] else ""),
        "issues": [{
            "line": t.line, "status": t.status, "label": STATUS_LABEL[t.status], "blocking": t.status in BLOCKING,
            "text": t.text, "value": t.value, "entity": t.entity, "metric": t.metric,
            **({"expected": t.expected} if t.expected else {}),
            **({"found_for": t.found_for} if t.found_for else {}),
        } for t in problems],
        "checked": [{"line": t.line, "text": t.text, "entity": t.entity, "metric": t.metric,
                     "status": t.status, "matched": t.matched} for t in tokens],
    }
