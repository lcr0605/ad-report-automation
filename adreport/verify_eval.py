"""수치 검증기의 검출률 측정: 올바른 문단에 일부러 오류를 하나씩 넣고 잡아내는지 본다.

오류 유형:
  value_shift    값을 10% 바꿈            (470.2% → 517.2%)
  digit_swap     인접한 두 자리를 뒤바꿈     (543.1% → 534.1%)
  decimal_shift  소수점을 한 칸 밈          (470.2% → 47.02%)
  entity_swap    문장의 대상을 다른 대상으로 (Display → Search)

한 번에 오류 하나만 넣은 문단을 만들어 verify를 돌리고,
그 줄에서 차단(blocking) 판정이 나오면 '차단', 경고까지 포함하면 '검출'로 센다.
"""
from __future__ import annotations

import re

from . import verify as V

TYPES = ["value_shift", "digit_swap", "decimal_shift", "entity_swap"]
TYPE_LABEL = {"value_shift": "값 10% 변경", "digit_swap": "숫자 자리 뒤바꿈",
              "decimal_shift": "소수점 이동", "entity_swap": "대상 바꿔치기"}


def _fmt_like(original: str, value: float, decimals: int) -> str:
    s = f"{value:,.{decimals}f}" if "," in original else f"{value:.{decimals}f}"
    return s


def _num_mutations(num: str, value: float, decimals: int) -> dict[str, str]:
    out = {}
    nv = round(value * 1.1, decimals)
    if nv == value:
        nv = value + 10 ** (-decimals)
    out["value_shift"] = _fmt_like(num, nv, decimals)
    digits = [i for i, ch in enumerate(num) if ch.isdigit()]
    for a, b in zip(digits, digits[1:]):
        if b == a + 1 and num[a] != num[b]:
            out["digit_swap"] = num[:a] + num[b] + num[a] + num[b + 1:]
            break
    if value >= 1:
        out["decimal_shift"] = _fmt_like(num, value / 10, decimals + 1)
    return out


def cases(rep: dict, narrative: str) -> list[dict]:
    """(유형, 줄 번호, 변형된 문단) 목록. 문단은 마크다운 강조를 걷어낸 형태로 쓴다."""
    lines = [V._clean_md(l) for l in narrative.splitlines()]
    base = "\n".join(lines)
    facts, entities = V.build_facts(rep)
    tokens = [V.check_token(t, facts) for t in V.extract(base, entities)]
    out = []
    for t in tokens:
        if t.status != "ok":
            continue
        line = lines[t.line - 1]
        s, e = t.span
        for typ, new in _num_mutations(line[s:e], t.value, t.decimals).items():
            mutated = lines.copy()
            mutated[t.line - 1] = line[:s] + new + line[e:]
            out.append({"type": typ, "line": t.line, "before": line[s:e], "after": new, "narrative": "\n".join(mutated)})

    groups = [[str(c.get(rep["meta"]["unit"]["key"]) or c.get("campaign_name")) for c in rep.get("campaigns", [])],
              [str(p.get("platform")) for p in rep.get("platforms", [])]]
    # 이름 뒤에 검증된 숫자가 있을 때만 '수치 오류'로 본다 (숫자와 무관한 이름 변경은 1차 범위 밖)
    last_num = {}
    for t in tokens:
        if t.status == "ok":
            last_num[t.line] = max(last_num.get(t.line, 0), t.span[0])
    for ln in sorted(last_num):
        line = lines[ln - 1]
        for grp in groups:
            for name in sorted(grp, key=len, reverse=True):
                pat = re.compile(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])")
                first = pat.search(line)
                if not first or first.start() > last_num[ln]:
                    continue
                other = next((g for g in grp if g != name and g not in line), None)
                if other:
                    mutated = lines.copy()
                    mutated[ln - 1] = pat.sub(other, line)   # 같은 줄의 모든 언급을 바꾼다
                    out.append({"type": "entity_swap", "line": ln, "before": name, "after": other,
                                "narrative": "\n".join(mutated)})
                break
    return out


def evaluate(rep: dict, narrative: str) -> dict:
    base = V.verify(rep, "\n".join(V._clean_md(l) for l in narrative.splitlines()))
    rows = {t: {"cases": 0, "blocked": 0, "flagged": 0} for t in TYPES}
    missed = []
    for c in cases(rep, narrative):
        r = V.verify(rep, c["narrative"])
        on_line = [i for i in r["issues"] if i["line"] == c["line"]]
        row = rows[c["type"]]
        row["cases"] += 1
        if any(i["blocking"] for i in on_line):
            row["blocked"] += 1
        if on_line:
            row["flagged"] += 1
        else:
            missed.append({k: c[k] for k in ("type", "line", "before", "after")})
    total = {k: sum(r[k] for r in rows.values()) for k in ("cases", "blocked", "flagged")}
    pct = lambda a, b: round(a / b * 100, 1) if b else None
    return {
        "false_positive_blocking": sum(i["blocking"] for i in base["issues"]),
        "baseline_summary": base["summary"],
        "by_type": [{"type": t, "label": TYPE_LABEL[t], **rows[t],
                     "block_rate": pct(rows[t]["blocked"], rows[t]["cases"]),
                     "detect_rate": pct(rows[t]["flagged"], rows[t]["cases"])} for t in TYPES],
        "total": {**total, "block_rate": pct(total["blocked"], total["cases"]),
                  "detect_rate": pct(total["flagged"], total["cases"])},
        "missed": missed,
    }
