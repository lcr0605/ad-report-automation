"""보고서 JSON + 분석 문단(Markdown) -> 단일 HTML 파일."""
from __future__ import annotations

from pathlib import Path

import markdown as md
from jinja2 import Environment, FileSystemLoader, Undefined, select_autoescape

from . import config
from .report import change_tone, fmt_change, fmt_value

TEMPLATES = Path(__file__).resolve().parent / "templates"


def _seg_cls(s: str) -> str:
    if s.startswith("고성과") and "악화" not in s:
        return "seg-good"
    if s.startswith("저성과") or "악화" in s:
        return "seg-bad"
    return "seg-mid"


def render(report: dict, narrative_md: str | None = None, out_path: Path | None = None,
           verification: dict | None = None) -> Path:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    cur = report["meta"].get("currency", "")
    n = lambda v: None if isinstance(v, Undefined) else v   # 없는 키는 None 취급
    env.globals.update(
        fv=lambda v, k: fmt_value(n(v), k, cur),
        fc=lambda v: fmt_change(n(v)),
        tone=lambda v, h: change_tone(n(v), h),
        arrow=lambda v: "" if n(v) is None else ("▲" if v > 0 else ("▼" if v < 0 else "■")),
        seg_cls=_seg_cls,
    )
    narrative_html = md.markdown(narrative_md, extensions=["tables", "sane_lists"]) if narrative_md else ""
    html = env.get_template("report.html.j2").render(
        **report,
        narrative_html=narrative_html,
        verification=verification,
        has_roas=any(c.get("roas") is not None for c in report["campaigns"]),
        seg_map={s["campaign"]: s["segment"] for s in report.get("segments", [])},
    )
    if out_path is None:
        config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        m = report["meta"]
        out_path = config.REPORTS_DIR / f"report_{m['report_id']}.html"
    out_path.write_text(html, encoding="utf-8")
    return out_path
